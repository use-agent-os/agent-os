# CLI changes

Register each new root command in `ROOT_COMMANDS` in `cli/lazy_group.py`.
Avoid eager registration in `main.py`. Keep the summary identical to the
command help and run `uv run pytest tests/test_cli/test_cli_lazy_root.py -q`.

- **CLI changes update the self-operation skill.** Any change to the CLI surface
  or its contracts — commands/subcommands, flags, config keys or precedence,
  default port, state paths — must be checked against
  `src/agentos/skills/bundled/agentos/SKILL.md` (and `docs/cli.md`) and those
  docs updated in the same PR so the bundled operator guide never drifts from
  the real CLI.
