"""``agentos skills learned`` and the skill-curator commands.

Both work on files (proposals under ``<state>/learning``, skills on disk, the
curated memory files), so they run with or without a gateway: the gateway's
loader and memory store notice a change on disk on their next read.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.table import Table

from agentos.cli.output import emit_error, print_json
from agentos.cli.ui import ACCENT, console

learned_app = typer.Typer(help="Changes the background learning review proposed.")


def _fail(message: str, json_output: bool) -> None:
    emit_error(message, json_output=json_output)
    raise typer.Exit(1)


def _applier(store: Any) -> Any:
    from agentos.agents.scope import resolve_agent_memory_source_dir
    from agentos.cli.skills_cmd import _offline_loader
    from agentos.learning.apply import ProposalApplier
    from agentos.memory.curated import CuratedMemoryStore

    loader, config = _offline_loader()

    def memory_store_for(agent_id: str) -> CuratedMemoryStore:
        return CuratedMemoryStore(
            memory_dir=resolve_agent_memory_source_dir(
                agent_id, config, source=config.memory.source
            ),
            memory_char_limit=config.memory.curated_memory_char_limit,
            user_char_limit=config.memory.curated_user_char_limit,
        )

    return ProposalApplier(store, memory_store_for=memory_store_for, loader=loader)


def _find(store: Any, proposal_id: str, json_output: bool) -> Any:
    proposal = store.resolve(proposal_id)
    if proposal is None:
        _fail(f"no single proposal matches {proposal_id!r}", json_output)
    return proposal


def _describe(proposal: Any) -> list[str]:
    p = proposal.payload
    if proposal.kind == "memory_add":
        return [f"add to {p['target']}: {p['content']}"]
    if proposal.kind == "memory_replace":
        return [f"in {p['target']}: replace '{p['old_text']}'", f"with: {p['content']}"]
    lines = [f"skill {p['name']}"]
    for key in ("description", "triggers", "content"):
        if p.get(key):
            lines.append(f"{key}: {p[key]}")
    return lines


@learned_app.callback(invoke_without_command=True)
def learned(
    ctx: typer.Context,
    status: str = typer.Option(
        "pending", "--status", help="pending, applied, rejected, undone, all"
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """List proposals (default: those awaiting a decision)."""
    if ctx.invoked_subcommand is not None:
        return
    from agentos.learning.store import STATUSES, LearningStore

    if status != "all" and status not in STATUSES:
        _fail(f"--status must be one of {', '.join((*STATUSES, 'all'))}", json_output)
    rows = LearningStore().list(None if status == "all" else status)
    if json_output:
        print_json([r.to_dict() for r in rows])
        return
    if not rows:
        console.print(f"No {'' if status == 'all' else status + ' '}learned changes.")
        return
    table = Table(title=f"Learned changes ({len(rows)})")
    for col in ("Id", "Kind", "Status", "Change", "Reason"):
        table.add_column(col, style=ACCENT if col == "Id" else None)
    for r in rows:
        table.add_row(r.id, r.kind, r.status, escape(r.title), escape(r.reason))
    console.print(table)
    if status == "pending":
        console.print("Apply with `agentos skills learned apply <id>`, discard with `reject`.")


@learned_app.command("show")
def learned_show(
    proposal_id: str = typer.Argument(..., help="Proposal id (a unique prefix is enough)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show one proposal in full."""
    from agentos.learning.store import LearningStore

    proposal = _find(LearningStore(), proposal_id, json_output)
    if json_output:
        print_json(proposal.to_dict())
        return
    console.print(f"[bold]{proposal.id}[/] {proposal.kind} ({proposal.status})")
    console.print(f"reason: {escape(proposal.reason)}")
    for line in _describe(proposal):
        console.print(escape(line), highlight=False)
    if proposal.note:
        console.print(f"[yellow]note: {escape(proposal.note)}[/]")


def _decide(proposal_id: str, action: str, json_output: bool, **kwargs: Any) -> None:
    from agentos.learning.apply import ProposalError
    from agentos.learning.store import LearningStore

    store = LearningStore()
    proposal = _find(store, proposal_id, json_output)
    try:
        result = getattr(_applier(store), action)(proposal, **kwargs)
    except ProposalError as exc:
        _fail(str(exc), json_output)
    if json_output:
        print_json(result.to_dict())
        return
    console.print(f"[green]{result.status}:[/] {result.id} {escape(result.title)}")


@learned_app.command("apply")
def learned_apply(
    proposal_id: str = typer.Argument(..., help="Proposal id"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Apply a pending proposal (the previous version is kept for `undo`)."""
    _decide(proposal_id, "apply", json_output)


@learned_app.command("reject")
def learned_reject(
    proposal_id: str = typer.Argument(..., help="Proposal id"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Discard a pending proposal."""
    _decide(proposal_id, "reject", json_output)


@learned_app.command("undo")
def learned_undo(
    proposal_id: str = typer.Argument(..., help="Proposal id"),
    force: bool = typer.Option(False, "--force", help="Revert even if edited since"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Revert an applied proposal."""
    _decide(proposal_id, "undo", json_output, force=force)


# -- recurring owner preferences --------------------------------------------

preferences_app = typer.Typer(
    help="Opt-in learning of preferences you repeat across conversations (off by default)."
)
learned_app.add_typer(preferences_app, name="preferences")


def _learner() -> Any:
    from agentos.learning.preferences import PreferenceLearner

    return PreferenceLearner()


def _owner_at_terminal() -> str | None:
    """Why this process cannot stand for the owner's consent, or ``None``.

    The agent's shell tool runs commands with ``AGENTOS_SESSION_KEY`` set and
    no terminal; consent must come from the owner typing at one.
    """
    import sys

    if os.environ.get("AGENTOS_SESSION_KEY"):
        return "this command cannot run from inside an agent turn"
    if sys.stdin is None or not sys.stdin.isatty():
        return "run this from an interactive terminal; it records your consent"
    return None


def _require_owner(action: str, yes: bool, json_output: bool) -> None:
    reason = _owner_at_terminal()
    if reason is not None:
        _fail(f"{action}: {reason}", json_output)
    if not yes and not typer.confirm(f"{action}?", default=False):
        _fail(f"{action}: cancelled", json_output)


def _find_preference(learner: Any, item_id: str, json_output: bool) -> Any:
    item = learner.resolve(item_id)
    if item is None:
        _fail(f"no single preference matches {item_id!r}", json_output)
    return item


_CHANGED = "preferences changed since they were shown; nothing was changed, run it again"


def _preference_action(item_id: str, action: str, json_output: bool, **kwargs: Any) -> None:
    from agentos.learning.preferences import PreferenceConflictError, PreferenceError

    learner = _learner()
    item = _find_preference(learner, item_id, json_output)
    try:
        result = getattr(learner, action)(item.id, **kwargs)
    except PreferenceConflictError:
        _fail(_CHANGED, json_output)
    except PreferenceError as exc:
        _fail(str(exc), json_output)
    if json_output:
        print_json(result.to_dict())
        return
    console.print(
        f"[green]{result.status}:[/] {result.id} {result.pref_id}={result.variant}",
        highlight=False,
    )


@preferences_app.callback(invoke_without_command=True)
def preferences(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show whether preference learning is on, and its suggestions."""
    if ctx.invoked_subcommand is not None:
        return
    learner = _learner()
    if json_output:
        print_json(learner.view())
        return
    state = learner.load()
    items = learner.items()
    suppressed = learner.suppressed()
    enabled = state.get("enabled") is True
    console.print(
        f"Preference learning: {'[green]on[/]' if enabled else 'off'}"
        + (f" (since {state.get('activated_at')})" if enabled else "")
    )
    if not items:
        console.print("No suggested or accepted preferences.")
    else:
        table = Table(title=f"Preferences ({len(items)})")
        cols = ("Id", "Agent", "Kind", "Preference", "Variant", "Status", "Sessions", "Reason")
        # Short columns never wrap; the long ones (preference, reason) do.
        for col in cols:
            table.add_column(
                col,
                style=ACCENT if col == "Id" else None,
                no_wrap=col in ("Id", "Kind", "Status", "Sessions"),
            )
        for i in items:
            table.add_row(
                i.id,
                escape(i.agent_id),
                i.kind,
                escape(i.pref_id),
                i.variant,
                i.status,
                str(i.count),
                escape(i.reason),
            )
        console.print(table)
    for agent_id, prefs in suppressed.items():
        console.print(f"Not suggested again for {escape(agent_id)}: {', '.join(prefs)}")
    if not enabled:
        console.print("Turn on with `agentos skills learned preferences enable`.")
    elif any(i.status == "pending" for i in items):
        console.print(
            "Accept with `agentos skills learned preferences accept <id>`, "
            "decline with `dismiss`."
        )


@preferences_app.command("enable")
def preferences_enable(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Start counting preferences you repeat (needs an interactive terminal)."""
    from agentos.learning.preferences import MIN_SESSIONS, PreferenceConflictError

    learner = _learner()
    # Taken before the list below: enabling applies exactly what was listed.
    revision = learner.revision()
    if not json_output:
        console.print(
            "AgentOS will count, per agent, catalog preferences you type in your own "
            "conversations (review before merge, report style, reply language) and the "
            "actions you ask for, in order (e.g. delegate the coding, then review, then "
            f"give feedback). After {MIN_SESSIONS} separate conversations it suggests one; "
            "nothing applies until you accept it. Only salted session hashes and action "
            "names from a fixed list are stored, never messages."
        )
        # Accepted preferences survive `disable`; say so before they apply again.
        kept = [] if learner.is_enabled() else learner.items(status="accepted")
        if kept:
            console.print(
                "These preferences you accepted earlier apply again once it is on "
                "(`revoke` stops one):"
            )
            for i in kept:
                console.print(
                    f"  {i.id} agent {escape(i.agent_id)}: {escape(i.instruction)}",
                    highlight=False,
                )
    _require_owner("Turn on preference learning", yes, json_output)
    try:
        state = learner.enable(expected_revision=revision)
    except PreferenceConflictError:
        _fail(_CHANGED, json_output)
    if json_output:
        print_json({"enabled": True, "activatedAt": state.get("activated_at", "")})
        return
    console.print("[green]Preference learning is on.[/]")


@preferences_app.command("disable")
def preferences_disable(
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Stop counting and stop applying accepted preferences."""
    _learner().disable()
    if json_output:
        print_json({"enabled": False})
        return
    console.print(
        "Preference learning is off. Counts and open suggestions were dropped; "
        "accepted preferences are kept but not applied."
    )


@preferences_app.command("clear")
def preferences_clear(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Delete all preference state: counts, suggestions, decisions and consent."""
    if os.environ.get("AGENTOS_SESSION_KEY"):
        _fail("clear: this command cannot run from inside an agent turn", json_output)
    if not yes and not typer.confirm("Delete all preference learning state?", default=False):
        _fail("clear: cancelled", json_output)
    _learner().clear()
    if json_output:
        print_json({"cleared": True, "enabled": False})
        return
    console.print("Preference learning state deleted; learning is off.")


@preferences_app.command("show")
def preferences_show(
    item_id: str = typer.Argument(..., help="Preference id (a unique prefix is enough)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Show one suggestion, its variants and the exact text it would add."""
    item = _find_preference(_learner(), item_id, json_output)
    if json_output:
        print_json(item.to_dict())
        return
    console.print(
        f"[bold]{item.id}[/] {item.pref_id} ({item.status}, agent {escape(item.agent_id)})"
    )
    console.print(f"kind: {item.kind}")
    if item.supersedes:
        console.print(f"replaces: {item.supersedes} (only once you accept this)")
    if item.steps:
        console.print(f"steps: {' > '.join(item.steps)}", highlight=False)
    console.print(f"reason: {escape(item.reason)}")
    console.print(f"variant: {item.variant} (choices: {', '.join(item.variants)})")
    console.print(f"adds to the agent's context: {escape(item.instruction)}", highlight=False)
    if item.draft:
        console.print(
            "skill draft: `agentos skills learned preferences export "
            f"{item.id}` (export only, never installed)"
        )


_PORTABLE_WARNING = (
    "Warning: this portable skill has no guard against automatic invocation. "
    "Installing it by hand may let an agent invoke it automatically; review it first."
)


@preferences_app.command("export")
def preferences_export(
    item_id: str = typer.Argument(..., help="Workflow preference id"),
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Write the draft to this new file (default: stdout)"
    ),
    portable: bool = typer.Option(
        False,
        "--portable",
        help="Accepted workflows only: a skill with just name and description in its "
        "frontmatter, without the guard against automatic invocation",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Export a workflow's inert skill draft as markdown; installs nothing."""
    item = _find_preference(_learner(), item_id, json_output)
    if not item.draft:
        _fail(f"preference {item.id} has no skill draft (only workflows do)", json_output)
    draft = item.draft
    if portable:
        if item.status != "accepted":
            _fail(
                f"--portable exports only an accepted workflow; {item.id} is {item.status} "
                "(review it and accept it first, or export the draft without --portable)",
                json_output,
            )
        draft = item.portable
        if not draft:
            _fail(f"preference {item.id} has no portable skill", json_output)
    if output is None:
        if json_output:
            if portable:
                print_json(
                    {"id": item.id, "portable": True, "skill": draft, "warning": _PORTABLE_WARNING}
                )
            else:
                print_json({"id": item.id, "draft": draft})
        else:
            if portable:
                typer.echo(_PORTABLE_WARNING, err=True)
            typer.echo(draft, nl=False)
        return
    if output.name.lower() == "skill.md":
        _fail(
            "export writes a draft, not an installed skill: choose a file name other "
            "than SKILL.md",
            json_output,
        )
    try:
        with output.open("x", encoding="utf-8") as fh:
            fh.write(draft)
    except FileExistsError:
        _fail(f"{output} exists; export never overwrites a file", json_output)
    except OSError as exc:
        _fail(f"cannot write {output}: {exc}", json_output)
    if portable:
        if json_output:
            print_json(
                {"id": item.id, "path": str(output), "portable": True, "warning": _PORTABLE_WARNING}
            )
            return
        console.print(
            f"Portable skill written to {escape(str(output))}; nothing was installed.",
            highlight=False,
        )
        console.print(f"[yellow]{escape(_PORTABLE_WARNING)}[/]", highlight=False)
        return
    if json_output:
        print_json({"id": item.id, "path": str(output)})
        return
    console.print(f"Draft written to {escape(str(output))}; nothing was installed.")


@preferences_app.command("edit")
def preferences_edit(
    item_id: str = typer.Argument(..., help="Pending preference id"),
    variant: str = typer.Option(..., "--variant", help="Another variant from `show`"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Choose another catalog variant for a pending suggestion."""
    if os.environ.get("AGENTOS_SESSION_KEY"):
        _fail("edit: this command cannot run from inside an agent turn", json_output)
    _preference_action(item_id, "edit", json_output, variant=variant)


@preferences_app.command("accept")
def preferences_accept(
    item_id: str = typer.Argument(..., help="Pending preference id"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Accept a suggestion (needs an interactive terminal; applies while learning is on)."""
    learner = _learner()
    # Taken before anything is shown: what the owner confirms is what is accepted.
    revision = learner.revision()
    item = _find_preference(learner, item_id, json_output)
    if not learner.is_enabled():
        _fail("preference learning is off; enable it first", json_output)
    if not json_output:
        console.print(f"Adds to the agent's context: {escape(item.instruction)}", highlight=False)
    _require_owner(f"Accept {item.pref_id}={item.variant}", yes, json_output)
    _preference_action(item.id, "accept", json_output, expected_revision=revision)


@preferences_app.command("dismiss")
def preferences_dismiss(
    item_id: str = typer.Argument(..., help="Pending preference id"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Decline a suggestion; it is not suggested again until `clear`."""
    _preference_action(item_id, "dismiss", json_output)


@preferences_app.command("revoke")
def preferences_revoke(
    item_id: str = typer.Argument(..., help="Accepted preference id"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    """Stop applying an accepted preference; it is not suggested again until `clear`.

    A correction still waiting to replace it is removed with it.
    """
    _preference_action(item_id, "revoke", json_output)


# -- skill curator ----------------------------------------------------------


def _curator() -> Any:
    from agentos.cli.skills_cmd import _offline_loader
    from agentos.learning.curator import SkillCurator, cron_referenced_text
    from agentos.paths import default_agentos_home

    loader, config = _offline_loader()
    state_root = Path(config.state_dir) if config.state_dir else default_agentos_home() / "state"
    db = Path(os.environ.get("AGENTOS_SCHEDULER_DB", str(state_root / "scheduler.db")))
    return SkillCurator(
        loader,
        stale_days=config.learning.curator.stale_days,
        cron_text_fn=lambda: cron_referenced_text(db),
    )


def register(skills_app: typer.Typer) -> None:
    """Attach ``learned`` and the curator commands to ``agentos skills``."""
    skills_app.add_typer(learned_app, name="learned")

    @skills_app.command("stale")
    def skills_stale(
        json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    ) -> None:
        """List local skills unused past `learning.curator.stale_days`."""
        rows = _curator().stale()
        if json_output:
            print_json(
                [
                    {"name": r.name, "daysUnused": round(r.days_unused, 1), "uses": r.uses}
                    for r in rows
                ]
            )
            return
        if not rows:
            console.print("No stale skills.")
            return
        table = Table(title=f"Stale skills ({len(rows)})")
        for col in ("Name", "Days unused", "Uses"):
            table.add_column(col)
        for r in rows:
            table.add_row(escape(r.name), f"{r.days_unused:.0f}", str(r.uses))
        console.print(table)

    @skills_app.command("archive")
    def skills_archive(
        name: str = typer.Argument(..., help="Local skill to archive"),
        force: bool = typer.Option(False, "--force", help="Archive even if not stale"),
        json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    ) -> None:
        """Move a local skill into the archive (reversible with `restore`)."""
        try:
            item = _curator().archive(name, force=force)
        except (ValueError, OSError) as exc:
            _fail(str(exc), json_output)
        if json_output:
            print_json({"name": item.name, "archivedAt": item.archived_at, "path": item.path})
            return
        console.print(f"[green]archived:[/] {name} -> {item.path}")

    @skills_app.command("restore")
    def skills_restore(
        name: str = typer.Argument(..., help="Archived skill to bring back"),
        json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
    ) -> None:
        """Restore the newest archive of a skill."""
        try:
            path = _curator().restore(name)
        except (ValueError, OSError) as exc:
            _fail(str(exc), json_output)
        if json_output:
            print_json({"name": name, "path": str(path)})
            return
        console.print(f"[green]restored:[/] {name} -> {path}")

    @skills_app.command("pin")
    def skills_pin(
        name: str = typer.Argument(..., help="Skill the curator must never archive"),
        unpin: bool = typer.Option(False, "--unpin", help="Remove the pin instead"),
    ) -> None:
        """Exempt a skill from archiving (or lift the exemption)."""
        try:
            _curator().pin(name, not unpin)
        except ValueError as exc:
            _fail(str(exc), False)
        console.print(f"{'unpinned' if unpin else 'pinned'}: {name}")
