"""``grep_search`` / ``glob_search`` / ``read_file`` as code-navigation tools.

Searching a checkout used to visit every file under the base -- ``.git``,
``node_modules``, virtualenvs, other worktrees -- which made one search take
minutes and returned copies of a file the model then edited by mistake. A read
with no ``limit`` returned the whole file however long. These tests pin the
contract that replaced that: junk and ``.gitignore``'d paths are skipped unless
asked for, results are capped with a notice, and a partial read says so.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agentos.tools.builtin import filesystem as fs
from agentos.tools.search_ignore import IgnoreRules, walk
from agentos.tools.types import SafeToolError


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("needle = in git store\n")
    (tmp_path / ".gitignore").write_text("build/\n*.log\n/.claude/\n!keep.log\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("alpha\nneedle = 1\nomega\n")
    (tmp_path / "src" / "util.py").write_text("def helper():\n    return 'Needle'\n")
    (tmp_path / "node_modules" / "dep").mkdir(parents=True)
    (tmp_path / "node_modules" / "dep" / "index.js").write_text("needle()\n")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "app.py").write_text("needle = 'built copy'\n")
    (tmp_path / ".claude" / "worktrees" / "wt" / "src").mkdir(parents=True)
    (tmp_path / ".claude" / "worktrees" / "wt" / "src" / "app.py").write_text("needle = 2\n")
    (tmp_path / "debug.log").write_text("needle logged\n")
    (tmp_path / "keep.log").write_text("needle kept\n")
    return tmp_path


def _rel(output: str, repo: Path) -> list[str]:
    """Result lines with the repo prefix dropped and ``/`` separators on every OS."""
    return [line.replace(str(repo) + os.sep, "").replace("\\", "/") for line in output.splitlines()]


# ── what a search skips ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_grep_skips_vcs_dependencies_and_gitignored_paths(repo: Path) -> None:
    out = await fs.grep_search("needle", str(repo))
    assert _rel(out, repo) == ["keep.log:1: needle kept", "src/app.py:2: needle = 1"]


@pytest.mark.asyncio
async def test_grep_include_ignored_searches_everything(repo: Path) -> None:
    out = await fs.grep_search("needle", str(repo), include_ignored=True)
    files = {line.split(":")[0] for line in _rel(out, repo)}
    assert {".git/config", "node_modules/dep/index.js", "build/app.py", "debug.log"} <= files


@pytest.mark.asyncio
async def test_grep_aimed_at_a_skipped_directory_searches_it(repo: Path) -> None:
    # Naming an ignored directory as the base is asking for it.
    out = await fs.grep_search("needle", str(repo / ".claude" / "worktrees" / "wt"))
    assert _rel(out, repo) == [".claude/worktrees/wt/src/app.py:1: needle = 2"]
    out = await fs.grep_search("needle", str(repo / "node_modules"))
    assert _rel(out, repo) == ["node_modules/dep/index.js:1: needle()"]


@pytest.mark.asyncio
async def test_grep_no_match_says_when_paths_were_skipped(repo: Path) -> None:
    out = await fs.grep_search("built copy", str(repo))
    assert out.startswith("No matches for 'built copy' (")
    assert "include_ignored=true" in out
    # Nothing skipped, nothing to hint at.
    assert await fs.grep_search("absent", str(repo / "src")) == "No matches for 'absent'"


@pytest.mark.asyncio
async def test_glob_skips_ignored_copies_of_the_same_file(repo: Path) -> None:
    out = await fs.glob_search("**/app.py", str(repo))
    assert _rel(out, repo) == ["src/app.py"]
    out = await fs.glob_search("**/app.py", str(repo), include_ignored=True)
    assert set(_rel(out, repo)) == {
        "src/app.py",
        "build/app.py",
        ".claude/worktrees/wt/src/app.py",
    }


@pytest.mark.asyncio
async def test_glob_pattern_naming_a_skipped_directory_is_honoured(repo: Path) -> None:
    out = await fs.glob_search("node_modules/**/*.js", str(repo))
    assert _rel(out, repo) == ["node_modules/dep/index.js"]


@pytest.mark.asyncio
async def test_glob_caps_results_and_says_so(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"f{index}.txt").write_text("x")
    out = await fs.glob_search("*.txt", str(tmp_path), max_results=2)
    lines = out.splitlines()
    assert [Path(line).name for line in lines[:2]] == ["f0.txt", "f1.txt"]
    assert lines[2].startswith("(Showing 2 of 5 paths.")


def test_gitignore_rules_nested_anchored_and_negated(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("*.tmp\n/top.txt\ndocs/**/draft-*.md\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / ".gitignore").write_text("generated/\n!important.tmp\n")
    rules = IgnoreRules(tmp_path)
    rules.load(tmp_path / "pkg")

    def skipped(rel: str, *, is_dir: bool = False) -> bool:
        return rules.skips(tmp_path / rel, is_dir=is_dir)

    assert skipped("a.tmp") and skipped("pkg/b.tmp")
    assert not skipped("pkg/important.tmp")  # negated by the nested file
    assert skipped("top.txt") and not skipped("pkg/top.txt")  # anchored to the root
    assert skipped("docs/x/y/draft-1.md") and not skipped("docs/final.md")
    assert skipped("pkg/generated", is_dir=True)
    assert not skipped("generated", is_dir=True)  # the nested rule stays in pkg/
    assert not skipped("pkg/generated")  # 'generated/' names a directory only


def test_walk_prunes_skipped_directories_and_counts_them(repo: Path) -> None:
    rules = IgnoreRules(repo)
    seen = {path.relative_to(repo).as_posix() for path, _ in walk(repo, rules)}
    assert seen == {".gitignore", "keep.log", "src", "src/app.py", "src/util.py"}
    assert rules.skipped == 5  # .git, .claude, build, node_modules, debug.log


# ── grep output ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_grep_ignore_case_files_and_count_modes(repo: Path) -> None:
    src = str(repo / "src")
    assert "util.py" not in await fs.grep_search("needle", src)
    out = await fs.grep_search("needle", src, ignore_case=True, output_mode="files")
    assert _rel(out, repo) == ["src/app.py", "src/util.py"]
    out = await fs.grep_search("e", src, output_mode="count")
    assert _rel(out, repo) == ["src/app.py: 2", "src/util.py: 2"]


@pytest.mark.asyncio
async def test_grep_context_lines_are_marked_and_groups_separated(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("l1\nhit one\nl3\nl4\nl5\nl6\nhit two\nhit three\nl9\n")
    out = await fs.grep_search("hit", str(target), context=1)
    assert out.replace(str(target), "a") == "\n".join(
        [
            "a-1- l1",
            "a:2: hit one",
            "a-3- l3",
            "--",
            "a-6- l6",
            "a:7: hit two",
            "a:8: hit three",
            "a-9- l9",
        ]
    )


@pytest.mark.asyncio
async def test_grep_truncation_is_announced(tmp_path: Path) -> None:
    (tmp_path / "many.txt").write_text("x\n" * 10)
    out = await fs.grep_search("x", str(tmp_path), max_results=3)
    lines = out.splitlines()
    assert len(lines) == 4
    assert lines[-1].startswith("(Showing the first 3 matches; there are more.")
    # Exactly at the cap is not a truncation.
    assert "Showing" not in await fs.grep_search("x", str(tmp_path), max_results=10)


@pytest.mark.asyncio
async def test_grep_cuts_very_long_lines(tmp_path: Path) -> None:
    (tmp_path / "min.js").write_text("needle" + "a" * 5000 + "\n")
    out = await fs.grep_search("needle", str(tmp_path))
    assert len(out) < 700
    assert out.endswith("… [line cut: 5006 chars]")


@pytest.mark.asyncio
async def test_grep_rejects_an_unknown_output_mode(tmp_path: Path) -> None:
    with pytest.raises(SafeToolError, match="Invalid output_mode 'lines'"):
        await fs.grep_search("x", str(tmp_path), output_mode="lines")


# ── read_file windows ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_file_whole_small_file_has_no_footer(tmp_path: Path) -> None:
    target = tmp_path / "small.txt"
    target.write_bytes(b"a\nb\n")
    assert await fs.read_file(str(target)) == "1\ta\n2\tb\n"


@pytest.mark.asyncio
async def test_read_file_defaults_to_a_bounded_window(tmp_path: Path) -> None:
    target = tmp_path / "big.txt"
    total = fs.READ_FILE_DEFAULT_LIMIT + 500
    target.write_text("".join(f"line {n}\n" for n in range(1, total + 1)))
    out = await fs.read_file(str(target))
    lines = out.splitlines()
    assert len(lines) == fs.READ_FILE_DEFAULT_LIMIT + 1
    assert lines[-2] == f"{fs.READ_FILE_DEFAULT_LIMIT}\tline {fs.READ_FILE_DEFAULT_LIMIT}"
    assert lines[-1] == (
        f"(Showing lines 1-{fs.READ_FILE_DEFAULT_LIMIT} of {total}."
        f" Use offset={fs.READ_FILE_DEFAULT_LIMIT + 1} to continue.)"
    )


@pytest.mark.asyncio
async def test_read_file_window_footer_and_past_the_end(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    target.write_bytes(b"a\nb\nc\nd")  # no trailing newline
    assert await fs.read_file(str(target), offset=2, limit=2) == (
        "2\tb\n3\tc\n(Showing lines 2-3 of 4. Use offset=4 to continue.)"
    )
    assert await fs.read_file(str(target), offset=3) == "3\tc\n4\td\n(Showing lines 3-4 of 4.)"
    assert await fs.read_file(str(target), offset=9) == (
        f"({target} has 4 lines; offset 9 is past the end.)"
    )


@pytest.mark.asyncio
async def test_read_file_cuts_a_very_long_line(tmp_path: Path) -> None:
    target = tmp_path / "min.js"
    target.write_text("x" * 5000 + "\nshort\n")
    out = await fs.read_file(str(target))
    first, second, footer = out.splitlines()
    assert first == "1\t" + "x" * fs.READ_FILE_MAX_LINE_CHARS + "… [line cut: 5000 chars]"
    assert second == "2\tshort"
    assert "1 long line(s) cut" in footer
