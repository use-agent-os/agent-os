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
