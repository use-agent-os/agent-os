"""Bundled agent role templates and the team preset built from them.

A role is a small directory of workspace files shipped as package data under
``role_templates/<role>/``: an ``AGENTS.md`` operating contract (the one file
spawned sessions are sure to load), the ``SOUL.md`` / ``IDENTITY.md`` the
workspace bootstrap reads, and ``role.toml`` metadata. Seeding a role never
overwrites a file that already exists, unless the caller asks for it.

A team can also be built from custom roles (:class:`CustomRole`): the same
three files, written from the persona, instructions, name and avatar given.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

from agentos.gateway.config import AgentEntryConfig, AgentSubagentDefaults, GatewayConfig
from agentos.identity.bootstrap import (
    CORE_BOOTSTRAP_TEMPLATE_FILENAMES,
    ONE_SHOT_BOOTSTRAP_FILENAME,
    WORKSPACE_STATE_DIRNAME,
    ensure_agent_workspace,
)
from agentos.session.keys import normalize_agent_id
from agentos.text_encoding import BOM_PROBE_BYTES, bom_encoding

COORDINATOR_ROLE = "coordinator"
SPECIALIST_ROLES: tuple[str, ...] = ("researcher", "writer", "reviewer")
ROLE_NAMES: tuple[str, ...] = (COORDINATOR_ROLE, *SPECIALIST_ROLES)

#: Workspace files a role seeds, in write order.
ROLE_FILE_NAMES: tuple[str, ...] = ("AGENTS.md", "SOUL.md", "IDENTITY.md")

TEAM_PRESET = "team"

#: The most roles one custom team may have, coordinator included.
MAX_TEAM_ROLES = 12
#: The largest seed file a custom role or ``agent.persona.set`` may write, in UTF-8 bytes.
MAX_SEED_FILE_BYTES = 8 * 1024
#: The longest team prefix, and the longest agent id ``<prefix>-<role>`` it may make.
MAX_PREFIX_CHARS = 40
MAX_TEAM_AGENT_ID_CHARS = 64

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: Windows device names: a directory called one of these cannot be created there.
_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


class UnknownRoleError(ValueError):
    """Raised for a role name the package does not bundle."""


class UnsafeWorkspaceError(ValueError):
    """Raised when a role cannot be written into a workspace safely."""


@dataclass(frozen=True)
class RoleTemplate:
    """One bundled role: metadata plus the workspace files it seeds."""

    name: str
    title: str
    emoji: str
    description: str
    files: dict[str, str]


@dataclass(frozen=True)
class RoleApplication:
    """What seeding a role into a workspace did."""

    workspace: Path
    written: tuple[str, ...]
    kept: tuple[str, ...]
    created: tuple[str, ...] = ()
    """Every path (relative to the workspace) this call created, role files included."""
    created_root: Path | None = None
    """The topmost directory this call created, when the workspace did not exist."""
    replaced: dict[str, str] = field(default_factory=dict)
    """Files this call overwrote (only when asked to), with what they held before."""


@dataclass(frozen=True)
class CustomRole:
    """One role of a custom team, as ``team.create`` with ``roles`` (or ``--roles``) gives it.

    Every field is already validated: *key* is a safe id, the texts are within
    :data:`MAX_SEED_FILE_BYTES` and hold no credential.
    """

    key: str
    name: str
    description: str | None = None
    persona: str | None = None
    instructions: str | None = None
    skills: tuple[str, ...] | None = None
    model: str | None = None
    avatar: str | None = None


@dataclass(frozen=True)
class TeamMember:
    """One planned member of a team: the preset's, or a custom role's."""

    role: str
    agent_id: str
    workspace: Path
    custom: CustomRole | None = None
    lead: bool = False
    """For a custom role: whether it is the team's coordinator."""

    @property
    def is_coordinator(self) -> bool:
        return self.lead if self.custom is not None else self.role == COORDINATOR_ROLE


def role_names() -> tuple[str, ...]:
    return ROLE_NAMES


def load_role(name: str) -> RoleTemplate:
    """Read the bundled role *name*; unknown names list the valid ones."""
    key = str(name or "").strip().lower()
    if key not in ROLE_NAMES:
        raise UnknownRoleError(f"Unknown role {name!r}. Valid roles: {', '.join(ROLE_NAMES)}")
    root = files("agentos.agents").joinpath("role_templates", key)
    meta = tomllib.loads(root.joinpath("role.toml").read_text(encoding="utf-8"))
    return RoleTemplate(
        name=key,
        title=str(meta.get("title") or key),
        emoji=str(meta.get("emoji") or ""),
        description=str(meta.get("description") or ""),
        files={
            filename: root.joinpath(filename).read_text(encoding="utf-8")
            for filename in ROLE_FILE_NAMES
        },
    )


def _write_new_file(path: Path, text: str) -> bool:
    """Create *path* with *text*; ``False`` when anything already sits there.

    ``O_EXCL`` refuses an existing file and a dangling symlink alike, and
    ``O_NOFOLLOW`` a symlink planted between the check and the open, so the
    write can only ever create a regular file at exactly *path*.
    """
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)  # Windows: no CRLF translation
    )
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        return False
    try:
        data = memoryview(text.encode("utf-8"))
        while data:
            data = data[os.write(fd, data) :]
    finally:
        os.close(fd)
    return True


def _read_regular_file(path: Path) -> str | None:
    """The text of the regular file at *path*; ``None`` when nothing is there.

    Refuses a symlink, a hard link and anything that is not a regular file:
    overwriting one of those could write outside the workspace.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _check_plain_file(path, info)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    return data.decode(bom_encoding(data[:BOM_PROBE_BYTES]), errors="replace")


def _check_plain_file(path: Path, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise UnsafeWorkspaceError(f"{path} is a symlink; not writing through it")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise UnsafeWorkspaceError(f"{path} is not a plain file; not overwriting it")


def read_seed_file(path: str | Path) -> str | None:
    """The text of a workspace seed file, ``None`` when absent; refuses links and non-files."""
    return _read_regular_file(Path(path))


def _replace_file(path: Path, text: str) -> None:
    """Overwrite the regular file at *path* in place, never following a symlink.

    The file is truncated only once it is known to be a plain file with one
    link: ``lstat`` first (Windows has no ``O_NOFOLLOW``), then ``fstat`` on
    the open descriptor, as :meth:`AgentRegistry.set_agent_file` does.
    """
    _check_plain_file(path, path.lstat())
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        _check_plain_file(path, os.fstat(fd))
        os.ftruncate(fd, 0)
        data = memoryview(text.encode("utf-8"))
        while data:
            data = data[os.write(fd, data) :]
    finally:
        os.close(fd)


def check_workspace(workspace: str | Path) -> Path:
    """The workspace path, refusing a symlinked leaf or an unfinished bootstrap."""
    target = Path(workspace).expanduser()
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(info.st_mode):
        raise UnsafeWorkspaceError(f"Workspace {target} is a symlink; refusing to write into it")
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafeWorkspaceError(f"Workspace {target} exists and is not a directory")
    # The workspace bootstrap that follows writes missing stock files by path,
    # which would follow a symlink planted at one of those names out of here.
    for name in (*CORE_BOOTSTRAP_TEMPLATE_FILENAMES, "memory", WORKSPACE_STATE_DIRNAME):
        if (target / name).is_symlink():
            raise UnsafeWorkspaceError(f"{target / name} is a symlink; not writing through it")
    if (target / ONE_SHOT_BOOTSTRAP_FILENAME).exists():
        raise UnsafeWorkspaceError(
            f"Workspace {target} has an unfinished {ONE_SHOT_BOOTSTRAP_FILENAME}; finish or "
            "remove it before applying a role"
        )
    return target


def _snapshot(workspace: Path) -> set[str]:
    """Relative names in the workspace root and the two directories bootstrap fills."""
    names: set[str] = set()
    for sub in ("", "memory", WORKSPACE_STATE_DIRNAME):
        directory = workspace / sub
        if directory.is_symlink() or not directory.is_dir():
            continue
        if sub:
            names.add(sub)
        with os.scandir(directory) as entries:
            names.update(f"{sub}/{entry.name}" if sub else entry.name for entry in entries)
    return names


def apply_role(
    workspace: str | Path, role: str | RoleTemplate, *, overwrite: bool = False
) -> RoleApplication:
    """Seed *role* into *workspace*; an existing file is kept unless *overwrite*.

    Role files are written first, so the stock templates the workspace
    bootstrap adds afterwards only fill in what the role does not carry.
    A workspace holding an unfinished ``BOOTSTRAP.md`` is refused. With
    *overwrite*, a file already there is replaced and its old text kept in
    :attr:`RoleApplication.replaced`, so :func:`rollback_role` can put it back.
    """
    template = load_role(role) if isinstance(role, str) else role
    target = check_workspace(workspace)
    created_root: Path | None = None
    if not target.exists():
        created_root = next(p for p in (target, *target.parents) if p.parent.exists())
    target.mkdir(parents=True, exist_ok=True)
    resolved = target.resolve()
    before = _snapshot(resolved)
    written: list[str] = []
    kept: list[str] = []
    replaced: dict[str, str] = {}
    try:
        for filename, text in template.files.items():
            if Path(filename).name != filename:
                raise UnsafeWorkspaceError(f"Role file {filename!r} escapes the workspace")
            path = resolved / filename
            if _write_new_file(path, text):
                written.append(filename)
                continue
            previous = _read_regular_file(path) if overwrite else None
            if previous is None:
                kept.append(filename)
                continue
            replaced[filename] = previous
            _replace_file(path, text)
            written.append(filename)
        ensure_agent_workspace(resolved, skip_bootstrap=True)
    except BaseException:
        _restore_replaced(resolved, replaced)
        _remove_created(resolved, _snapshot(resolved) - before, created_root)
        raise
    return RoleApplication(
        workspace=resolved,
        written=tuple(written),
        kept=tuple(kept),
        created=tuple(sorted(_snapshot(resolved) - before)),
        created_root=created_root.resolve() if created_root is not None else None,
        replaced=replaced,
    )


def _restore_replaced(workspace: Path, replaced: dict[str, str]) -> None:
    """Put back what :func:`apply_role` overwrote; one file failing does not stop the rest."""
    for filename, text in replaced.items():
        try:
            _replace_file(workspace / filename, text)
        except (OSError, UnsafeWorkspaceError):
            pass


def _remove_created(workspace: Path, created: set[str], created_root: Path | None) -> None:
    for rel in sorted(created, key=len, reverse=True):
        path = workspace / rel
        try:
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            else:
                path.unlink()
        except OSError:
            pass
    if created_root is not None:
        # Only directories this call created, innermost first, and only if empty.
        current = workspace
        while True:
            try:
                current.rmdir()
            except OSError:
                break
            if current == created_root.resolve() or current.parent == current:
                break
            current = current.parent


def rollback_role(application: RoleApplication) -> None:
    """Undo :func:`apply_role`: restore what it overwrote, remove what it created."""
    _restore_replaced(application.workspace, application.replaced)
    _remove_created(application.workspace, set(application.created), application.created_root)


def validate_team_id(agent_id: str) -> str:
    """A normalized agent id that is safe to use as a directory name."""
    raw = str(agent_id or "").strip()
    normalized = normalize_agent_id(raw)
    if normalized == "main" or raw.lower() != normalized or not _ID_PATTERN.match(normalized):
        raise ValueError(
            f"Invalid agent id {agent_id!r}: use lowercase letters, digits, '-' and '_' "
            "(and not 'main')"
        )
    if normalized.split(".")[0] in _RESERVED_NAMES:
        raise ValueError(f"Invalid agent id {agent_id!r}: {normalized!r} is a reserved device name")
    return normalized


def _prefix(prefix: str | None) -> str | None:
    if not prefix:
        return None
    if len(prefix.strip()) > MAX_PREFIX_CHARS:
        raise ValueError(f"Team prefix must be at most {MAX_PREFIX_CHARS} characters")
    return validate_team_id(prefix)


def _member_id(stem: str | None, key: str) -> str:
    """``<stem>-<key>`` (or *key*), a valid agent id no longer than the cap."""
    agent_id = f"{stem}-{key}" if stem else key.strip()
    if len(agent_id) > MAX_TEAM_AGENT_ID_CHARS:
        raise ValueError(
            f"Agent id {agent_id[:20]}... is {len(agent_id)} characters; a team member's id may "
            f"have at most {MAX_TEAM_AGENT_ID_CHARS}: use a shorter prefix or role id"
        )
    return validate_team_id(agent_id)


def team_ids(prefix: str | None = None, coordinator: str | None = None) -> dict[str, str]:
    """Role -> agent id for the team preset.

    Specialists are named after their role, with ``<prefix>-`` in front when a
    prefix is given; the coordinator likewise unless *coordinator* names it.
    """
    stem = _prefix(prefix)
    ids = {role: _member_id(stem, role) for role in ROLE_NAMES}
    if coordinator:
        ids[COORDINATOR_ROLE] = _member_id(None, coordinator)
    if len(set(ids.values())) != len(ids):
        raise ValueError(f"Team agent ids must be distinct, got: {', '.join(ids.values())}")
    return ids


def plan_team(
    ids: dict[str, str],
    *,
    workspace_root: str | Path | None = None,
    default_workspace: Callable[[str], Path] | None = None,
) -> list[TeamMember]:
    """Workspace per team member.

    Under *workspace_root* when one is given (``<root>/<id>``, checked to stay
    inside it); otherwise wherever *default_workspace* puts an agent of that
    id, which is where the agent would live had it been created on its own.
    """
    return _plan(ids, workspace_root=workspace_root, default_workspace=default_workspace)


def _plan(
    ids: dict[str, str],
    *,
    workspace_root: str | Path | None = None,
    default_workspace: Callable[[str], Path] | None = None,
    custom: dict[str, CustomRole] | None = None,
    lead: str | None = None,
) -> list[TeamMember]:
    if workspace_root is None and default_workspace is None:
        raise ValueError("a team needs a workspace root or a default workspace per agent")
    root = Path(workspace_root).expanduser() if workspace_root is not None else None
    root_resolved = root.resolve() if root is not None else None
    members: list[TeamMember] = []
    for role, agent_id in ids.items():
        if root is None or root_resolved is None:
            if default_workspace is None:  # unreachable: checked above
                raise ValueError("a team needs a default workspace per agent")
            workspace = Path(default_workspace(agent_id)).expanduser()
        else:
            workspace = root / agent_id
            try:
                workspace.resolve().relative_to(root_resolved)
            except ValueError as exc:
                raise UnsafeWorkspaceError(
                    f"Workspace for {agent_id!r} resolves outside {root}"
                ) from exc
        members.append(
            TeamMember(
                role=role,
                agent_id=agent_id,
                workspace=workspace,
                custom=(custom or {}).get(role),
                lead=role == lead,
            )
        )
    return members


def custom_team_ids(
    keys: list[str], prefix: str | None = None, coordinator: str | None = None
) -> dict[str, str]:
    """Role key -> agent id for a custom team, coordinator first.

    Each id is ``<prefix>-<key>`` (or the key alone). *coordinator* names one of
    the keys; without it the first role leads the team.
    """
    if not 2 <= len(keys) <= MAX_TEAM_ROLES:
        raise ValueError(f"a custom team needs 2 to {MAX_TEAM_ROLES} roles, got {len(keys)}")
    if len(set(keys)) != len(keys):
        raise ValueError(f"role ids must be distinct, got: {', '.join(keys)}")
    lead = coordinator or keys[0]
    if lead not in keys:
        raise ValueError(f"coordinator {coordinator!r} is not one of the roles: {', '.join(keys)}")
    stem = _prefix(prefix)
    order = [lead, *(key for key in keys if key != lead)]
    return {key: _member_id(stem, key) for key in order}


def plan_custom_team(
    roles: list[CustomRole],
    *,
    prefix: str | None = None,
    coordinator: str | None = None,
    workspace_root: str | Path | None = None,
    default_workspace: Callable[[str], Path] | None = None,
) -> list[TeamMember]:
    """The members of a custom team, coordinator first, each with its own workspace.

    The coordinator's ``AGENTS.md`` is checked as it will be written, with the
    team roster appended: it too stays within :data:`MAX_SEED_FILE_BYTES`.
    """
    keys = [role.key for role in roles]
    ids = custom_team_ids(keys, prefix, coordinator)
    members = _plan(
        ids,
        workspace_root=workspace_root,
        default_workspace=default_workspace,
        custom={role.key: role for role in roles},
        lead=next(iter(ids)),
    )
    lead = members[0]
    size = len(custom_role_template(lead, members).files["AGENTS.md"].encode("utf-8"))
    if size > MAX_SEED_FILE_BYTES:
        raise ValueError(
            f"{lead.agent_id}'s AGENTS.md would be {size} bytes with the team roster appended; "
            f"the limit is {MAX_SEED_FILE_BYTES} (8 KB): shorten its instructions or the "
            "roles' descriptions"
        )
    return members


def _one_line(text: str) -> str:
    return " ".join(text.split())


#: The combining keycap: ``1`` + VS16 + this is the emoji 1️⃣.
_KEYCAP = "\u20e3"
#: A keycap is only ever ``0``-``9``, ``#`` or ``*``, an optional VS16, then the keycap mark.
_KEYCAP_SEQUENCE = re.compile("[0-9#*]\ufe0f?\u20e3")
#: Tag characters only spell a subdivision flag: the black flag, tags, the cancel tag (🏴󠁧󠁢󠁳󠁣󠁴󠁿).
_FLAG_SEQUENCE = re.compile("\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f")
_TAGS = re.compile("[\U000e0020-\U000e007f]")
#: Emoji that Unicode files as punctuation (‼ ⁉ 〰 〽), not as symbols.
_EMOJI_PUNCTUATION = frozenset("\u203c\u2049\u3030\u303d")
_ZWJ = "\u200d"


def _emoji_part(char: str) -> bool:
    """A character that only shapes an emoji: a skin tone, VS16, a mark, the joiner."""
    return unicodedata.category(char) in ("Sk", "Mn", "Me") or char == _ZWJ


def is_emoji_avatar(avatar: str) -> bool:
    """Whether *avatar* is one short emoji (sequence) rather than a URL, a path or text.

    It starts with a pictograph (a symbol, or a keycap's base); the rest may
    only be what emoji sequences are built from. Letters, whitespace,
    controls, line separators and invisible format characters other than the
    zero-width joiner are refused; ASCII only as a keycap's base (``1️⃣``),
    the keycap mark only after one, and tag characters only inside a
    subdivision flag, so nothing invisible can be spelled with them.
    """
    if not 0 < len(avatar) <= 8 or _emoji_part(avatar[0]):
        return False
    rest, keycaps = _KEYCAP_SEQUENCE.subn("", avatar)
    rest = _FLAG_SEQUENCE.sub("\U0001f3f4", rest)
    if _TAGS.search(rest):
        return False
    pictograph = keycaps > 0
    for char in rest:
        if char.isascii() or char == _KEYCAP:
            return False
        if unicodedata.category(char) == "So" or char in _EMOJI_PUNCTUATION:
            pictograph = True
        elif not _emoji_part(char):
            return False
    return pictograph


def custom_role_template(member: TeamMember, members: list[TeamMember]) -> RoleTemplate:
    """The three seed files for a custom role, from what the role gives.

    The coordinator's ``AGENTS.md`` ends with the team it leads, so it knows
    whom to hand work to; that roster is written by AgentOS, not by the role.
    """
    role = member.custom
    if role is None:
        raise ValueError(f"{member.agent_id} is not a custom role")
    name = _one_line(role.name)
    description = _one_line(role.description or "")
    instructions = role.instructions or (
        f"# AGENTS.md — {name}\n\n"
        + (f"{description}\n\n" if description else "")
        + (
            "You lead this team and are the human's single point of contact. Split each request "
            "into bounded tasks, hand them to the best-suited teammate, check what comes back, "
            "and report one coherent result.\n"
            if member.is_coordinator
            else "You are a specialist on a team. Do the task you are given, return the result "
            "and the evidence for it, and say what is uncertain.\n"
        )
        + "\nGet explicit human approval before any external send, publication, purchase, "
        "deletion, or change to a production system.\n"
    )
    if member.is_coordinator:
        roster = [
            f"- {m.agent_id}: {_one_line(m.custom.name)}"
            + (f" — {_one_line(m.custom.description)}" if m.custom.description else "")
            for m in members
            if m is not member and m.custom is not None
        ]
        instructions = instructions.rstrip("\n") + "\n\n## Your team\n\n" + "\n".join(roster) + "\n"
    return RoleTemplate(
        name=role.key,
        title=name,
        emoji=role.avatar if role.avatar and is_emoji_avatar(role.avatar) else "",
        description=description,
        files=persona_files(
            name=name,
            persona=role.persona
            or f"# SOUL.md\n\nYou are {name}." + (f" {description}" if description else "") + "\n",
            instructions=instructions,
            avatar=role.avatar,
            theme=role.key,
        ),
    )


def identity_text(*, name: str | None, avatar: str | None, theme: str | None = None) -> str:
    """An ``IDENTITY.md`` with the given name, avatar (emoji, URL or path) and theme."""
    lines = ["# IDENTITY.md", ""]
    if name:
        lines.append(f"Name: {_one_line(name)}")
    if avatar:
        avatar = _one_line(avatar)
        lines.append(f"Emoji: {avatar}" if is_emoji_avatar(avatar) else f"Avatar: {avatar}")
    if theme:
        lines.append(f"Theme: {theme}")
    return "\n".join(lines) + "\n"


_IDENTITY_LABEL = re.compile(r"^\s*(?:[-*+]\s+)?[*_`]*([A-Za-z]+)[*_`]*\s*:")


def merge_identity(existing: str, *, name: str | None, avatar: str | None) -> str:
    """*existing* ``IDENTITY.md`` with only its name and/or avatar line replaced.

    Every other line (theme, creature, vibe, notes) stays as it was; an emoji
    replaces only the ``Emoji:`` line and an image only the ``Avatar:`` line,
    since an identity may have both. A field the file does not have yet is
    added at its end.
    """
    wanted: dict[str, str] = {}
    if name:
        wanted["name"] = f"Name: {_one_line(name)}"
    if avatar:
        avatar = _one_line(avatar)
        if is_emoji_avatar(avatar):
            wanted["emoji"] = f"Emoji: {avatar}"
        else:
            wanted["avatar"] = f"Avatar: {avatar}"
    given = set(wanted)
    lines: list[str] = []
    for line in existing.removeprefix("\ufeff").splitlines():
        match = _IDENTITY_LABEL.match(line)
        key = match.group(1).lower() if match else ""
        if key not in given:
            lines.append(line)
        elif key in wanted:
            lines.append(wanted.pop(key))
        # else: a second line for the same field would contradict the new one; drop it
    lines.extend(wanted.values())
    return "\n".join(lines) + "\n"


def persona_files(
    *,
    name: str | None = None,
    persona: str | None = None,
    instructions: str | None = None,
    avatar: str | None = None,
    theme: str | None = None,
) -> dict[str, str]:
    """Seed file name -> text for what is given: SOUL.md, AGENTS.md, IDENTITY.md."""
    files: dict[str, str] = {}
    if instructions is not None:
        files["AGENTS.md"] = instructions if instructions.endswith("\n") else instructions + "\n"
    if persona is not None:
        files["SOUL.md"] = persona if persona.endswith("\n") else persona + "\n"
    if name or avatar:
        files["IDENTITY.md"] = identity_text(name=name, avatar=avatar, theme=theme)
    return files


def member_template(member: TeamMember, members: list[TeamMember]) -> RoleTemplate:
    """What to seed into *member*'s workspace: its bundled role or its custom one."""
    if member.custom is not None:
        return custom_role_template(member, members)
    return load_role(member.role)


def child_run_slots(config: GatewayConfig) -> int:
    """The most child runs (subagents, ACP harness runs) the gateway runs at once.

    The nested pool (``task_runtime.max_nested_concurrency``, default
    ``max_concurrency``) plus the shared slots children may take (``max_concurrency``
    less ``subagent_reserved_slots``, which the runtime clamps to ``max_concurrency - 1``).
    """
    shared = config.task_runtime.max_concurrency
    nested = config.task_runtime.max_nested_concurrency or shared
    reserved = min(config.subagents.subagent_reserved_slots, shared - 1)
    return nested + shared - reserved


@dataclass(frozen=True)
class TeamParallelism:
    """How many specialists a new team's coordinator runs at once, and why."""

    specialists: int
    slots: int
    """:func:`child_run_slots` of the gateway the team is created on."""
    limit: int
    """``min(specialists, slots)``: what the coordinator can actually run at once."""
    setting: int | None
    """The coordinator's ``subagents.max_concurrent_children``; ``None`` when the lane
    an agent gets by default (``agents_defaults.subagents.max_concurrent_children``,
    else ``[subagents] max_concurrent_children``) already allows *limit*."""
    default_key: str = "subagents.max_concurrent_children"
    """Which of those two keys sets the default lane."""

    @property
    def throttled(self) -> bool:
        return self.limit < self.specialists

    def note(self, coordinator: str) -> str | None:
        """What the gateway cap costs this team, or ``None`` when it costs nothing."""
        if not self.throttled:
            return None
        return (
            f"{coordinator} runs {self.limit} of its {self.specialists} specialists at once: "
            f"the gateway runs at most {self.slots} subagent runs at a time "
            "(task_runtime.max_concurrency, task_runtime.max_nested_concurrency, "
            "subagents.subagent_reserved_slots)"
        )


def team_parallelism(specialists: int, config: GatewayConfig) -> TeamParallelism:
    """Let a coordinator run its *specialists* all at once, as far as the gateway allows.

    Never lowers what the per-parent lane an agent gets by default already
    allows (``agents_defaults.subagents.max_concurrent_children``, else
    ``[subagents] max_concurrent_children``, ``0`` = no limit), so an owner who
    raised it keeps their value.
    """
    slots = child_run_slots(config)
    limit = max(1, min(specialists, slots))
    defaults = config.agents_defaults.subagents
    if defaults is not None and defaults.max_concurrent_children is not None:
        default = defaults.max_concurrent_children
        default_key = "agents_defaults.subagents.max_concurrent_children"
    else:
        default = config.subagents.max_concurrent_children
        default_key = "subagents.max_concurrent_children"
    setting = None if default == 0 or default >= limit else limit
    return TeamParallelism(
        specialists=specialists,
        slots=slots,
        limit=limit,
        setting=setting,
        default_key=default_key,
    )


def team_entries(
    members: list[TeamMember], *, parallelism: TeamParallelism | None = None
) -> list[AgentEntryConfig]:
    """Config entries for *members*: the coordinator delegates, specialists do not.

    With *parallelism*, the coordinator's ``subagents.max_concurrent_children``
    is set to :attr:`TeamParallelism.setting`.
    """
    specialists = [m.agent_id for m in members if not m.is_coordinator]
    max_children = parallelism.setting if parallelism is not None else None
    entries: list[AgentEntryConfig] = []
    for member in members:
        is_coordinator = member.is_coordinator
        role = member.custom
        description: str | None
        if role is None:
            template = load_role(member.role)
            name, description = template.title, template.description
        else:
            name, description = _one_line(role.name), role.description
        entries.append(
            AgentEntryConfig(
                id=member.agent_id,
                name=name,
                description=description,
                model=role.model if role is not None else None,
                skills=list(role.skills) if role is not None and role.skills is not None else None,
                workspace=str(member.workspace),
                subagents=AgentSubagentDefaults(
                    allow_agents=list(specialists) if is_coordinator else [],
                    delegation_mode="prefer" if is_coordinator else None,
                    max_concurrent_children=max_children if is_coordinator else None,
                ),
                created_via="template",
                created_by=TEAM_PRESET,
            )
        )
    return entries
