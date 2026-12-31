#!/usr/bin/env bash
set -euo pipefail

changed_files="${1:?usage: classify-ci-changes.sh <changed-files-list>}"
output_file="${GITHUB_OUTPUT:?GITHUB_OUTPUT must be set}"

docs_only=true
runtime_changed=false
test_changed=false
ci_changed=false
dependency_changed=false
release_changed=false
frontend_changed=false
desktop_changed=false
seen_file=false

mark_runtime_changed() {
  docs_only=false
  runtime_changed=true
}

mark_test_changed() {
  docs_only=false
  test_changed=true
}

mark_ci_changed() {
  docs_only=false
  ci_changed=true
}

mark_dependency_changed() {
  mark_runtime_changed
  dependency_changed=true
  release_changed=true
}

mark_release_changed() {
  docs_only=false
  release_changed=true
}

# The frontend source gate (tsc, eslint, prettier, vitest) reads frontend/
# plus, via event-registry.test.ts, the desktop renderer's rpc listeners and
# the gateway event registry (_events.json), and, via sign-terms.test.ts, the
# secret keys in gateway/config.py; other Python-only changes skip it.
mark_frontend_changed() {
  docs_only=false
  frontend_changed=true
}

# The desktop check (tsc, eslint, prettier, vitest) reads desktop/ and the
# console source it imports through `@/` (frontend/src, not frontend/src/web:
# scripts/ui-closure.mjs finds the desktop reaching no file there), plus the
# console's npm install it installs from. desktop-release.yml is left out on
# purpose: the check runs none of its steps (they need a Mac), so a change to
# it is covered by actionlint and tests/test_ci instead.
mark_desktop_changed() {
  docs_only=false
  desktop_changed=true
}

while IFS= read -r path || [[ -n "${path}" ]]; do
  path="${path%$'\r'}"
  [[ -z "${path}" ]] && continue
  seen_file=true

  case "${path}" in
    .ci/run-all)
      docs_only=false
      runtime_changed=true
      test_changed=true
      ci_changed=true
      dependency_changed=true
      release_changed=true
      frontend_changed=true
      desktop_changed=true
      ;;
    pyproject.toml | uv.lock)
      mark_dependency_changed
      ;;
    .github/workflows/wheelhouse-release.yml | .github/workflows/pypi-publish.yml | .github/workflows/docker-image.yml)
      mark_ci_changed
      mark_release_changed
      ;;
    .github/workflows/ci.yml | .github/scripts/classify-ci-changes.sh)
      # The frontend and desktop gates are defined here, so a change to them
      # must exercise them.
      mark_ci_changed
      mark_frontend_changed
      mark_desktop_changed
      ;;
    .github/workflows/*)
      mark_ci_changed
      ;;
    .github/scripts/*)
      mark_ci_changed
      ;;
    tests/test_scripts/test_build_control_ui.py | tests/test_scripts/test_build_wheelhouse_zip.py | tests/test_frontend_third_party_notices.py | tests/test_install_scripts.py | tests/test_root_start_scripts.py | tests/test_release_consistency.py | tests/test_public_release_hygiene.py)
      mark_test_changed
      mark_release_changed
      ;;
    # Only contributor guides. Runtime AGENTS.md templates must still run tests.
    AGENTS.md | CLAUDE.md | frontend/AGENTS.md | desktop/AGENTS.md | tests/AGENTS.md)
      ;;
    tests/*)
      mark_test_changed
      ;;
    frontend/*)
      mark_runtime_changed
      mark_release_changed
      mark_frontend_changed
      # The desktop installs the console's dependencies and imports its
      # source; only the console's own web/ tree is out of its closure.
      case "${path}" in
        frontend/src/web/*) ;;
        *) mark_desktop_changed ;;
      esac
      ;;
    desktop/src/renderer/src/*)
      # event-registry.test.ts (frontend gate) scans the renderer's rpc
      # listeners, so a renderer-only change must run it too.
      mark_runtime_changed
      mark_desktop_changed
      mark_frontend_changed
      ;;
    desktop/*)
      mark_runtime_changed
      mark_desktop_changed
      ;;
    src/agentos/gateway/contract/schema/_events.json)
      # The registry event-registry.test.ts checks client listeners against:
      # renaming/registering an event must run the frontend gate, or the
      # failure only surfaces on main after the merge.
      mark_runtime_changed
      mark_frontend_changed
      ;;
    src/agentos/gateway/config.py)
      # sign-terms.test.ts holds the console's list of secret config keys to
      # the one here; same reason as above.
      mark_runtime_changed
      mark_frontend_changed
      ;;
    scripts/build_control_ui.py | src/agentos/gateway/control_ui.py | src/agentos/gateway/boot.py | Dockerfile | .dockerignore | .gitignore)
      mark_runtime_changed
      mark_release_changed
      ;;
    scripts/build_wheelhouse_zip.py | scripts/install_source.sh | scripts/install_source.ps1)
      mark_runtime_changed
      mark_release_changed
      ;;
    install.sh | install.ps1 | start.sh | start.ps1 | README.release.md | RELEASES.md)
      mark_release_changed
      ;;
    src/* | scripts/* | migrations/*)
      mark_runtime_changed
      ;;
    THIRD_PARTY_NOTICES.md)
      mark_release_changed
      ;;
    docs/* | README.md | README.*.md | CHANGELOG.md | CODE_OF_CONDUCT.md | CONTRIBUTING.md | MIGRATION.md | SECURITY.md | SUPPORT.md | .github/pull_request_template.md | .github/ISSUE_TEMPLATE/*)
      ;;
    *)
      mark_runtime_changed
      ;;
  esac
done < "${changed_files}"

if [[ "${seen_file}" == "false" ]]; then
  docs_only=false
  runtime_changed=true
  test_changed=true
  ci_changed=true
  dependency_changed=true
  release_changed=true
  frontend_changed=true
  desktop_changed=true
fi

{
  printf 'docs_only=%s\n' "${docs_only}"
  printf 'runtime_changed=%s\n' "${runtime_changed}"
  printf 'test_changed=%s\n' "${test_changed}"
  printf 'ci_changed=%s\n' "${ci_changed}"
  printf 'dependency_changed=%s\n' "${dependency_changed}"
  printf 'release_changed=%s\n' "${release_changed}"
  printf 'frontend_changed=%s\n' "${frontend_changed}"
  printf 'desktop_changed=%s\n' "${desktop_changed}"
} >> "${output_file}"
