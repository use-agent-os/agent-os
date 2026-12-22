# Version bump

Versions are **CalVer, non-padded** (`2026.7.23`, not `2026.07.23`); same-day
re-cuts use a PEP 440 post segment (`2026.7.22.post1`). The tag is `v<version>`
and must match `pyproject.toml` exactly or the release smoke check fails.

Do the bump on a `chore/bump-<version>` branch, one commit
`chore(release): bump version to <version>`, PR to `main`.
Use `python scripts/pump_version.py <version> --notes "Release summary"`
from a clean working tree. Review the diff against the
[release SOP](../../RELEASES.md#release-sop), including the desktop version,
installer examples, pinned wheel URL and the reopened Unreleased section.
The script runs `uv lock`. Never edit the lock by hand.

Run `uv run pytest tests/test_release_consistency.py tests/test_install_scripts.py -q`
and the [full gate](quality-gates.md) including the wheel and desktop checks.

Tagging and publishing are a separate, human-gated step — do not tag or push a
tag unless asked. The full SOP (tag, `wheelhouse-release.yml`, draft GitHub
Release review, asset/URL checks) lives in **`RELEASES.md`**; PyPI publishing
waits on a protected-environment approval.
