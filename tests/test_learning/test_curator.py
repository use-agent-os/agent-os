from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.learning.curator import SkillCurator, cron_referenced_text, record_skill_use
from agentos.learning.loop import BUSY_RETRY_SECONDS, CuratorLoop

from .conftest import make_skill

DAY = 86_400.0


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def cur(env):
    clock = Clock()
    usage = env.tmp / "usage.json"
    archive = env.tmp / "archive"

    def build(cron_text=""):
        return SkillCurator(
            env.loader,
            stale_days=30,
            cron_text_fn=lambda: cron_text,
            usage_file=usage,
            archive_root=archive,
            clock=clock,
        )

    return SimpleNamespace(build=build, clock=clock, usage=usage, archive=archive)


def test_new_skill_clock_starts_when_first_seen(env, cur):
    make_skill(env.skills, "old-timer")
    c = cur.build()
    assert c.stale() == []  # first sight starts the clock; nothing is stale yet
    cur.clock.now += 29 * DAY
    assert c.stale() == []
    cur.clock.now += 2 * DAY
    assert [s.name for s in c.stale()] == ["old-timer"]


def test_use_resets_the_clock(env, cur):
    make_skill(env.skills, "used")
    c = cur.build()
    c.stale()
    cur.clock.now += 40 * DAY
    record_skill_use("used", now=cur.clock.now, path=cur.usage)
    assert c.stale() == []


def test_bundled_skills_are_never_stale_or_archivable(env, cur):
    c = cur.build()
    c.stale()
    cur.clock.now += 400 * DAY
    assert c.stale() == []
    with pytest.raises(ValueError, match="local"):
        c.archive("builtin-one", force=True)


def test_pinned_and_cron_referenced_are_exempt(env, cur):
    for name in ("pinned-one", "cron-one", "plain-one"):
        make_skill(env.skills, name)
    c = cur.build(cron_text='daily job\n{"task": "run the cron-one skill"}')
    c.pin("pinned-one")
    c.stale()
    cur.clock.now += 60 * DAY
    assert [s.name for s in c.stale()] == ["plain-one"]
    with pytest.raises(ValueError, match="pinned"):
        c.archive("pinned-one", force=True)
    with pytest.raises(ValueError, match="scheduled job"):
        c.archive("cron-one", force=True)
    c.pin("pinned-one", False)
    assert "pinned-one" in {s.name for s in c.stale()}


def test_cron_name_match_respects_word_boundaries(env, cur):
    make_skill(env.skills, "git")
    c = cur.build(cron_text="run github-sync nightly")
    c.stale()
    cur.clock.now += 60 * DAY
    assert [s.name for s in c.stale()] == ["git"]


def test_unreadable_scheduler_blocks_all_archiving(env, cur):
    make_skill(env.skills, "x-skill")
    c = SkillCurator(
        env.loader,
        cron_text_fn=lambda: None,
        usage_file=cur.usage,
        archive_root=cur.archive,
        clock=cur.clock,
    )
    cur.clock.now += 400 * DAY
    assert c.stale() == []
    with pytest.raises(ValueError):
        c.archive("x-skill", force=True)


def test_archive_moves_and_restore_brings_back_intact(env, cur):
    d = make_skill(env.skills, "mover", "important body")
    (d / "extra.txt").write_text("keep me", encoding="utf-8")
    c = cur.build()
    c.stale()
    cur.clock.now += 31 * DAY
    done = c.run_pass()
    assert [a.name for a in done] == ["mover"]
    assert not d.exists() and env.loader.get_by_name("mover") is None
    assert [a.name for a in c.archived()] == ["mover"]

    c.restore("mover")
    assert (d / "extra.txt").read_text(encoding="utf-8") == "keep me"
    assert "important body" in env.loader.get_by_name("mover").content
    assert not (d / "curator.json").exists()
    assert c.stale() == []  # restored skills start a fresh clock


def test_restore_refuses_name_collision_and_unknown(env, cur):
    make_skill(env.skills, "twin")
    c = cur.build()
    c.stale()
    cur.clock.now += 31 * DAY
    c.run_pass()
    make_skill(env.skills, "twin")
    with pytest.raises(ValueError, match="already exists"):
        c.restore("twin")
    with pytest.raises(ValueError, match="no archived"):
        c.restore("ghost")


def test_archive_requires_stale_unless_forced(env, cur):
    make_skill(env.skills, "fresh")
    c = cur.build()
    with pytest.raises(ValueError, match="not stale"):
        c.archive("fresh")
    c.archive("fresh", force=True)


def test_record_skill_use_counts(tmp_path):
    path = tmp_path / "u.json"
    record_skill_use("a", now=5.0, path=path)
    record_skill_use("a", now=9.0, path=path)
    data = json.loads(path.read_text())["skills"]["a"]
    assert (data["uses"], data["last_used"], data["first_seen"]) == (2, 9.0, 5.0)


def test_record_skill_use_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    record_skill_use("a", path=blocker / "nested" / "u.json")


def test_cron_referenced_text(tmp_path: Path):
    db = tmp_path / "scheduler.db"
    assert cron_referenced_text(db) == ""
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE scheduler_jobs (name TEXT, payload TEXT)")
    conn.execute(
        "INSERT INTO scheduler_jobs VALUES ('nightly', '{\"task\": \"use report-skill\"}')"
    )
    conn.commit()
    conn.close()
    assert "report-skill" in (cron_referenced_text(db) or "")
    db.write_bytes(b"not a database")
    assert cron_referenced_text(db) is None


async def test_loop_runs_only_when_idle_and_waits_otherwise():
    cfg = SimpleNamespace(
        mode="propose", curator=SimpleNamespace(enabled=True, interval_hours=24.0)
    )
    passes = []
    curator = SimpleNamespace(run_pass=lambda: passes.append(1) or [])
    busy = {"v": True}
    loop = CuratorLoop(
        config_fn=lambda: cfg, curator_fn=lambda: curator, idle_fn=lambda: not busy["v"]
    )
    assert await loop.tick() == BUSY_RETRY_SECONDS and passes == []
    busy["v"] = False
    assert await loop.tick() == 24 * 3600.0 and passes == [1]
    cfg.curator.enabled = False
    await loop.tick()
    assert passes == [1]


async def test_loop_survives_a_failing_pass_and_stops_cleanly():
    cfg = SimpleNamespace(mode="off", curator=SimpleNamespace(enabled=True, interval_hours=1.0))

    def boom():
        raise RuntimeError("disk")

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 1:
            raise __import__("asyncio").CancelledError

    loop = CuratorLoop(
        config_fn=lambda: cfg,
        curator_fn=lambda: SimpleNamespace(run_pass=boom),
        idle_fn=lambda: True,
        sleep=fake_sleep,
    )
    assert await loop.tick() == 3600.0
    loop.start()
    await loop.stop()
