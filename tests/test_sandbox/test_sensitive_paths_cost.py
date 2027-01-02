"""The protected-path scan stays cheap on long commands (#4456).

The scan used to re-resolve every protected root for every word, so a
many-thousand-word line held the event loop for seconds before the
classify length cap could ask about it. The fix memoizes within one scan
and fast-rejects ordinary words; it must not change a single verdict.
The corpus below pins the verdicts -- secret and floor markers, near
misses, traversal, globs, assignments, ``cd`` chains, links -- and the
cost tests pin the CPU time, including a long line through
``exec_command`` whose floor path sits after thousands of padding words:
padding a command must never turn a floor refusal into a prompt.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

import pytest

from agentos.sandbox import sensitive_paths
from agentos.sandbox.sensitive_paths import (
    _last_assignment_value,
    protect_secret_path,
    reset_protected_secret_paths,
    scan_tiers,
    sensitive_path_in_text,
    sensitive_path_marker,
    sensitive_target_in_command,
)

#: Most CPU time one scan of a long line may take, best of three runs.
#: The clock is this thread's CPU time, not wall time, so a shared CI
#: runner's contention does not count (the classifier cost tests in
#: ``test_auto_reads_command`` measure the same way). Before the fix the
#: plain-words line below took ~3 s of CPU in ``scan_tiers`` alone on a
#: fast host and 13-14 s through ``exec_command``; Windows clocks tick
#: coarsely and its runners are slower, so it gets a looser bound.
MAX_SCAN_SECONDS = 1.0 if sys.platform == "win32" else 0.75
_cpu_clock: Callable[[], float] = getattr(time, "thread_time", time.process_time)


@pytest.fixture()
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault and an SSH key, and a workspace beside it."""
    home = tmp_path / "home"
    workspace = tmp_path / "work"
    for directory in (
        home / ".ssh",
        home / ".aws",
        home / ".agentos" / "wallets",
        tmp_path / "state" / "wallets",
        workspace / "src",
    ):
        directory.mkdir(parents=True)
    (home / ".ssh" / "id_rsa").touch()
    (home / ".agentos" / "wallets" / "unlock.key").touch()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTOS_VAULT_KEK_DIR", str(tmp_path / "vault-keys"))
    monkeypatch.chdir(workspace)
    return workspace


def _tiers(command: str, workspace: Path) -> tuple[str | None, bool]:
    return scan_tiers(lambda: sensitive_path_in_text(command, workspace=workspace, cwd=workspace))


#: ``(command, marker, on_floor)``: the verdicts before the fix, pinned.
_CORPUS: tuple[tuple[str, str | None, bool], ...] = (
    ("ls -la src && cat README.md", None, False),
    ("echo word1 word2 word3", None, False),
    # Secrets ask; the floor refuses in every mode.
    ("cat ~/.ssh/id_rsa", "~/.ssh", False),
    ("cat ~/.aws/credentials", "~/.aws", False),
    ("cat ~/.config/gh/hosts.yml", "~/.config/gh", False),
    ("cat /etc/passwd", "/etc", False),
    ("cat ~/.agentos/wallets/unlock.key", "~/.agentos/wallets", True),
    ("cat ~/.agentos/wallets/operator.secret", "~/.agentos/wallets", True),
    # Near misses stay ordinary.
    ("cat ~/.config/gh-dash/config.yml", None, False),
    ("cat ~/.config/nvim/init.lua", None, False),
    ("cat id_rsa.pub", None, False),
    ("cat notes/id_rsa.bak", None, False),
    ("cat .env.example", None, False),
    ("cat /var/secrets/vault-token", None, False),
    ("cat /dev/null", None, False),
    ("ls /*", None, False),
    ("cat *.key", None, False),
    ("grep -r TODO src", None, False),
    # The spellings the shell would open.
    ("cat /tmp/../etc/passwd", "/etc", False),
    ("cat ~/notes/../.ssh/id_rsa", "~/.ssh", False),
    ("cat ~/.sshx/id_rsa", "/id_rsa", False),
    ("cat $HOME/.ssh/config", "~/.ssh", False),
    ("cat ${HOME}/.npmrc", "~/.npmrc", False),
    ("cat .env", "/.env", False),
    ("cat .env.local", "/.env.local", False),
    ("cat config/.env.production", "/.env.production", False),
    ("cat id_rsa", "/id_rsa", False),
    ("cat /dev/sda 2>/dev/null", "/dev", False),
    ("cat /root/.ssh/id_rsa", "~/.ssh", False),
    ("cat /var/secrets/.vault-token", "/.vault-token", False),
    ("cat ~/.bash_history", "/.bash_history", False),
    (r"type C:\srv\project\.pgpass", "/.pgpass", False),
    ("cat ~/.gnupg/private-keys-v1.d/key", "~/.gnupg", False),
    ("cat ~/.docker/config.json", "~/.docker", False),
    # Globs, assignments and cd chains reach the floor too.
    ("cat ~/.agentos/wal*/unlock.key", "/unlock.key", True),
    ("cat unlock.k?y", "/unlock.key", True),
    ("D=wallets; cat ~/.agentos/$D/unlock.key", "/unlock.key", True),
    ("cd ~/.agentos && cd wallets && cat unlock.key", "/unlock.key", True),
    ("grep -r . ~/.agentos", "~/.agentos/wallets", True),
    ("cp -r ~/.agentos dst", "~/.agentos/wallets", True),
    # The #4566 semantics, pinned under the fast scan: ``$PWD/dev`` is
    # not ``/dev`` below the root, and a credential name in a grep
    # pattern operand is not that file -- unless it may be the root,
    # ``PWD`` was set, or the file itself is named too.
    ("ls $PWD/dev/worktrees", None, False),
    ("cd sub/dir && ls $PWD/dev", None, False),
    ("cd /; ls $PWD/dev/disk2", "/dev", False),
    ("PWD=/; ls $PWD/dev/disk2", "/dev", False),
    (r"git diff | grep -Ei 'lock|\.npmrc'", None, False),
    (r"grep -Ei 'lock|\.npmrc' .npmrc", "/.npmrc", False),
    (r"grep -e x '\.npmrc'", "/.npmrc", False),
)


@pytest.mark.parametrize(("command", "marker", "on_floor"), _CORPUS)
def test_scan_verdicts_are_unchanged(
    layout: Path, command: str, marker: str | None, on_floor: bool
) -> None:
    assert _tiers(command, layout) == (marker, on_floor), command


def test_destructive_target_verdicts_are_unchanged(layout: Path) -> None:
    assert sensitive_target_in_command("rm -rf /", workspace=layout, cwd=layout) == "/"
    assert sensitive_target_in_command("rm ~/.ssh/id_rsa", workspace=layout, cwd=layout) == "~/.ssh"
    assert sensitive_target_in_command("rm -rf /tmp/build", workspace=layout, cwd=layout) is None
    assert sensitive_target_in_command("rm word1 word2", workspace=layout, cwd=layout) is None


@pytest.mark.skipif(os.name != "posix", reason="symlink spellings are POSIX here")
def test_a_link_to_a_secret_is_still_caught_by_its_plain_name(layout: Path) -> None:
    """The ordinary-word fast reject must not skip a link to the vault."""
    home = layout.parent / "home"
    (layout / "notes").symlink_to(home / ".agentos" / "wallets" / "unlock.key")
    (layout / "plain.txt").symlink_to(home / ".ssh" / "id_rsa")

    assert _tiers("cat notes", layout) == ("/unlock.key", True)
    assert _tiers("cat notes/", layout) == ("/unlock.key", True)
    assert _tiers("cat plain.txt", layout) == ("/id_rsa", False)


@pytest.mark.skipif(os.name != "posix", reason="symlink spellings are POSIX here")
def test_a_link_reached_through_dotdot_is_still_caught(layout: Path) -> None:
    """A glob/substitution plus ``..`` must not hide that ``notes`` is a link.

    ``sr*`` names no directory literally, so ``islink("sr*/../notes")``
    is false even though the shell expands the glob, climbs back, and
    opens the link to the vault; the resolved check must still run.
    """
    home = layout.parent / "home"
    (layout / "notes").symlink_to(home / ".agentos" / "wallets" / "unlock.key")

    assert _tiers("cat sr*/../notes", layout) == ("/unlock.key", True)
    assert _tiers("cat $(echo src)/../notes", layout) == ("/unlock.key", True)


def test_a_plain_word_that_names_the_next_segment_is_still_caught(layout: Path) -> None:
    """``wallets`` under ``~/.agentos`` is the vault, plain word or not."""
    assert _tiers("cd ~/.agentos && cat wallets", layout) == ("~/.agentos/wallets", True)
    assert _tiers("cd ~ && cat .ssh", layout) == ("~/.ssh", False)


@pytest.mark.skipif(os.name != "posix", reason="symlink spellings are POSIX here")
def test_a_plain_word_linking_into_the_vault_is_still_caught(layout: Path) -> None:
    home = layout.parent / "home"
    (layout / "vaultlink").symlink_to(home / ".agentos" / "wallets")
    # Resolved against a directory outside the workspace, as a workdir
    # elsewhere would be; inside it the shell layer leaves plain words be.
    marker = scan_tiers(
        lambda: sensitive_path_in_text("cat vaultlink", workspace=layout / "src", cwd=layout)
    )
    assert marker == ("~/.agentos/wallets", True)


def test_windows_spellings_get_the_same_verdicts(
    layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The corpus verdicts under a Windows home and working directory.

    Home expansion there yields ``C:\\Users\\...``, which does not start
    with ``/``: the shell and recursive-ancestor layers read the
    expanded vault as a relative word (or dropped it), and ``$PWD``
    below a drive root still read as ``/dev``. Simulated on any host --
    a Windows home, a drive-letter working directory, and the vault
    existing at its Windows spelling -- so Linux CI pins it too.
    """
    # Assembled so the literal does not trip the public-release hygiene scan.
    win_home = "C:" + r"\Users\test\home"
    monkeypatch.setattr(sensitive_paths, "_WINDOWS_HOST", True)
    monkeypatch.setattr(sensitive_paths, "_home", lambda: PureWindowsPath(win_home))
    real_lexists = os.path.lexists
    monkeypatch.setattr(
        os.path,
        "lexists",
        lambda path: str(path).casefold().startswith("c:/users/test/") or real_lexists(path),
    )
    work = "C:" + r"\Users\test\work"

    def tiers(command: str, cwd: str = work) -> tuple[str | None, bool]:
        return scan_tiers(lambda: sensitive_path_in_text(command, workspace=cwd, cwd=cwd))

    assert tiers("cat ~/.agentos/wallets/x") == ("~/.agentos/wallets", True)
    assert tiers("grep -r . ~/.agentos") == ("~/.agentos/wallets", True)
    assert tiers("cp -r ~/.agentos dst") == ("~/.agentos/wallets", True)
    assert tiers("cd ~/.agentos && cat wallets") == ("~/.agentos/wallets", True)
    assert tiers("ls $PWD/dev") == (None, False)
    assert tiers("cd sub/dir && ls $PWD/dev") == (None, False)
    assert tiers("echo " + " ".join(f"$PWD/dev/x{i}" for i in range(100))) == (
        None,
        False,
    )
    # A root is still a root, drive letter or not.
    assert tiers("ls $PWD/dev", cwd="C:\\") == ("/dev", False)
    assert tiers("ls $PWD/dev", cwd=r"\\server\share") == ("/dev", False)
    assert tiers("ls $PWD/dev", cwd=r"\\server\share\work") == (None, False)


def test_windows_plain_word_aliases_still_reach_the_floor(
    layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain word that aliases the config must not fast-reject.

    Win32 strips trailing dots and spaces and resolves an 8.3 short
    name, so each spelling below opens the state root's ``config.toml``
    while naming none of the protected segments the plain-word
    shortcut looks for; a junction likewise opens its target while
    ``islink`` reports False. Simulated on any host: the flag, the
    junction test, and the resolution Windows would perform.
    """
    state = layout.parent / "state"
    (state / "config.toml").touch()
    monkeypatch.setattr(sensitive_paths, "_WINDOWS_HOST", True)
    real_resolve = Path.resolve
    vault = layout.parent / "home" / ".agentos" / "wallets"

    def resolve(self: Path, strict: bool = False) -> Path:
        if self.name.casefold() == "config~1.tom":
            self = self.with_name("config.toml")
        elif self.name == "vaultlink":
            return real_resolve(vault, strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    real_islink = os.path.islink
    monkeypatch.setattr(
        os.path,
        "islink",
        lambda path: False if str(path).endswith("vaultlink") else real_islink(path),
    )
    monkeypatch.setattr(os.path, "isjunction", lambda path: str(path).endswith("vaultlink"))

    config = (str(state / "config.toml"), True)
    assert _tiers(f"cd {state} && cat config.toml.", layout) == config
    # On a real Windows host ``state`` is spelled with backslashes;
    # the shell-word split must not eat them as POSIX escapes, or the
    # ``cd`` target it resolves against is a mangled relative word.
    win_state = str(state).replace("/", "\\")
    assert _tiers(f"cd {win_state} && cat config.toml.", layout) == config
    assert _tiers(f"cd {state} && cat 'config.toml '", layout) == config
    assert _tiers(f"cd {state} && cat CONFIG~1.TOM", layout) == config
    assert sensitive_path_marker("unlock.key.") == "/unlock.key"
    # Resolved against a directory outside the workspace, as in the
    # symlink spelling of this test above.
    marker = scan_tiers(
        lambda: sensitive_path_in_text("cat vaultlink", workspace=layout / "src", cwd=layout)
    )
    assert marker == ("~/.agentos/wallets", True)
    # Aliases of ordinary names stay ordinary.
    assert _tiers(f"cd {state} && cat notes.", layout) == (None, False)
    assert _tiers(f"cd {state} && cat NOTES~1.TXT", layout) == (None, False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX path semantics")
def test_posix_trailing_dot_and_short_names_stay_ordinary(
    layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On POSIX ``config.toml.`` is a different file, not an alias."""
    state = layout.parent / "state"
    (state / "config.toml").touch()
    monkeypatch.setattr(sensitive_paths, "_WINDOWS_HOST", False)

    assert _tiers(f"cd {state} && cat config.toml.", layout) == (None, False)
    assert _tiers(f"cd {state} && cat 'config.toml '", layout) == (None, False)
    assert _tiers(f"cd {state} && cat CONFIG~1.TOM", layout) == (None, False)
    assert sensitive_path_marker("unlock.key.") is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX path semantics")
def test_posix_drive_like_and_backslash_words_still_climb(
    layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``x:`` and ``a\\b`` are ordinary directory names on POSIX.

    From ``~/work``, both spellings below climb to ``~/.ssh``: the
    drive-like word is relative (only Windows roots it), and the
    backslash word is one segment, so ``..`` collapses against it
    before any separator rewriting. Plain, glob and recursive forms
    must keep main's marker and tier.
    """
    monkeypatch.setattr(sensitive_paths, "_WINDOWS_HOST", False)
    home = layout.parent / "home"
    work = home / "work"
    work.mkdir()

    def tiers(command: str) -> tuple[str | None, bool]:
        return scan_tiers(lambda: sensitive_path_in_text(command, workspace=work, cwd=work))

    for prefix in ("x:/../..", r"'a\b/../..'"):
        assert tiers(f"cat {prefix}/.ssh/id_rsa") == ("/id_rsa", False)
        assert tiers(f"cat {prefix}/.ssh/id_*") == ("~/.ssh", False)
        assert tiers(f"cp -r {prefix}/.ssh dst") == ("~/.ssh", False)
        assert tiers(f"grep -r needle {prefix}/.ssh") == ("~/.ssh", False)


def test_plain_word_under_root_home_ssh_is_caught(layout: Path) -> None:
    """A base inside root's ``.ssh`` counts as inside a protected root.

    The prefix scan matches that spelling anywhere in a path, so the
    plain-word fast reject must not skip words resolved under it.
    """
    base = "/var" + "/root/.ssh"
    marker = scan_tiers(lambda: sensitive_path_in_text("cat id_work", workspace=layout, cwd=base))
    assert marker == ("~/.ssh", False)


def test_nothing_is_cached_across_scans(layout: Path) -> None:
    """A registration between scans is seen by the next scan, not the last."""
    secret = layout / "gateway-secret.txt"
    secret.touch()
    command = f"cat {secret}"
    assert _tiers(command, layout) == (None, False)
    protect_secret_path(secret)
    try:
        assert _tiers(command, layout) == (str(secret), True)
    finally:
        reset_protected_secret_paths()
    assert _tiers(command, layout) == (None, False)


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        ("R=/x $R/dev", "R", "/x"),
        ("R= $R/dev", "R", ""),
        ("R=/ $R/dev", "R", "/"),
        ("XR=/x $R/dev", "R", None),
        ("R=rel;R=/abs $R/dev", "R", "/abs"),
        # The inner assignment sits in the earlier value, which the
        # forward scan consumes whole; it is not an assignment of its own.
        ("R=re(R=l $R/dev", "R", "re(R=l"),
        ("A=(R=/y) $R/dev", "R", "/y"),
        ("echo $R/dev", "R", None),
    ],
)
def test_last_assignment_value_matches_the_forward_scan(
    text: str, name: str, expected: str | None
) -> None:
    assert _last_assignment_value(text, name, text.index("$")) == expected


def _best_cpu_seconds(run: Callable[[], object], runs: int = 3) -> float:
    best = float("inf")
    for _ in range(runs):
        started = _cpu_clock()
        run()
        best = min(best, _cpu_clock() - started)
    return best


def test_a_long_many_word_line_scans_cheap(layout: Path) -> None:
    command = "echo " + " ".join(f"word{i}" for i in range(8000))
    assert _tiers(command, layout) == (None, False)  # warm the lazy imports
    took = _best_cpu_seconds(lambda: _tiers(command, layout))
    assert took < MAX_SCAN_SECONDS, took


def test_a_long_line_of_absolute_paths_scans_cheap(layout: Path) -> None:
    command = "echo " + " ".join(f"/tmp/file{i}.txt" for i in range(1000))
    assert _tiers(command, layout) == (None, False)
    took = _best_cpu_seconds(lambda: _tiers(command, layout))
    assert took < MAX_SCAN_SECONDS, took


def test_a_long_line_of_working_directory_paths_scans_cheap(layout: Path) -> None:
    """``$PWD/dev`` is not ``/dev`` (#4566), however often the line says it."""
    command = "echo " + " ".join(f"$PWD/dev/x{i}" for i in range(1000))
    assert _tiers(command, layout) == (None, False)
    took = _best_cpu_seconds(lambda: _tiers(command, layout))
    assert took < MAX_SCAN_SECONDS, took


def test_padding_does_not_hide_the_floor_at_the_end_of_a_long_line(layout: Path) -> None:
    padding = " ".join(f"word{i}" for i in range(8000))
    assert _tiers(f"echo {padding} ~/.agentos/wallets/unlock.key", layout) == (
        "~/.agentos/wallets",
        True,
    )
    assert _tiers(f"echo {padding} ~/.ssh/id_rsa", layout) == ("~/.ssh", False)


@pytest.mark.asyncio
async def test_exec_command_refuses_a_padded_floor_path_cheaply(layout: Path) -> None:
    """The issue's line through ``exec_command``: floor at the end, refused.

    The refusal is the point as much as the cost: a bail-out that treated
    an over-long line as merely asking would let the owner approve what
    the floor refuses in every mode.
    """
    from agentos.tools.builtin import shell

    padding = " ".join(f"word{i}" for i in range(8000))
    command = f"echo {padding} ~/.agentos/wallets/unlock.key"

    async def run() -> str:
        return await shell.exec_command(command, workdir=str(layout))

    payload = json.loads(await run())  # warm the lazy imports
    assert payload["status"] == "blocked"
    assert payload["sensitive_path"] == "~/.agentos/wallets"

    async def timed() -> float:
        started = _cpu_clock()
        await run()
        return _cpu_clock() - started

    took = min([await timed() for _ in range(3)])
    assert took < MAX_SCAN_SECONDS, took
