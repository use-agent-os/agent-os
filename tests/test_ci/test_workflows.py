from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

WORKFLOW_DIR = Path(".github/workflows")
CLASSIFIER = Path(".github/scripts/classify-ci-changes.sh")
LISTER = ".github/scripts/list-ci-changed-files.sh"
TEST_PATH_RE = re.compile(r"tests/[A-Za-z0-9_./-]+\.py")


def _workflow(name: str) -> dict:
    path = WORKFLOW_DIR / name
    assert path.is_file(), f"missing workflow: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _trigger_keys(data: dict) -> set[str]:
    triggers = data.get("on", {})
    if triggers is None:
        return set()
    if isinstance(triggers, str):
        return {triggers}
    return set(triggers)


def _workflow_texts() -> list[str]:
    return [path.read_text(encoding="utf-8") for path in WORKFLOW_DIR.glob("*.yml")]


def _is_windows_wsl_bash(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    return normalized.endswith("/windows/system32/bash.exe")


def _bash_executable(
    *,
    os_name: str = os.name,
    path_lookup: Callable[[str], str | None] = shutil.which,
    exists: Callable[[Path], bool] = Path.is_file,
    program_files: str | None = None,
) -> str:
    found = path_lookup("bash")
    if os_name != "nt":
        return found or "bash"

    candidates: list[Path] = []
    if found and not _is_windows_wsl_bash(found):
        candidates.append(Path(found))

    git_root = Path(program_files or os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"
    candidates.extend(
        [
            git_root / "bin" / "bash.exe",
            git_root / "usr" / "bin" / "bash.exe",
        ]
    )

    for candidate in candidates:
        if exists(candidate):
            return str(candidate)

    raise AssertionError("Git Bash is required to run the CI change classifier on Windows")


def _classify_changed_files(
    tmp_path: Path,
    paths: list[str],
    *,
    line_ending: str = "\n",
) -> dict[str, str]:
    changed_file = tmp_path / "changed-files.txt"
    output_file = tmp_path / "github-output.txt"
    changed_file.write_text(
        line_ending.join(paths) + line_ending,
        encoding="utf-8",
        newline="",
    )

    env = os.environ.copy()
    env["GITHUB_OUTPUT"] = output_file.as_posix()
    subprocess.run(
        [_bash_executable(), CLASSIFIER.as_posix(), changed_file.as_posix()],
        check=True,
        env=env,
        text=True,
        capture_output=True,
    )

    outputs: dict[str, str] = {}
    for line in output_file.read_text(encoding="utf-8").splitlines():
        key, value = line.split("=", 1)
        outputs[key] = value
    return outputs


def test_default_ci_blocks_pull_requests_and_main_pushes() -> None:
    ci_path = WORKFLOW_DIR / "ci.yml"
    if not ci_path.exists():
        return

    data = _workflow("ci.yml")
    text = ci_path.read_text(encoding="utf-8")

    assert {"pull_request", "push", "schedule", "workflow_dispatch"} <= _trigger_keys(data)
    assert "branches: [main]" in text
    assert "PYTHONPATH: ${{ github.workspace }}" in text
    assert "Configure runtime directories" in text
    assert 'AGENTOS_STATE_DIR=%s/agentos-state\\n' in text
    assert 'AGENTOS_LOG_DIR=%s/agentos-logs\\n' in text
    assert "AGENTOS_TURN_CALL_LOG: \"0\"" in text
    assert "actionlint@v1.7.12" in text
    assert "Classify changed files" in text
    assert "Ubuntu quality gate" in text
    assert "Windows compatibility tests" in text
    assert "Release packaging contracts" in text
    assert "CI result" in text
    assert LISTER in text
    assert "runtime_changed" in text
    assert "test_changed" in text
    assert "ci_changed" in text
    assert "dependency_changed" in text
    assert "release_changed" in text
    assert "code_changed" not in text
    assert "workflow_changed" not in text


def test_ci_change_classifier_allows_root_and_docs_markdown_only(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        [
            "README.md",
            "CHANGELOG.md",
            "docs/features/skills.md",
            "AGENTS.md",
            "CLAUDE.md",
            "frontend/AGENTS.md",
            "desktop/AGENTS.md",
            "tests/AGENTS.md",
            ".github/pull_request_template.md",
        ],
    )

    assert outputs == {
        "docs_only": "true",
        "runtime_changed": "false",
        "test_changed": "false",
        "ci_changed": "false",
        "dependency_changed": "false",
        "release_changed": "false",
        "frontend_changed": "false",
        "desktop_changed": "false",
    }


def test_classifier_helper_prefers_git_bash_over_windows_wsl_bash(tmp_path: Path) -> None:
    git_bash = tmp_path / "Git" / "bin" / "bash.exe"

    result = _bash_executable(
        os_name="nt",
        path_lookup=lambda _name: r"C:\Windows\System32\bash.exe",
        exists=lambda path: path == git_bash,
        program_files=str(tmp_path),
    )

    assert result == str(git_bash)


def test_ci_change_classifier_accepts_crlf_changed_files(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        ["README.md", "docs/features/skills.md"],
        line_ending="\r\n",
    )

    assert outputs["docs_only"] == "true"
    assert outputs["runtime_changed"] == "false"


def test_contributor_guide_does_not_mask_code_changes(tmp_path: Path) -> None:
    outputs = _classify_changed_files(tmp_path, ["frontend/AGENTS.md", "frontend/src/lib/api.ts"])
    assert outputs["docs_only"] == "false"
    assert outputs["frontend_changed"] == "true"
    assert outputs["desktop_changed"] == "true"


def test_ci_change_classifier_treats_runtime_markdown_as_runtime(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        ["src/agentos/identity/templates/bootstrap/AGENTS.md"],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "true"
    assert outputs["test_changed"] == "false"
    assert outputs["ci_changed"] == "false"
    assert outputs["dependency_changed"] == "false"
    assert outputs["release_changed"] == "false"


def test_ci_change_classifier_tracks_test_changes_separately(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        ["tests/test_ci/test_workflows.py"],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "false"
    assert outputs["test_changed"] == "true"
    assert outputs["ci_changed"] == "false"
    assert outputs["dependency_changed"] == "false"
    assert outputs["release_changed"] == "false"


def test_ci_change_classifier_tracks_ci_dependency_and_release_changes(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        [".github/workflows/ci.yml", ".github/scripts/classify-ci-changes.sh", "uv.lock"],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "true"
    assert outputs["test_changed"] == "false"
    assert outputs["ci_changed"] == "true"
    assert outputs["dependency_changed"] == "true"
    assert outputs["release_changed"] == "true"


def test_ci_change_classifier_tracks_release_surface_changes(tmp_path: Path) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        [
            ".github/workflows/wheelhouse-release.yml",
            "scripts/build_wheelhouse_zip.py",
            "README.release.md",
            "RELEASES.md",
            "tests/test_scripts/test_build_wheelhouse_zip.py",
        ],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "true"
    assert outputs["test_changed"] == "true"
    assert outputs["ci_changed"] == "true"
    assert outputs["dependency_changed"] == "false"
    assert outputs["release_changed"] == "true"


def test_ci_change_classifier_treats_control_ui_as_runtime_and_release_surface(
    tmp_path: Path,
) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        [
            "frontend/src/App.tsx",
            "frontend/package-lock.json",
            "scripts/build_control_ui.py",
            "src/agentos/gateway/control_ui.py",
        ],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "true"
    assert outputs["test_changed"] == "false"
    assert outputs["ci_changed"] == "false"
    assert outputs["dependency_changed"] == "false"
    assert outputs["release_changed"] == "true"
    assert outputs["frontend_changed"] == "true"


def test_ci_change_classifier_skips_frontend_gate_for_python_only_changes(
    tmp_path: Path,
) -> None:
    """The frontend gate reads only frontend/; Python-side Control UI files,
    dependency pins and other workflows must not pay for it."""
    outputs = _classify_changed_files(
        tmp_path,
        [
            "src/agentos/gateway/control_ui.py",
            "scripts/build_control_ui.py",
            "pyproject.toml",
            "uv.lock",
            "tests/test_scripts/test_build_control_ui.py",
            ".github/workflows/docker-image.yml",
        ],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["frontend_changed"] == "false"


def test_ci_change_classifier_runs_frontend_gate_when_its_definition_changes(
    tmp_path: Path,
) -> None:
    for path in (".github/workflows/ci.yml", ".github/scripts/classify-ci-changes.sh"):
        outputs = _classify_changed_files(tmp_path, [path])
        assert outputs["ci_changed"] == "true", path
        assert outputs["frontend_changed"] == "true", path


def test_ci_change_classifier_runs_frontend_gate_for_run_all(tmp_path: Path) -> None:
    outputs = _classify_changed_files(tmp_path, [".ci/run-all"])

    assert outputs["frontend_changed"] == "true"


def test_ci_change_classifier_runs_frontend_gate_for_event_registry_inputs(
    tmp_path: Path,
) -> None:
    """event-registry.test.ts (frontend gate) scans desktop renderer rpc
    listeners against the gateway _events.json registry, so either side
    changing alone must run it."""
    for path in (
        "desktop/src/renderer/src/stores/pet.ts",
        "src/agentos/gateway/contract/schema/_events.json",
    ):
        outputs = _classify_changed_files(tmp_path, [path])
        assert outputs["frontend_changed"] == "true", path
        assert outputs["runtime_changed"] == "true", path


def test_ci_change_classifier_runs_frontend_gate_for_the_gateway_config(tmp_path: Path) -> None:
    """sign-terms.test.ts (frontend gate) compares the console's secret config
    keys with the ones in the gateway's config.py."""
    outputs = _classify_changed_files(tmp_path, ["src/agentos/gateway/config.py"])
    assert outputs["frontend_changed"] == "true"
    assert outputs["runtime_changed"] == "true"


def test_ci_change_classifier_runs_desktop_check_for_desktop_and_its_console_imports(
    tmp_path: Path,
) -> None:
    """The desktop check reads desktop/, the console source the renderer imports
    through `@/` (frontend/src) and the console's npm install."""
    for path in (
        "desktop/package.json",
        "desktop/src/renderer/src/main.tsx",
        "frontend/src/lib/ws-rpc.ts",
        "frontend/src/views/chat/logic.ts",
        "frontend/src/i18n/index.ts",
        "frontend/package-lock.json",
        ".github/workflows/ci.yml",
        ".github/scripts/classify-ci-changes.sh",
        ".ci/run-all",
    ):
        outputs = _classify_changed_files(tmp_path, [path])
        assert outputs["desktop_changed"] == "true", path
        assert outputs["docs_only"] == "false", path

    outputs = _classify_changed_files(tmp_path, ["desktop/README.md"])
    assert outputs["frontend_changed"] == "false"


def test_ci_change_classifier_skips_desktop_check_outside_its_closure(
    tmp_path: Path,
) -> None:
    """The console's web tree, Python and other workflows never reach desktop/."""
    outputs = _classify_changed_files(
        tmp_path,
        [
            "frontend/src/web/app/WebApp.tsx",
            "src/agentos/gateway/control_ui.py",
            "tests/test_ci/test_workflows.py",
            ".github/workflows/docker-image.yml",
            ".github/workflows/desktop-release.yml",
        ],
    )

    assert outputs["desktop_changed"] == "false"


def test_ci_change_classifier_tracks_control_ui_release_contract_files(
    tmp_path: Path,
) -> None:
    outputs = _classify_changed_files(
        tmp_path,
        [
            "Dockerfile",
            ".dockerignore",
            ".gitignore",
            "src/agentos/gateway/boot.py",
            "THIRD_PARTY_NOTICES.md",
            "tests/test_scripts/test_build_control_ui.py",
            "tests/test_frontend_third_party_notices.py",
        ],
    )

    assert outputs["docs_only"] == "false"
    assert outputs["runtime_changed"] == "true"
    assert outputs["test_changed"] == "true"
    assert outputs["ci_changed"] == "false"
    assert outputs["dependency_changed"] == "false"
    assert outputs["release_changed"] == "true"
    assert outputs["frontend_changed"] == "false"


def test_manual_workflows_reference_existing_test_files() -> None:
    for text in _workflow_texts():
        for raw_path in TEST_PATH_RE.findall(text):
            assert Path(raw_path).is_file(), f"workflow references missing test: {raw_path}"


def test_webui_browser_workflow_runs_for_relevant_prs_without_credentials() -> None:
    data = _workflow("webui-browser-smoke.yml")
    text = (WORKFLOW_DIR / "webui-browser-smoke.yml").read_text(encoding="utf-8")

    assert _trigger_keys(data) == {"pull_request", "push", "workflow_dispatch"}
    pull_request = data["on"]["pull_request"]
    assert "frontend/**" in pull_request["paths"]
    assert "scripts/build_control_ui.py" in pull_request["paths"]
    assert "src/agentos/gateway/control_ui.py" in pull_request["paths"]
    assert "tests/functional/test_webui_browser*.py" in pull_request["paths"]
    assert 'AGENTOS_WEBUI_BROWSER_E2E: "1"' in text
    assert 'AGENTOS_WEBUI_BROWSER_CHAT_E2E: "1"' in text
    assert "tests/functional/test_webui_browser_e2e.py" in text
    assert "tests/functional/test_webui_browser_chat_e2e.py" in text
    assert "npm --prefix frontend exec -- playwright install chromium" in text
    assert "OPENROUTER_API_KEY" not in text
    assert "secrets." not in text


def test_browser_smoke_uses_one_exact_lockfile_pinned_playwright_installation() -> None:
    manifest = json.loads(Path("frontend/package.json").read_text(encoding="utf-8"))
    lock = json.loads(Path("frontend/package-lock.json").read_text(encoding="utf-8"))
    version = manifest["devDependencies"]["playwright"]

    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert lock["packages"][""]["devDependencies"]["playwright"] == version
    assert lock["packages"]["node_modules/playwright"]["version"] == version

    for test_path in (
        Path("tests/functional/test_webui_browser_e2e.py"),
        Path("tests/functional/test_webui_browser_chat_e2e.py"),
    ):
        text = test_path.read_text(encoding="utf-8")
        assert 'FRONTEND_DIR / "node_modules"' in text
        assert '"install"' not in text


def test_frontend_source_gate_runs_in_its_own_node_only_job() -> None:
    """The frontend check reads only frontend/, so it needs npm, not Python or a build."""
    jobs = _workflow("ci.yml")["jobs"]
    frontend = jobs["frontend-check"]
    steps = _steps("ci.yml", "frontend-check")
    commands = [step.get("run") for step in steps]
    uses = [str(step.get("uses", "")) for step in steps]

    assert frontend["if"] == "needs.classify-changes.outputs.frontend_changed == 'true'"
    assert commands.count("npm --prefix frontend ci") == 1
    assert commands.count("npm --prefix frontend run check") == 1
    assert "python scripts/build_control_ui.py build" not in commands
    assert not any(u.startswith(("actions/setup-python", "astral-sh/setup-uv")) for u in uses)

    quality = [step.get("run") for step in _steps("ci.yml", "ubuntu-quality")]
    assert "npm --prefix frontend run check" not in quality
    assert quality.count("python scripts/build_control_ui.py build") == 1


def test_desktop_check_runs_on_linux_and_blocks_merge_when_it_fails() -> None:
    """The desktop check installs both npm trees (desktop/ needs --force and
    --ignore-scripts on Linux), runs `npm run check`, and the CI result gate
    fails on it for desktop changes only."""
    jobs = _workflow("ci.yml")["jobs"]
    desktop = jobs["desktop"]
    steps = _steps("ci.yml", "desktop")
    commands = [step.get("run") for step in steps]
    uses = [str(step.get("uses", "")) for step in steps]

    assert desktop["runs-on"] == "ubuntu-latest"
    assert desktop["timeout-minutes"] == 15
    assert desktop["needs"] == "classify-changes"
    assert desktop["if"] == "needs.classify-changes.outputs.desktop_changed == 'true'"
    assert commands.count("npm --prefix frontend ci") == 1
    assert commands.count("npm --prefix desktop ci --force --ignore-scripts") == 1
    assert commands.count("npm --prefix desktop run check") == 1
    assert not any(u.startswith(("actions/setup-python", "astral-sh/setup-uv")) for u in uses)

    # The production build + bundle check (scripts/check-bundle.mjs) runs
    # after both installs: the renderer build resolves the console's packages.
    assert commands.count("npm --prefix desktop run check:bundle") == 1
    assert commands.index("npm --prefix desktop run check:bundle") > commands.index(
        "npm --prefix frontend ci"
    )
    # In PR CI the size budget is fatal (no --budget=warn, unlike the release).
    scripts = json.loads(Path("desktop/package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts["check:bundle"] == "electron-vite build && node scripts/check-bundle.mjs"

    setup_node = next(step for step in steps if step.get("uses") == "actions/setup-node@v4")
    assert setup_node["with"]["node-version"] == "22"
    assert setup_node["with"]["cache"] == "npm"
    cache_paths = set(setup_node["with"]["cache-dependency-path"].split())
    assert cache_paths == {"desktop/package-lock.json", "frontend/package-lock.json"}

    assert "desktop" in jobs["ci-result"]["needs"]
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")
    assert '"${desktop_changed}" == "true" && "${desktop_result}" != "success"' in text


def test_desktop_vitest_fails_when_its_include_glob_matches_no_test() -> None:
    """The desktop job is a required check: with passWithNoTests, a broken
    `include` glob would let it pass having run zero tests."""
    config = Path("desktop/vitest.config.ts").read_text(encoding="utf-8")

    assert "include: ['src/**/*.test.{ts,tsx}']" in config
    assert not re.search(r"^\s*passWithNoTests\s*:", config, re.MULTILINE)


# The suite is split into timing-balanced shards; each matrix also has one
# runner for the serial `slow` tests.
TEST_SHARD_JOBS = {"ubuntu-tests": 3, "windows-compat": 4}


def test_ci_runs_slow_tests_serially_outside_xdist() -> None:
    """Latency benchmarks (``-m slow``) must not share CPUs with xdist workers.

    ``test_pilot_benchmark`` asserts a 50 ms warm p50; on a 4-vCPU runner with
    four busy workers it measured 111 ms and failed main after #3920.
    """
    for job in TEST_SHARD_JOBS:
        steps = _steps("ci.yml", job)
        commands = [str(step.get("run", "")) for step in steps]
        parallel = [c for c in commands if c.startswith("uv run pytest tests") and "-n auto" in c]
        serial = [c for c in commands if c.startswith("uv run pytest tests") and "-m slow" in c]

        assert len(parallel) == 1, job
        assert '-m "not slow"' in parallel[0], f"{job} must keep slow tests out of xdist"
        assert serial == ["uv run pytest tests -q -m slow"], f"{job} must run slow tests serially"

        by_run = {str(step.get("run", "")): step for step in steps}
        assert by_run[parallel[0]]["if"] == "matrix.shard != 'slow'", job
        assert by_run[serial[0]]["if"] == "matrix.shard == 'slow'", job


def test_ci_shards_cover_the_suite_and_prove_it() -> None:
    """Each test matrix lists shards 1..N once, and CI result checks the reports.

    A missing shard would silently drop part of the suite, so the gate does not
    trust the matrix alone: every shard uploads a report, and
    ``scripts/ci_test_timings.py check`` fails unless the reports partition
    the collected tests.
    """
    jobs = _workflow("ci.yml")["jobs"]
    for job, count in TEST_SHARD_JOBS.items():
        matrix = jobs[job]["strategy"]["matrix"]["shard"]
        assert matrix == [f"{i}/{count}" for i in range(1, count + 1)] + ["slow"], job
        assert jobs[job]["strategy"]["fail-fast"] is False, job

        steps = _steps("ci.yml", job)
        test = next(step for step in steps if step.get("name") == "Test")
        assert test["env"]["SHARD"] == "${{ matrix.shard }}", job
        assert '--shard="${SHARD}"' in test["run"], job
        assert '--shard-report="${RUNNER_TEMP}/shard-report.json"' in test["run"], job
        upload = next(step for step in steps if step.get("name") == "Upload shard report")
        assert upload["if"] == "matrix.shard != 'slow'", job
        assert upload["with"]["name"].startswith("shard-report-"), job
        assert upload["with"]["overwrite"] is True, f"{job}: a re-run must replace its report"

    result = jobs["ci-result"]
    assert result["name"] == "CI result"
    assert result["if"] == "always()"
    assert set(result["needs"]) == set(jobs) - {"ci-result"}, "CI result must need every job"

    gate = next(step for step in result["steps"] if step.get("name") == "Check required CI results")
    script = gate["run"]
    assert '"${docs_only}" != "true" && "${ubuntu_tests_result}" != "success"' in script
    assert '"${frontend_changed}" == "true" && "${frontend_result}" != "success"' in script
    assert '"${release_changed}" == "true" && "${release_result}" != "success"' in script
    assert "python3 scripts/ci_test_timings.py check" in script
    assert "--require Linux" in script and "--require Windows" in script


def test_ci_routes_expensive_jobs_by_event_and_change_class() -> None:
    """Runner minutes go where they buy signal.

    Windows tests run on pull requests and the daily main run, not on every
    merge. actionlint runs only when a workflow or CI script changed, and the
    gate accepts its skip otherwise. Scheduled and push runs on main must not
    share a concurrency group, or a merge would cancel the daily run.
    """
    data = _workflow("ci.yml")
    jobs = data["jobs"]
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")

    assert "github.event_name != 'push'" in jobs["windows-compat"]["if"]
    assert jobs["workflow-lint"]["if"] == "needs.classify-changes.outputs.ci_changed == 'true'"
    assert "github.event_name" in data["concurrency"]["group"]
    assert '"${ci_changed}" == "true" && "${workflow_lint_result}" != "success"' in text
    assert '"${EVENT_NAME}" != "push" && "${windows_result}" != "success"' in text
    assert not (WORKFLOW_DIR / "frontend.yml").exists(), (
        "frontend.yml duplicated ubuntu-quality's Control UI build and frontend check"
    )


def test_control_ui_is_built_before_runtime_and_release_validation() -> None:
    shared_build = "python scripts/build_control_ui.py build"
    workflows = {
        "ci.yml": 3,
        "pypi-publish.yml": 1,
        "wheelhouse-release.yml": 1,
        "webui-browser-smoke.yml": 1,
        "live-release-e2e.yml": 1,
    }

    for name, minimum_count in workflows.items():
        text = (WORKFLOW_DIR / name).read_text(encoding="utf-8")
        assert text.count(shared_build) >= minimum_count, (
            f"{name} must build and verify the generated Control UI"
        )
        assert 'node-version: "22"' in text, f"{name} must use the supported Node runtime"


def test_distribution_workflows_verify_control_ui_inside_built_archives() -> None:
    ci = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")
    pypi = (WORKFLOW_DIR / "pypi-publish.yml").read_text(encoding="utf-8")

    assert "verify-archive dist/*.whl" in ci
    assert "verify-archive dist/*.whl dist/*.tar.gz" in pypi


def test_llm_workflow_is_single_manual_smoke() -> None:
    data = _workflow("llm-e2e.yml")
    text = (WORKFLOW_DIR / "llm-e2e.yml").read_text(encoding="utf-8")

    assert _trigger_keys(data) == {"workflow_dispatch"}
    assert "OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}" in text
    assert "tests/functional/test_llm_smoke.py" in text
    assert "llm_costly" not in text
    assert "tests/functional/test_webui_llm_e2e.py" not in text


def test_live_release_e2e_workflow_is_manual_and_separates_private_inputs() -> None:
    data = _workflow("live-release-e2e.yml")
    text = (WORKFLOW_DIR / "live-release-e2e.yml").read_text(encoding="utf-8")

    assert _trigger_keys(data) == {"workflow_dispatch"}
    assert "tests/functional/test_gateway_llm_e2e.py" in text
    assert "tests/functional/test_live_channel_telegram_smoke.py" in text
    assert "tests/functional/test_webui_browser_chat_e2e.py" not in text
    assert "playwright install chromium" not in text
    assert "OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}" in text
    assert (
        "AGENTOS_LIVE_TELEGRAM_BOT_TOKEN: "
        "${{ secrets.AGENTOS_LIVE_TELEGRAM_BOT_TOKEN }}"
    ) in text
    assert (
        "AGENTOS_LIVE_TELEGRAM_CHAT_ID: "
        "${{ secrets.AGENTOS_LIVE_TELEGRAM_CHAT_ID }}"
    ) in text
    assert "tests/private" not in text


LFS_CACHE_JOBS = ("ubuntu-quality", "ubuntu-tests", "windows-compat", "release-packaging")


def _steps(workflow: str, job: str) -> list[dict]:
    steps = _workflow(workflow)["jobs"][job]["steps"]
    return [step for step in steps if isinstance(step, dict)]


def test_ci_restores_git_lfs_objects_from_cache_instead_of_refetching() -> None:
    """The jobs that need the ONNX weights must not re-download them.

    The bundle is ~45 MB (bge + MiniLM + pilot) and every CI run checked it
    out three times, which is what exhausted the account's Git LFS bandwidth.
    Each job now checks out WITHOUT LFS, restores ``.git/lfs/objects`` from
    the Actions cache (free, and not billed as LFS bandwidth), and only falls
    back to a network ``git lfs pull`` on a cache miss.
    """
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")

    for job in LFS_CACHE_JOBS:
        steps = _steps("ci.yml", job)
        names = [step.get("name") for step in steps]

        checkout = next(
            step for step in steps if str(step.get("uses", "")).startswith("actions/checkout")
        )
        assert checkout.get("with", {}).get("lfs") is not True, (
            f"{job} must not hydrate LFS at checkout; it restores the cache instead"
        )

        assert "Compute Git LFS cache key" in names, f"{job} must key the cache on the LFS oids"
        assert "Restore Git LFS objects cache" in names, f"{job} must restore the LFS cache"
        assert "Hydrate Git LFS objects" in names, f"{job} must materialize the weights"

        assert (
            names.index("Compute Git LFS cache key")
            < names.index("Restore Git LFS objects cache")
            < names.index("Hydrate Git LFS objects")
        ), f"{job} must compute the key, restore the cache, then hydrate, in that order"

        # Hydration has to happen before anything imports the models.
        assert names.index("Hydrate Git LFS objects") < names.index("Install dependencies"), (
            f"{job} must hydrate the weights before installing dependencies"
        )

    assert "actions/cache@v4" in text
    assert "path: .git/lfs/objects" in text
    # Cache hit must take the offline path; only a miss touches the network.
    assert "git lfs checkout" in text
    assert "git lfs pull" in text


def test_ci_lfs_hydration_is_verified_not_assumed() -> None:
    """A cache restore that silently yields pointer files would turn the real
    ONNX tests into confusing parse errors deep in the suite. Each job asserts
    the weights are hydrated right after the hydrate step instead."""
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")

    assert text.count("Verify Git LFS hydration") == len(LFS_CACHE_JOBS)
    assert "git-lfs.github.com/spec/v1" in text


def test_release_workflows_still_hydrate_lfs_at_checkout() -> None:
    """The CI cache is a bandwidth optimization for the test jobs only. The
    published-artifact workflows keep the direct ``lfs: true`` + ``git lfs
    pull`` path, because their hydration asserts are the last line of defense
    against shipping a 130-byte pointer inside a wheel."""
    for name in ("wheelhouse-release.yml", "pypi-publish.yml", "docker-image.yml"):
        text = (WORKFLOW_DIR / name).read_text(encoding="utf-8")
        assert "lfs: true" in text, f"{name} must hydrate LFS directly at checkout"


def test_default_ci_stays_offline_and_does_not_run_live_gates() -> None:
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")

    assert "OPENROUTER_API_KEY" not in text
    assert "AGENTOS_LIVE_TELEGRAM" not in text
    assert "AGENTOS_GATEWAY_LLM_E2E" not in text
    assert "AGENTOS_WEBUI_BROWSER_E2E" not in text
    assert "AGENTOS_WEBUI_BROWSER_CHAT_E2E" not in text
    assert "test_gateway_llm_e2e.py" not in text
    assert "test_live_channel_telegram_smoke.py" not in text


def test_live_release_e2e_fails_fast_when_required_provider_secret_is_missing() -> None:
    text = (WORKFLOW_DIR / "live-release-e2e.yml").read_text(encoding="utf-8")

    assert "Fail if OpenRouter secret is missing" in text
    assert 'if [ -z "$OPENROUTER_API_KEY" ]; then' in text
    assert "OPENROUTER_API_KEY GitHub secret is required" in text
    assert "Fail if Telegram secrets are missing when channel smoke is enabled" in text
    assert 'if [ -z "$AGENTOS_LIVE_TELEGRAM_BOT_TOKEN" ]' in text
    assert 'if [ -z "$AGENTOS_LIVE_TELEGRAM_CHAT_ID" ]' in text


def test_wheelhouse_release_publishes_only_recommended_router_profile() -> None:
    text = (WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8")

    assert "      profile:\n" not in text
    assert "RELEASE_PROFILE: recommended" in text
    assert "--profile \"${RELEASE_PROFILE}\"" in text
    assert "- core" not in text


def test_wheelhouse_release_hydrates_current_embedding_bundle() -> None:
    text = (WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8")

    assert 'git lfs pull --include="src/agentos/memory/models/**"' in text
    assert "memory/models/bge_onnx" in text
    assert 'root / "model.onnx"' in text
    assert 'root / "tokenizer.json"' in text
    assert 'root / "vocab.txt"' in text
    # The retired E3b router bundle must not linger in the verify list.
    assert "intent_head.joblib" not in text


def test_wheelhouse_release_dropped_v4_router_bundle() -> None:
    """The legacy v4_phase3 model bundle was removed from the tree to slim
    the wheel; the release must still hydrate the pilot bundle and must
    guard against the legacy bundle sneaking back into the wheel."""
    text = (WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8")

    assert 'git lfs pull --include="src/agentos/agentos_router/models/**"' in text
    assert 'bundle / "lgbm_main.bin"' not in text
    assert "legacy v4_phase3 bundle leaked back into the wheel" in text


def test_pypi_publish_dropped_v4_router_bundle() -> None:
    text = (WORKFLOW_DIR / "pypi-publish.yml").read_text(encoding="utf-8")

    assert 'git lfs pull --include="src/agentos/memory/models/**"' in text
    assert 'git lfs pull --include="src/agentos/agentos_router/models/**"' in text
    # The v4 hydration asserts are gone, replaced by the same anti-regression
    # guard the wheelhouse release carries.
    assert "lgbm_main.bin" not in text
    assert "legacy v4_phase3 bundle leaked back into the tree" in text


def test_wheelhouse_release_hydrates_pilot_minilm_export() -> None:
    """T1's MiniLM INT8 export ships in the wheel already; the hydration
    check must guard it exactly like bge_onnx so a non-hydrated LFS checkout
    can't silently ship a ~130-byte pointer file instead of the 23 MB ONNX."""
    text = (WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8")

    assert "memory/models/embeddings/all-MiniLM-L6-v2-int8" in text
    assert 'minilm / "model.onnx"' in text
    assert 'minilm / "tokenizer.json"' in text
    assert 'minilm / "vocab.txt"' in text


def test_pypi_publish_hydrates_pilot_minilm_export() -> None:
    text = (WORKFLOW_DIR / "pypi-publish.yml").read_text(encoding="utf-8")

    assert "memory/models/embeddings/all-MiniLM-L6-v2-int8" in text
    assert '"model.onnx"' in text
    assert '"tokenizer.json"' in text
    assert '"vocab.txt"' in text
    assert "(minilm / name).is_file()" in text


def test_wheelhouse_release_smoke_guards_pilot_bundle_in_wheel() -> None:
    """The versioned-wheel smoke step must assert the pilot_v1 bundle is
    packaged AND real (size floor), mirroring the v4 bundle wheel check."""
    text = (WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8")

    assert 'pilot = "agentos/agentos_router/models/pilot_v1/"' in text
    assert 'pilot + "model.onnx"' in text
    assert "unhydrated Git LFS pointer" in text


def test_release_hydration_checks_guard_pilot_v1_bundle() -> None:
    """The shipped Pilot production bundle (models/pilot_v1/) is the wheel's
    routing brain once pilot-v1 is the default strategy; a non-hydrated LFS
    checkout that shipped a pointer file instead of model.onnx would silently
    degrade every turn. Both release hydration checks must assert the bundle's
    files are present, exactly like the v4/MiniLM required-files entries. (The
    T7 deferral marker is gone now that the bundle exists.)"""
    for name in ("wheelhouse-release.yml", "pypi-publish.yml"):
        text = (WORKFLOW_DIR / name).read_text(encoding="utf-8")
        assert "NOTE(T7)" not in text
        assert "pilot_v1" in text
        assert "model.onnx" in text
        assert "manifest.json" in text


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        text=True,
        capture_output=True,
    )
    return result.stdout.strip()


def _repo_with_two_commits(tmp_path: Path) -> tuple[Path, str, str]:
    """Build a throwaway repo and return ``(path, base_sha, head_sha)``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.test")
    _git(repo, "config", "user.name", "CI Test")

    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "src").mkdir()
    (repo / "src" / "thing.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "src/thing.py")
    _git(repo, "commit", "-qm", "head")
    head_sha = _git(repo, "rev-parse", "HEAD")

    return repo, base_sha, head_sha


def _list_changed_files(
    repo: Path,
    tmp_path: Path,
    *,
    event_name: str,
    base_sha: str = "",
    head_sha: str = "",
) -> tuple[list[str], subprocess.CompletedProcess[str]]:
    changed_file = tmp_path / "changed-files.txt"
    lister = Path(LISTER).resolve()

    result = subprocess.run(
        [
            _bash_executable(),
            lister.as_posix(),
            event_name,
            base_sha,
            head_sha,
            changed_file.as_posix(),
        ],
        cwd=repo,
        check=False,
        text=True,
        capture_output=True,
    )
    if not changed_file.exists():
        return [], result
    listed = [line for line in changed_file.read_text(encoding="utf-8").splitlines() if line]
    return listed, result


def test_changed_file_lister_diffs_a_pull_request_range(tmp_path: Path) -> None:
    repo, base_sha, head_sha = _repo_with_two_commits(tmp_path)

    listed, result = _list_changed_files(
        repo,
        tmp_path,
        event_name="pull_request",
        base_sha=base_sha,
        head_sha=head_sha,
    )

    assert result.returncode == 0, result.stderr
    assert listed == ["src/thing.py"]


def test_changed_file_lister_runs_everything_for_a_push(tmp_path: Path) -> None:
    repo, _base_sha, _head_sha = _repo_with_two_commits(tmp_path)

    listed, result = _list_changed_files(repo, tmp_path, event_name="push")

    assert result.returncode == 0, result.stderr
    assert listed == [".ci/run-all"]


def test_changed_file_lister_runs_everything_when_the_head_sha_is_unreachable(
    tmp_path: Path,
) -> None:
    """A head sha that is not in the object DB must not hard-fail the pipeline.

    Reproduces CI run #830: a fork PR whose workflow was released only after the
    PR had been merged. ``refs/pull/<n>/merge`` was already gone, so
    ``actions/checkout`` silently fell back to ``origin/main`` and the head sha
    lived only in the contributor's fork. ``git diff`` then exited 128 with
    ``fatal: bad object`` and failed CI on a classification step.
    """
    repo, base_sha, _head_sha = _repo_with_two_commits(tmp_path)
    missing_sha = "da1445ade0d8d94a55002a298d5bcb2e78baaca3"

    listed, result = _list_changed_files(
        repo,
        tmp_path,
        event_name="pull_request",
        base_sha=base_sha,
        head_sha=missing_sha,
    )

    assert result.returncode == 0, result.stderr
    assert listed == [".ci/run-all"]


def test_changed_file_lister_runs_everything_when_the_base_sha_is_unreachable(
    tmp_path: Path,
) -> None:
    repo, _base_sha, head_sha = _repo_with_two_commits(tmp_path)
    missing_sha = "0000000000000000000000000000000000000001"

    listed, result = _list_changed_files(
        repo,
        tmp_path,
        event_name="pull_request",
        base_sha=missing_sha,
        head_sha=head_sha,
    )

    assert result.returncode == 0, result.stderr
    assert listed == [".ci/run-all"]


def test_changed_file_lister_runs_everything_when_a_pull_request_sha_is_blank(
    tmp_path: Path,
) -> None:
    repo, _base_sha, head_sha = _repo_with_two_commits(tmp_path)

    listed, result = _list_changed_files(
        repo,
        tmp_path,
        event_name="pull_request",
        base_sha="",
        head_sha=head_sha,
    )

    assert result.returncode == 0, result.stderr
    assert listed == [".ci/run-all"]


def test_ci_lists_changed_files_through_the_shared_script() -> None:
    """ci.yml must not inline an unguarded ``git diff`` of the PR range."""
    text = (WORKFLOW_DIR / "ci.yml").read_text(encoding="utf-8")

    assert LISTER in text
    assert "git diff --name-only" not in text


# A release both tag workflows upload to. The desktop job can finish first.
_MAC_ASSETS = [
    "AgentOS-2026.1001.0-arm64.dmg",
    "AgentOS-2026.1001.0-arm64.dmg.blockmap",
    "AgentOS-2026.1001.0-arm64-mac.zip",
    "AgentOS-2026.1001.0-arm64-mac.zip.blockmap",
    "AgentOS-2026.1001.0.dmg",
    "AgentOS-2026.1001.0.dmg.blockmap",
    "AgentOS-2026.1001.0-mac.zip",
    "AgentOS-2026.1001.0-mac.zip.blockmap",
    "latest-mac.yml",
]
_WINDOWS_ASSETS = [
    "AgentOS-2026.10.1-windows-x64-py312-recommended-portable.zip",
    "AgentOS-windows-x64-portable.zip",
    "SHA256SUMS",
    "use_agent_os-2026.10.1-py3-none-any.whl",
]


def _wheelhouse_step_python(step_name: str) -> str:
    workflow = yaml.safe_load((WORKFLOW_DIR / "wheelhouse-release.yml").read_text(encoding="utf-8"))
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name") == step_name:
                blocks = re.findall(r"python - <<'PY'\n(.*?)\n\s*PY\n", step["run"], re.S)
                return textwrap.dedent(blocks[-1])
    raise AssertionError(f"no step named {step_name!r}")


def _run_with_fake_gh(
    tmp_path: Path, script: str, assets: list[str]
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "gh-calls"
    fake = bin_dir / "gh"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:3] == ['release', 'view']:\n"
        f"    print(json.dumps({{'assets': [{{'name': n}} for n in {assets!r}]}}))\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "TAG": "v2026.10.1"}
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, check=False
    )
    result.stdout = calls.read_text(encoding="utf-8") if calls.exists() else ""
    return result


@pytest.mark.skipif(sys.platform == "win32", reason="fake gh is a shebang script")
def test_wheelhouse_upload_cleanup_keeps_the_desktop_jobs_assets(tmp_path: Path) -> None:
    script = _wheelhouse_step_python("Upload to GitHub Release")
    result = _run_with_fake_gh(tmp_path, script, _MAC_ASSETS + _WINDOWS_ASSETS)
    assert result.returncode == 0, result.stderr
    deleted = {
        line.split()[3]
        for line in result.stdout.splitlines()
        if line.startswith("release delete-asset")
    }
    assert deleted == set(_WINDOWS_ASSETS)


@pytest.mark.skipif(sys.platform == "win32", reason="fake gh is a shebang script")
def test_wheelhouse_asset_verify_accepts_the_desktop_jobs_assets(tmp_path: Path) -> None:
    script = _wheelhouse_step_python("Verify GitHub Release assets")
    (tmp_path / "ok").mkdir()
    ok = _run_with_fake_gh(tmp_path / "ok", script, _MAC_ASSETS + _WINDOWS_ASSETS)
    assert ok.returncode == 0, ok.stderr

    (tmp_path / "stray").mkdir()
    stray = _run_with_fake_gh(tmp_path / "stray", script, [*_WINDOWS_ASSETS, "notes.txt"])
    assert stray.returncode == 1
    assert "notes.txt" in stray.stderr


def test_desktop_release_hands_electron_builder_a_semver_package_version() -> None:
    # electron-builder validates package.json's own version before
    # extraMetadata applies, and a CalVer .postN with a one-digit day
    # (2026.10.1.post1) is not even loose semver. Every packaging run has to
    # swap the semver twin into the checkout first.
    workflow = yaml.safe_load((WORKFLOW_DIR / "desktop-release.yml").read_text(encoding="utf-8"))
    runs = [
        step["run"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "npx electron-builder" in step.get("run", "")
    ]
    assert len(runs) == 2
    for run in runs:
        save = run.index('cp package.json "${RUNNER_TEMP}/package.json.calver"')
        swap = run.index("npm pkg set version=")
        build = run.index("npx electron-builder")
        restore = run.index('cp "${RUNNER_TEMP}/package.json.calver" package.json')
        # Later steps (the signed-bundle check) read the CalVer back through
        # scripts/release-version.mjs, so the twin is only there for the build.
        assert save < swap < build < restore


def _live_lines(run: str) -> list[str]:
    """A step's shell lines, without blank lines and comments."""
    lines = (line.strip() for line in run.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def test_desktop_release_checks_the_bundle_it_ships() -> None:
    # The build that gets packaged goes through the same bundle check as PR
    # CI (desktop/scripts/check-bundle.mjs), before electron-builder runs.
    # Dependency and preload errors stop the release; the size budget only
    # warns there (PR CI keeps it fatal).
    workflow = yaml.safe_load((WORKFLOW_DIR / "desktop-release.yml").read_text(encoding="utf-8"))
    runs = [
        _live_lines(step["run"])
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "npx electron-builder" in step.get("run", "")
    ]
    assert len(runs) == 2
    for lines in runs:
        build = lines.index("npm run build")
        check = lines.index("node scripts/check-bundle.mjs --budget=warn")
        package = next(i for i, line in enumerate(lines) if line.startswith("npx electron-builder"))
        assert build < check < package


def test_live_lines_drop_a_commented_out_check() -> None:
    check = "node scripts/check-bundle.mjs --budget=warn"
    run = f"npm run build\n  # {check}\nnpx electron-builder --mac\n"
    assert _live_lines(run) == ["npm run build", "npx electron-builder --mac"]


def test_docker_image_workflow_builds_on_tags_and_dispatch() -> None:
    data = _workflow("docker-image.yml")
    assert _trigger_keys(data) == {"push", "workflow_dispatch"}
    assert data["on"]["push"]["tags"] == ["v*"]
    assert "tag" in data["on"]["workflow_dispatch"]["inputs"]
    assert data["permissions"] == {"contents": "read", "packages": "write"}


def test_docker_image_workflow_hydrates_lfs_and_guards_pilot_bundle() -> None:
    text = (WORKFLOW_DIR / "docker-image.yml").read_text(encoding="utf-8")
    assert "lfs: true" in text
    assert 'git lfs pull --include="src/agentos/memory/models/**"' in text
    assert 'git lfs pull --include="src/agentos/agentos_router/models/**"' in text
    assert "legacy v4_phase3 bundle leaked back into the tree" in text


def test_docker_image_workflow_builds_native_multiarch_manifest() -> None:
    """One native runner per platform, no QEMU emulation, and a manifest job
    that stitches the per-arch digests into the versioned and latest tags."""
    data = _workflow("docker-image.yml")
    text = (WORKFLOW_DIR / "docker-image.yml").read_text(encoding="utf-8")
    assert "ubuntu-24.04-arm" in text and "ubuntu-latest" in text
    assert "docker/setup-qemu-action" not in text
    assert "imagetools create" in text
    assert "ghcr.io/use-agent-os/agent-os" in text
    assert "manifest" in data["jobs"]
    assert data["jobs"]["manifest"]["needs"] == "build"
