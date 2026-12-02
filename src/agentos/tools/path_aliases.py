"""Generalised path alias for sandbox / model-hallucinated workspace paths.

The LLM may emit absolute paths that "look like" a workspace but don't
match the gateway's configured ``workspace_root`` byte-for-byte. Three
typical sources observed in production:

* ``/workspace/...`` — the canonical cwd that ``execute_code`` sandboxes
  expose to the model. The LLM sees this in stdout and reuses it in
  subsequent ``read_file`` / ``write_file`` / ``publish_artifact`` calls.
* ``<default-home>/.agentos/workspace/...`` — the default workspace
  pattern. LLMs trained on AgentOS docs may emit this even when the
  gateway has overridden ``workspace_dir`` in config.toml.
* ``<other-home>/.agentos/workspace/...`` — same prior on alternate
  deployments.

Rather than maintain a growing list of known prefixes, we recognise
the **shape**: any absolute path with a segment literally named
``workspace`` is treated as workspace-rooted, and everything **after
the last such segment** becomes the workspace-relative tail. The tail
is then resolved against the real ``workspace_root``.

Examples (with ``workspace_root = <configured-workspace>``):

* ``<default-home>/.agentos/workspace/abstract.tex``
  → tail ``abstract.tex`` → ``<configured-workspace>/abstract.tex``
* ``<other-home>/.agentos/workspace/papers/intro.tex``
  → tail ``papers/intro.tex`` → ``<configured-workspace>/papers/intro.tex``
* ``/workspace/foo`` → ``<configured-workspace>/foo``
* ``<configured-workspace>/x.tex`` (the real path)
  → already under the configured root, returned unchanged
* ``<configured-workspace>/workspace/data.txt`` (a real nested dir)
  → already under the configured root, returned unchanged. Without this
  check the last-segment rewrite would strip the nested ``workspace/``
  and hit ``<configured-workspace>/data.txt`` instead.
* ``/etc/passwd`` — no ``workspace`` segment, ``None`` returned, the
  caller's pre-existing sensitive-path / workspace-strict checks run
  unchanged.
* ``<real-dir>/workspace/notes.md`` where ``<real-dir>/workspace`` is a
  directory on this host outside the configured root (another agent's
  workspace, a checkout that happens to live under a folder named
  ``workspace``) — ``None`` returned. The path names a real location, so
  it is not an alias: rewriting it would list, read or write a different
  file than the one asked for, without saying so. The caller then treats
  it as any other absolute path, with its usual checks.

The alias only fires when ``workspace_root`` is configured and the
input is absolute. Relative paths are left for the caller's existing
"join under workspace_root" logic.
"""

from __future__ import annotations

from pathlib import Path, PurePath

_WORKSPACE_SEGMENT = "workspace"


def _is_rooted_path(raw_path: PurePath) -> bool:
    return raw_path.is_absolute() or bool(raw_path.root)


def names_real_workspace_dir(raw_path: PurePath) -> bool:
    """Whether the outermost ``workspace`` segment of *raw_path* is a real directory.

    ``/workspace/a.md`` and ``<someone-else's-home>/.agentos/workspace/a.md``
    are aliases because nothing is there on this host. When the directory
    the path claims as its workspace exists, the path points into a real
    place and must be left alone. Only the outermost ``workspace`` segment
    is probed: if it is missing, nothing below it exists either. An
    unreadable or malformed location counts as absent, so a path the host
    cannot vouch for keeps its alias meaning.
    """
    parts = raw_path.parts
    for i, segment in enumerate(parts):
        if segment == _WORKSPACE_SEGMENT:
            try:
                return Path(*parts[: i + 1]).expanduser().is_dir()
            except (OSError, RuntimeError, ValueError):
                return False
    return False


def resolve_workspace_alias(raw_path: PurePath, workspace_root: Path | None) -> Path | None:
    """Translate an LLM-supplied absolute path to the real workspace.

    Returns ``None`` when:
      * ``workspace_root`` is unset (no alias resolution possible).
      * ``raw_path`` is not absolute (caller's relative-path branch
        handles it).
      * ``raw_path`` has no path segment literally named ``workspace``.
      * ``raw_path`` lies outside ``workspace_root`` under a ``workspace``
        directory that exists on this host (:func:`names_real_workspace_dir`):
        a real location is never rewritten.

    Otherwise returns ``workspace_root / <tail-after-last-workspace-segment>``
    as a resolved ``strict=False`` Path. Paths already inside
    ``workspace_root`` are returned unchanged so a real nested directory
    named ``workspace`` is not stripped.
    """

    if workspace_root is None or not _is_rooted_path(raw_path):
        return None

    try:
        resolved_root = workspace_root.expanduser().resolve(strict=False)
        resolved_raw = Path(raw_path).expanduser().resolve(strict=False)
        if resolved_raw == resolved_root or resolved_raw.is_relative_to(resolved_root):
            return resolved_raw
    except (OSError, RuntimeError, ValueError):
        pass

    parts = raw_path.parts
    # Use the rightmost workspace boundary so paths shaped like
    # ``/<some-prefix>/workspace/<intended-relative-tail>`` map the tail
    # back into the configured host workspace.
    last_idx = -1
    for i, segment in enumerate(parts):
        if segment == _WORKSPACE_SEGMENT:
            last_idx = i
    if last_idx < 0:
        return None
    if names_real_workspace_dir(raw_path):
        return None

    tail_parts = parts[last_idx + 1 :]
    return (workspace_root.joinpath(*tail_parts)).resolve(strict=False)
