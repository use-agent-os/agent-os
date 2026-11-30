"""Skill curator: remember when skills are used, archive the ones that are not.

``skill_view`` records a use. A pass of the curator lists local (workspace
layer) skills that have gone ``stale_days`` without one and moves them to
``<state>/skills-archive`` — a move, so ``restore`` puts them back untouched.

Never archived: bundled, managed and every other read-only layer, skills the
operator pinned, and any skill whose name appears in a scheduled job. A skill
the curator has not seen before starts its clock when first seen, so turning
the feature on does not archive skills that were in use before usage was
recorded. If the scheduler database cannot be read, nothing is archived.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import structlog

from agentos.learning.store import learning_dir
from agentos.memory.atomic_write import atomic_write_text
from agentos.paths import default_agentos_home

log = structlog.get_logger(__name__)

SECONDS_PER_DAY: Final = 86_400.0


def usage_path() -> Path:
    return learning_dir() / "skill-usage.json"


def archive_dir() -> Path:
    return default_agentos_home() / "skills-archive"


def _load(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    skills = data.get("skills") if isinstance(data, dict) else None
    return (
        {k: v for k, v in skills.items() if isinstance(v, dict)} if isinstance(skills, dict) else {}
    )


def _save(path: Path, skills: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"skills": skills}, indent=2, sort_keys=True))


def record_skill_use(name: str, *, now: float | None = None, path: Path | None = None) -> None:
    """Note that *name* was just used. Never raises: bookkeeping must not break a tool."""
    try:
        target = path or usage_path()
        skills = _load(target)
        entry = skills.setdefault(name, {})
        stamp = now if now is not None else time.time()
        entry["last_used"] = stamp
        entry.setdefault("first_seen", stamp)
        entry["uses"] = int(entry.get("uses", 0)) + 1
        _save(target, skills)
    except Exception as exc:  # noqa: BLE001
        log.debug("learning.usage_record_failed", name=name, error=str(exc))


def cron_referenced_text(db_path: Path) -> str | None:
    """Names and payloads of every scheduled job as one string, ``None`` if unreadable.

    ``""`` means there is no scheduler database (so no jobs). ``None`` means it
    exists but could not be read; callers treat that as "everything is referenced".
    """
    if not db_path.exists():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute("SELECT name, payload FROM scheduler_jobs").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return "\n".join(f"{n}\n{p}" for n, p in rows)


@dataclass
class StaleSkill:
    name: str
    days_unused: float
    uses: int
    path: str


@dataclass
class ArchivedSkill:
    name: str
    archived_at: str
    path: str


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE) is not None


class SkillCurator:
    """Stale-skill detection and the reversible archive."""

    def __init__(
        self,
        loader: Any,
        *,
        stale_days: int = 30,
        cron_text_fn: Callable[[], str | None] | None = None,
        usage_file: Path | None = None,
        archive_root: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._loader = loader
        self._stale_days = stale_days
        self._cron_text_fn = cron_text_fn
        self._usage_file = usage_file or usage_path()
        self._archive_root = archive_root or archive_dir()
        self._clock = clock

    # -- queries ------------------------------------------------------------

    def _local_skills(self) -> list[Any]:
        from agentos.tools.builtin.skill_tools import _MUTABLE_LAYERS

        return [s for s in self._loader.load_all() if s.layer in _MUTABLE_LAYERS]

    def is_pinned(self, name: str) -> bool:
        return bool(_load(self._usage_file).get(name, {}).get("pinned"))

    def stale(self) -> list[StaleSkill]:
        """Local skills past the threshold, oldest first. Starts clocks for new ones."""
        cron_text = self._cron_text_fn() if self._cron_text_fn else ""
        if cron_text is None:
            log.warning("learning.curator_cron_unreadable")
            return []
        now = self._clock()
        usage = _load(self._usage_file)
        changed = False
        out: list[StaleSkill] = []
        for skill in self._local_skills():
            entry = usage.setdefault(skill.name, {})
            if "first_seen" not in entry:
                entry["first_seen"] = now
                changed = True
            if entry.get("pinned") or _mentions(cron_text, skill.name):
                continue
            reference = max(float(entry.get("last_used", 0) or 0), float(entry["first_seen"]))
            idle_days = (now - reference) / SECONDS_PER_DAY
            if idle_days >= self._stale_days:
                out.append(
                    StaleSkill(skill.name, idle_days, int(entry.get("uses", 0)), skill.base_dir)
                )
        if changed:
            _save(self._usage_file, usage)
        out.sort(key=lambda s: -s.days_unused)
        return out

    def archived(self) -> list[ArchivedSkill]:
        out: list[ArchivedSkill] = []
        if not self._archive_root.is_dir():
            return out
        for meta in sorted(self._archive_root.glob("*/curator.json")):
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                out.append(
                    ArchivedSkill(str(data["name"]), str(data["archived_at"]), str(meta.parent))
                )
            except (OSError, ValueError, KeyError):
                continue
        return out

    # -- mutations ----------------------------------------------------------

    def pin(self, name: str, pinned: bool = True) -> None:
        if self._loader.get_by_name(name) is None and not self.is_pinned(name):
            raise ValueError(f"no skill named {name!r}")
        usage = _load(self._usage_file)
        entry = usage.setdefault(name, {"first_seen": self._clock()})
        entry["pinned"] = pinned
        _save(self._usage_file, usage)

    def archive(self, name: str, *, force: bool = False) -> ArchivedSkill:
        """Move a local skill into the archive.

        Refuses pinned, cron-referenced and read-only-layer skills; *force*
        only waives the staleness expectation, never these exemptions.
        """
        skill = next((s for s in self._local_skills() if s.name == name), None)
        if skill is None:
            raise ValueError(f"{name!r} is not a local (workspace) skill; only those are archived")
        if self.is_pinned(name):
            raise ValueError(f"{name!r} is pinned")
        cron_text = self._cron_text_fn() if self._cron_text_fn else ""
        if cron_text is None or _mentions(cron_text, name):
            raise ValueError(f"{name!r} is referenced by a scheduled job (or jobs are unreadable)")
        if not force and name not in {s.name for s in self.stale()}:
            raise ValueError(f"{name!r} is not stale")
        source = Path(skill.base_dir)
        stamp = datetime.fromtimestamp(self._clock(), UTC).strftime("%Y%m%dT%H%M%SZ")
        dest = self._archive_root / f"{name}__{stamp}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        archived_at = datetime.fromtimestamp(self._clock(), UTC).isoformat(timespec="seconds")
        atomic_write_text(
            dest / "curator.json",
            json.dumps({"name": name, "archived_at": archived_at, "from": str(source)}),
        )
        self._loader.invalidate_cache()
        log.info("learning.skill_archived", name=name)
        return ArchivedSkill(name, archived_at, str(dest))

    def restore(self, name: str) -> Path:
        """Move the newest archive of *name* back to the workspace skills directory."""
        candidates = [a for a in self.archived() if a.name == name]
        if not candidates:
            raise ValueError(f"no archived skill named {name!r}")
        if self._loader.workspace_dir is None:
            raise ValueError("no workspace skill directory configured")
        if self._loader.get_by_name(name) is not None:
            raise ValueError(f"a skill named {name!r} already exists")
        newest = max(candidates, key=lambda a: a.archived_at)
        target = Path(self._loader.workspace_dir) / name
        shutil.move(newest.path, str(target))
        (target / "curator.json").unlink(missing_ok=True)
        # Restarting the clock: a restored skill is not stale the moment it returns.
        usage = _load(self._usage_file)
        usage.setdefault(name, {})["first_seen"] = self._clock()
        _save(self._usage_file, usage)
        self._loader.invalidate_cache()
        log.info("learning.skill_restored", name=name)
        return target

    def run_pass(self) -> list[ArchivedSkill]:
        """Archive every stale skill; one failure does not stop the rest."""
        done: list[ArchivedSkill] = []
        for item in self.stale():
            try:
                done.append(self.archive(item.name))
            except (ValueError, OSError) as exc:
                log.warning("learning.curator_archive_failed", name=item.name, error=str(exc))
        return done
