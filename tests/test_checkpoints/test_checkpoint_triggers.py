"""Which tool calls count as file-changing, and which workspace root they land in."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.checkpoints.triggers import is_destructive_command, mutation_target


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "rm a.txt",
        "make clean && rm -f out.o",
        "mv a b",
        "cp -f src dst",
        "cp -rf src dst",
        "sed -i 's/a/b/' f.txt",
        "sed -i.bak s/a/b/ f.txt",
        "truncate -s 0 log.txt",
        "echo hi > out.txt",
        "echo hi >> out.txt",
        "python gen.py 2> err.log",
        "git checkout -- .",
        "git reset --hard HEAD~1",
        "git clean -fd",
        "git -C sub stash",
        "git restore .",
        "dd if=a of=b",
        "find . -name '*.pyc' -delete",
        "sudo rm x",
        "cat a | tee out.txt",
        "Remove-Item -Recurse x",
    ],
)
def test_destructive_commands_are_recognised(command: str) -> None:
    assert is_destructive_command(command)


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "cat a.txt | grep b",
        "git status",
        "git log -p",
        "git diff",
        "pip install pytest",
        "make test 2>&1",
        "echo done > /dev/null",
        "cp a b",
        "sed s/a/b/ f.txt",
        "echo 'a > b'",
        "npm run rm-cache",
        "python script.py 2>&1 | tail",
    ],
)
def test_read_only_commands_are_not(command: str) -> None:
    assert not is_destructive_command(command)


def test_file_tools_map_to_the_workspace_and_relative_path(tmp_path: Path) -> None:
    target = mutation_target("write_file", {"path": str(tmp_path / "src" / "a.py")}, tmp_path)
    assert target is not None
    assert target.root == tmp_path.resolve()
    assert target.files == ("src/a.py",)
    relative = mutation_target("edit_file", {"path": "src/b.py"}, tmp_path)
    assert relative is not None and relative.files == ("src/b.py",)


def test_paths_outside_the_workspace_are_not_checkpointed(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    assert mutation_target("write_file", {"path": str(tmp_path / "other.txt")}, ws) is None
    assert mutation_target("write_file", {"path": "../escape.txt"}, ws) is None
    assert mutation_target("write_file", {"path": str(ws)}, ws) is None
    assert mutation_target("write_file", {"path": ""}, ws) is None


def test_apply_patch_lists_the_files_it_names(tmp_path: Path) -> None:
    patch = (
        "*** Begin Patch\n"
        "*** Add File: new/one.txt\n+hi\n"
        "*** Update File: two.txt\n@@\n-a\n+b\n"
        "*** Delete File: three.txt\n"
        f"*** Update File: {tmp_path.parent / 'elsewhere.txt'}\n@@\n-a\n+b\n"
        "*** End Patch\n"
    )
    target = mutation_target("apply_patch", {"patch": patch}, tmp_path)
    assert target is not None
    assert target.files == ("new/one.txt", "two.txt", "three.txt")
    assert (
        mutation_target("apply_patch", {"patch": "*** Begin Patch\n*** End Patch"}, tmp_path)
        is None
    )


def test_shell_tools_only_trigger_for_destructive_commands(tmp_path: Path) -> None:
    hit = mutation_target("exec_command", {"command": "rm -rf build"}, tmp_path)
    assert hit is not None and hit.root == tmp_path.resolve() and hit.detail == "rm -rf build"
    assert mutation_target("background_process", {"command": "mv a b"}, tmp_path) is not None
    assert mutation_target("exec_command", {"command": "ls"}, tmp_path) is None
    inside = mutation_target("exec_command", {"command": "rm x", "workdir": "sub"}, tmp_path)
    assert inside is not None
    outside = mutation_target(
        "exec_command", {"command": "rm x", "workdir": str(tmp_path.parent)}, tmp_path
    )
    assert outside is None


def test_other_tools_and_missing_workspace_never_trigger(tmp_path: Path) -> None:
    assert mutation_target("read_file", {"path": "a"}, tmp_path) is None
    assert mutation_target("write_file", {"path": "a"}, None) is None
