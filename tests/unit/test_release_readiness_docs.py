"""Release-readiness documentation consistency checks."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[2]

VERIFIED_ACTION_PINS = {
    "actions/checkout": ("9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0", "v7.0.0"),
    "actions/setup-python": ("ece7cb06caefa5fff74198d8649806c4678c61a1", "v6.3.0"),
    "astral-sh/setup-uv": ("37802adc94f370d6bfd71619e3f0bf239e1f3b78", "v7.6.0"),
    "pnpm/action-setup": ("b906affcce14559ad1aafd4ab0e942779e9f58b1", "v4.3.0"),
    "actions/setup-node": ("48b55a011bda9f5d6aeb4c2d9c7362e8dae4041e", "v6.4.0"),
    "actions/upload-artifact": ("ea165f8d65b6e75b540449e92b4886f43607fa02", "v4.6.2"),
    "actions/download-artifact": ("d3f86a106a0bac45b974a628896c90dbdf5c8093", "v4.3.0"),
    "pypa/gh-action-pypi-publish": ("cef221092ed1bacb1cc03d23a2d87d1d172e277b", "v1.14.0"),
}
_EXTERNAL_ACTION_USE = re.compile(
    r"^(?P<action_id>[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+"
    r"(?:/[A-Za-z0-9_.-]+)*)@(?P<ref>[^@\s]+)$"
)
_EXTERNAL_ACTION_SOURCE_LINE = re.compile(
    r"^\s*-?\s*uses:\s*"
    r"(?P<action_id>[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+"
    r"(?:/[A-Za-z0-9_.-]+)*)@(?P<ref>[^@\s]+)"
    r"\s+#\s+(?P<version>v\d+\.\d+\.\d+)\s*$"
)


def _parse_external_action_use(uses: str) -> tuple[str, str] | None:
    match = _EXTERNAL_ACTION_USE.fullmatch(uses)
    if match is None:
        return None
    return match["action_id"], match["ref"]


def _assert_verified_action_pin(uses: str, source_line: str) -> None:
    parsed_use = _parse_external_action_use(uses)
    source_match = _EXTERNAL_ACTION_SOURCE_LINE.fullmatch(source_line)

    assert parsed_use is not None
    assert source_match is not None
    action_id, ref = parsed_use
    assert (source_match["action_id"], source_match["ref"]) == parsed_use
    assert action_id in VERIFIED_ACTION_PINS
    assert (ref, source_match["version"]) == VERIFIED_ACTION_PINS[action_id]


def _collect_pytest_count(args: list[str]) -> int:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *args, "--collect-only", "-q"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(
            "pytest collection failed while counting tests:\n"
            f"STDOUT:\n{result.stdout}\n\nSTDERR:\n{result.stderr}"
        )
    match = re.search(r"(\d+) tests? collected", result.stdout)
    if match is None:
        raise AssertionError(f"could not parse pytest collection count:\n{result.stdout}")
    return int(match.group(1))


def _count_default_tests() -> int:
    return _collect_pytest_count([])


def _count_e2e_tests() -> int:
    return _collect_pytest_count(["tests/e2e", "-p", "playwright", "-o", "addopts=-ra"])


def _project_version() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    assert isinstance(version, str)
    return version


def _release_tagging_shell() -> str:
    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    match = re.search(r"## Tagging.*?```bash\n(?P<shell>.*?)\n```", guide, re.DOTALL)
    assert match is not None
    return match["shell"]


def test_release_gate_counts_default_tests_with_pytest_collection(monkeypatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="1 test collected in 0.01s", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert _count_default_tests() == 1
    command, kwargs = calls[0]
    assert command == [sys.executable, "-m", "pytest", "--collect-only", "-q"]
    assert kwargs["cwd"] == ROOT
    assert kwargs["timeout"] == 30


def test_release_gate_counts_e2e_tests_with_pytest_collection(monkeypatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="52 tests collected in 0.03s", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert _count_e2e_tests() == 52
    command, kwargs = calls[0]
    assert command == [
        sys.executable,
        "-m",
        "pytest",
        "tests/e2e",
        "-p",
        "playwright",
        "-o",
        "addopts=-ra",
        "--collect-only",
        "-q",
    ]
    assert kwargs["cwd"] == ROOT
    assert kwargs["timeout"] == 30


def test_release_gate_docs_name_wheel_and_sdist_install_smokes() -> None:
    expected = "wheel and sdist install smoke gates"
    for doc in ("README.md", "CLAUDE.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert expected in text, f"{doc} should describe both package install smokes"


def test_release_gate_docs_use_current_test_counts() -> None:
    default_count = _count_default_tests()
    e2e_count = _count_e2e_tests()
    total_count = default_count + e2e_count
    expectations = {
        "README.md": (
            str(total_count),
            f"{default_count} default",
            f"{e2e_count} explicit Playwright browser e2e tests",
            f"{e2e_count} browser tests",
        ),
        "CLAUDE.md": (
            str(total_count),
            f"{default_count} default",
            f"{e2e_count} explicit Playwright browser e2e tests",
        ),
    }
    for doc, snippets in expectations.items():
        text = (ROOT / doc).read_text(encoding="utf-8")
        normalized_text = " ".join(text.split())
        for snippet in snippets:
            assert snippet in normalized_text, f"{doc} should mention {snippet!r}"


@pytest.mark.parametrize(
    ("document", "expected_template"),
    [
        ("README.md", "**v{version} — Alpha.**"),
        ("CLAUDE.md", "**Status**: v{version} alpha"),
        ("CHANGELOG.md", "## {version} - Alpha"),
    ],
)
def test_status_documents_name_current_project_version(
    document: str, expected_template: str
) -> None:
    text = (ROOT / document).read_text(encoding="utf-8")

    assert expected_template.format(version=_project_version()) in text


def test_runtime_version_matches_current_project_version() -> None:
    import pydantic_studio

    assert pydantic_studio.__version__ == _project_version()


def test_agent_guide_uses_format_dispatch_save_guidance() -> None:
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")

    assert "### 5. `save_config` requires a valid tree" in text
    assert "The PreviewPane and `save_yaml` both do this." not in text
    assert "| save_yaml raises ValidationFailedError |" not in text


def test_quick_start_uses_format_dispatch_helpers() -> None:
    for doc in ("README.md", "docs/site/index.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert "from pydantic_studio import build_form_tree, save_config" in text
        assert 'save_config(tree, "config.yaml")' in text

    tutorial = (ROOT / "docs" / "site" / "tutorial.md").read_text(encoding="utf-8")
    assert "from pydantic_studio import save_config, load_config" in tutorial
    assert "from pydantic_studio import save_yaml" not in tutorial
    assert "save_yaml(tree" not in tutorial


def test_release_guide_names_console_script_entry_point_verification() -> None:
    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")

    assert "console script entry points" in guide


def test_docs_build_smoke_uses_current_python_environment() -> None:
    source = (ROOT / "tests" / "unit" / "test_docs_build.py").read_text(encoding="utf-8")

    assert "sys.executable" in source
    assert '"-m",' in source
    assert '"mkdocs",' in source
    assert "shutil.which" not in source


def test_docs_build_smoke_has_subprocess_timeout() -> None:
    source = (ROOT / "tests" / "unit" / "test_docs_build.py").read_text(encoding="utf-8")

    assert "timeout=" in source


def test_workflow_jobs_have_timeout_limits() -> None:
    for workflow_name in ("ci.yml", "publish.yml"):
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        for job_name, job in workflow["jobs"].items():
            assert "timeout-minutes" in job, f"{workflow_name}:{job_name} needs a timeout"
            assert isinstance(job["timeout-minutes"], int)
            assert 1 <= job["timeout-minutes"] <= 60


def test_uv_lock_is_tracked_and_not_ignored() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "uv.lock"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "--quiet", "uv.lock"],
        check=False,
        cwd=ROOT,
    )

    assert tracked.returncode == 0, tracked.stderr
    assert ignored.returncode == 1


def test_workflows_install_dependencies_from_locked_resolution() -> None:
    expected_install_commands = {
        ("ci.yml", "python"): "uv sync --locked --python ${{ matrix.python-version }}",
        ("ci.yml", "release-gate"): "uv sync --locked --all-extras --python 3.13",
        ("publish.yml", "build"): "uv sync --locked --all-extras --python 3.13",
    }
    for (workflow_name, job_name), expected in expected_install_commands.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        install_steps = [
            step for step in steps if step.get("name") == "Install Python dependencies"
        ]

        assert len(install_steps) == 1
        assert install_steps[0]["run"] == expected

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "uv sync --locked --all-extras --python 3.13" in guide


def test_ci_runs_python_311_lowest_direct_dependencies() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "ci.yml")
    job = workflow["jobs"]["lowest-direct"]
    steps = job["steps"]
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    groups = pyproject["dependency-groups"]

    assert job["runs-on"] == "ubuntu-latest"
    assert "needs" not in job
    assert any(
        str(step.get("uses", "")).startswith("actions/checkout@") for step in steps
    )
    assert any(
        str(step.get("uses", "")).startswith("actions/setup-python@")
        and step.get("with", {}).get("python-version") == "3.11"
        for step in steps
    )
    assert any(
        str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in steps
    )

    commands = [step.get("run", "") for step in steps]
    sync = (
        "uv sync --resolution lowest-direct --all-extras "
        "--no-default-groups --group test --python 3.11"
    )
    assert sync in commands
    assert "uv run --no-sync python -m pytest -q" in commands
    assert any("sys.version_info[:2] == (3, 11)" in command for command in commands)
    assert all("--locked" not in command for command in commands)
    assert "pydantic>=2.12" in pyproject["project"]["dependencies"]
    assert "typer>=0.19" in pyproject["project"]["dependencies"]
    assert "textual>=7.0" in pyproject["project"]["dependencies"]
    assert {"include-group": "test"} in groups["dev"]
    assert {"pytest-cov", "ruff", "pyright"}.isdisjoint(groups["test"])


def test_release_guide_uses_publish_python_environment_for_local_preflight() -> None:
    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    install = "uv sync --locked --all-extras --python 3.13"
    default_tests = "uv run pytest -q"

    assert install in guide
    assert guide.index(install) < guide.index(default_tests)


def test_release_guide_verifies_uv_python_before_local_preflight_gates() -> None:
    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    install = "uv sync --locked --all-extras --python 3.13"
    version_check = "assert sys.version_info[:2] == (3, 13), sys.version"
    default_tests = "uv run pytest -q"

    assert version_check in guide
    assert guide.index(install) < guide.index(version_check) < guide.index(default_tests)


def test_release_gates_verify_project_metadata_version_matches_runtime() -> None:
    expected_run = """uv run python - <<'PY'
from pathlib import Path
import tomllib

import pydantic_studio as ps

pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
assert pyproject["project"]["version"] == ps.__version__, (
    pyproject["project"]["version"],
    ps.__version__,
)
PY
"""
    for workflow_name, job_name in {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        metadata_steps = [
            step for step in steps if step.get("name") == "Verify package metadata version"
        ]

        assert len(metadata_steps) == 1
        assert metadata_steps[0]["run"] == expected_run

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert 'pyproject["project"]["version"] == ps.__version__' in guide


def test_workflows_define_concurrency_policies() -> None:
    ci = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "ci.yml")
    publish = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")

    assert ci["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": True,
    }
    assert publish["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": False,
    }


def test_workflows_persist_checkout_safely_and_pin_external_actions() -> None:
    expected_checkout_counts = {"ci.yml": 3, "publish.yml": 1}
    expected_action_counts = {"ci.yml": 11, "publish.yml": 10}
    for wrong_ref in ("0" * 40, "a" * 40):
        wrong_uses = f"actions/checkout@{wrong_ref}"
        with pytest.raises(AssertionError):
            _assert_verified_action_pin(wrong_uses, f"      - uses: {wrong_uses} # v7.0.0")
    checkout_sha, _ = VERIFIED_ACTION_PINS["actions/checkout"]
    checkout_uses = f"actions/checkout@{checkout_sha}"
    with pytest.raises(AssertionError):
        _assert_verified_action_pin(
            checkout_uses, f"      - uses: {checkout_uses} # v99.99.99"
        )
    assert _parse_external_action_use(f"./local-action@{'a' * 40}") is None
    assert _parse_external_action_use(f"docker://example.invalid/action@{'a' * 40}") is None
    unknown_subdirectory_uses = f"github/codeql-action/init@{'a' * 40}"
    assert _parse_external_action_use(unknown_subdirectory_uses) is not None
    with pytest.raises(AssertionError):
        _assert_verified_action_pin(
            unknown_subdirectory_uses,
            f"      - uses: {unknown_subdirectory_uses} # v3.0.0",
        )

    for workflow_name, expected_checkout_count in expected_checkout_counts.items():
        path = ROOT / ".github" / "workflows" / workflow_name
        workflow = YAML(typ="safe").load(path)
        action_steps = [
            (job_name, step)
            for job_name, job in workflow["jobs"].items()
            for step in job.get("steps", [])
            if _parse_external_action_use(str(step.get("uses", ""))) is not None
        ]
        checkout_steps = [
            (job_name, step)
            for job_name, step in action_steps
            if str(step["uses"]).startswith("actions/checkout@")
        ]
        source_action_lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if _EXTERNAL_ACTION_SOURCE_LINE.fullmatch(line)
        ]

        assert len(action_steps) == expected_action_counts[workflow_name]
        assert len(source_action_lines) == expected_action_counts[workflow_name]
        for (_, step), source_line in zip(action_steps, source_action_lines, strict=True):
            _assert_verified_action_pin(str(step["uses"]), source_line)
        assert len(checkout_steps) == expected_checkout_count
        for job_name, step in checkout_steps:
            assert step.get("with", {}).get("persist-credentials") is False, (
                f"{workflow_name}:{job_name} must not persist checkout credentials"
            )


def test_dependabot_includes_required_dependency_ecosystems() -> None:
    dependabot = YAML(typ="safe").load(ROOT / ".github" / "dependabot.yml")
    updates = {
        (update["package-ecosystem"], update["directory"]): update
        for update in dependabot["updates"]
    }
    required = {
        ("github-actions", "/"),
        ("uv", "/"),
        ("npm", "/frontend"),
    }

    assert required <= updates.keys()

    uv_update = updates[("uv", "/")]
    assert uv_update["schedule"] == {
        "interval": "weekly",
        "day": "monday",
        "time": "07:30",
        "timezone": "Etc/UTC",
    }
    assert uv_update["open-pull-requests-limit"] == 5
    assert uv_update["commit-message"] == {"prefix": "chore(deps)"}


def test_publish_workflow_uses_package_name_and_read_only_default_token() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")

    assert workflow["name"] == "Publish packages"
    assert workflow["permissions"] == {"contents": "read"}


def test_publish_workflow_uses_trusted_publishing_without_api_token_secret() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")
    build_job = workflow["jobs"]["build"]
    publish_job = workflow["jobs"]["publish-pypi"]

    assert build_job["permissions"] == {"contents": "read"}
    assert publish_job["environment"]["name"] == "pypi"
    assert publish_job["environment"]["url"] == "https://pypi.org/p/pydantic-studio"
    assert publish_job["permissions"] == {"id-token": "write"}

    publish_steps = [
        step
        for step in publish_job["steps"]
        if str(step.get("uses", "")).startswith("pypa/gh-action-pypi-publish@")
    ]
    assert len(publish_steps) == 1
    assert "with" not in publish_steps[0]
    assert "continue-on-error" not in publish_steps[0]
    assert "id" not in publish_steps[0]
    assert "outputs" not in publish_job
    assert not any(
        step.get("name") == "Warn if PyPI publish failed" for step in publish_job["steps"]
    )


def test_publish_workflow_refuses_release_tags_not_on_main() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")
    build_steps = workflow["jobs"]["build"]["steps"]

    checkout = next(
        step
        for step in build_steps
        if str(step.get("uses", "")).startswith("actions/checkout@")
    )
    # Full history is required for the ancestry check below.
    assert checkout["with"]["fetch-depth"] == 0

    guard = next(
        step
        for step in build_steps
        if step.get("name") == "Ensure the release tag is on main"
    )
    run = guard["run"]
    assert "git merge-base --is-ancestor" in run
    assert "origin/main" in run
    assert "refusing to publish" in run
    # The guard must fail fast, before the expensive build/test steps.
    guard_index = build_steps.index(guard)
    install_index = next(
        i
        for i, step in enumerate(build_steps)
        if step.get("name") == "Install Python dependencies"
    )
    assert guard_index < install_index


def test_publish_workflow_pushes_to_piesource_independently() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")
    publish_job = workflow["jobs"]["publish-piesource"]

    assert publish_job["needs"] == "build"
    publish_steps = [
        step
        for step in publish_job["steps"]
        if str(step.get("uses", "")).startswith("pypa/gh-action-pypi-publish@")
    ]
    assert len(publish_steps) == 1
    assert "continue-on-error" not in publish_steps[0]
    assert "id" not in publish_steps[0]
    assert "outputs" not in publish_job
    assert publish_steps[0]["with"] == {
        "repository-url": "${{ secrets.PIESOURCE_REPOSITORY_URL }}",
        "user": "${{ secrets.PIESOURCE_USERNAME }}",
        "password": "${{ secrets.PIESOURCE_PASSWORD }}",
    }
    assert not any(
        step.get("name") == "Warn if piesource publish failed"
        for step in publish_job["steps"]
    )


def test_publish_workflow_reports_registry_publish_failures_after_both_attempts() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")

    assert "outputs" not in workflow["jobs"]["publish-pypi"]
    assert "outputs" not in workflow["jobs"]["publish-piesource"]

    result_job = workflow["jobs"]["publish-result"]
    assert result_job["needs"] == ["publish-pypi", "publish-piesource"]
    assert result_job["if"] == "${{ always() }}"
    result_step = result_job["steps"][0]
    assert result_step["env"] == {
        "PYPI_RESULT": "${{ needs.publish-pypi.result }}",
        "PIESOURCE_RESULT": "${{ needs.publish-piesource.result }}",
    }
    assert "One or more registry publishes failed" in result_step["run"]

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "Re-run failed jobs" in guide


def test_publish_workflow_uploads_release_artifact_strictly() -> None:
    workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / "publish.yml")
    build_steps = workflow["jobs"]["build"]["steps"]

    upload_steps = [
        step
        for step in build_steps
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(upload_steps) == 1
    assert upload_steps[0]["with"] == {
        "name": "python-package-distributions",
        "path": "dist/",
        "if-no-files-found": "error",
        "retention-days": 30,
    }

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "fails immediately if no distributions are present" in guide
    assert "retains that artifact for 30 days" in guide


def test_distribution_build_steps_start_from_clean_dist_directory() -> None:
    workflow_jobs = {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }
    for workflow_name, job_name in workflow_jobs.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        build_steps = [step for step in steps if step.get("name") == "Build distributions"]

        assert len(build_steps) == 1
        assert build_steps[0]["run"] == "rm -rf dist\nuv build\n"

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "rm -rf dist\nuv build" in guide


def test_distribution_release_metadata_is_verified_before_install_smokes() -> None:
    workflow_jobs = {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }
    command = "uv run python scripts/verify_distribution_metadata.py dist"
    for workflow_name, job_name in workflow_jobs.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        names = [step.get("name") for step in steps]
        verify_index = names.index("Verify distribution release metadata")
        wheel_smoke_index = names.index("Smoke-test wheel install")
        verify_step = steps[verify_index]

        assert names.index("Check distribution metadata") < verify_index < wheel_smoke_index
        assert verify_step["run"] == command

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert guide.index("uv run twine check dist/*") < guide.index(command) < guide.index(
        "rm -rf .dist-smoke-wheel"
    )


def test_distribution_release_metadata_uses_shared_verifier_script() -> None:
    command = "uv run python scripts/verify_distribution_metadata.py dist"

    assert (ROOT / "scripts" / "verify_distribution_metadata.py").is_file()

    for workflow_name, job_name in {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        verify_steps = [
            step for step in steps if step.get("name") == "Verify distribution release metadata"
        ]

        assert len(verify_steps) == 1
        assert verify_steps[0]["run"] == command

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert command in guide
    assert "zipfile.ZipFile(wheel)" not in guide


def test_distribution_smoke_tests_start_from_clean_virtualenvs() -> None:
    workflow_jobs = {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }
    for workflow_name, job_name in workflow_jobs.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        smoke_steps = {
            step.get("name"): step["run"]
            for step in steps
            if "Smoke-test" in step.get("name", "")
        }

        assert smoke_steps["Smoke-test wheel install"].startswith(
            "rm -rf .dist-smoke-wheel\npython -m venv .dist-smoke-wheel\n"
        )
        assert smoke_steps["Smoke-test source distribution install"].startswith(
            "rm -rf .dist-smoke-sdist\npython -m venv .dist-smoke-sdist\n"
        )

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "rm -rf .dist-smoke-wheel\nuv run python -m venv .dist-smoke-wheel" in guide
    assert "rm -rf .dist-smoke-sdist\nuv run python -m venv .dist-smoke-sdist" in guide


def test_release_guide_uses_uv_python_for_local_smoke_virtualenvs() -> None:
    lines = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8").splitlines()

    for env_name in ("wheel", "sdist", "email"):
        assert f"uv run python -m venv .dist-smoke-{env_name}" in lines
        assert f"python -m venv .dist-smoke-{env_name}" not in lines


def test_release_guide_uses_uv_python_for_local_wheel_discovery() -> None:
    lines = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8").splitlines()

    assert "  uv run python - <<'PY'" in lines
    assert "  python - <<'PY'" not in lines


def test_distribution_smoke_tests_verify_typed_marker_and_frontend_bundle() -> None:
    workflow_jobs = {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }
    required_snippets = [
        'resources.files("pydantic_studio").joinpath("py.typed").is_file()',
        '"renderers/html/static/dist/index.html"',
    ]
    for workflow_name, job_name in workflow_jobs.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        smoke_steps = [
            step["run"]
            for step in steps
            if step.get("name")
            in {
                "Smoke-test wheel install",
                "Smoke-test source distribution install",
            }
        ]

        assert len(smoke_steps) == 2
        for run in smoke_steps:
            for snippet in required_snippets:
                assert snippet in run

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert ".dist-smoke-wheel/bin/python - <<'PY'" in guide
    assert ".dist-smoke-sdist/bin/python - <<'PY'" in guide
    for snippet in required_snippets:
        assert snippet in guide


def test_distribution_smoke_tests_verify_email_extra_install() -> None:
    workflow_jobs = {
        "ci.yml": "release-gate",
        "publish.yml": "build",
    }
    required_snippets = [
        "Smoke-test email extra install",
        "rm -rf .dist-smoke-email",
        "python -m venv .dist-smoke-email",
        'pip install "${wheel}[email]"',
        "import email_validator",
    ]
    for workflow_name, job_name in workflow_jobs.items():
        workflow = YAML(typ="safe").load(ROOT / ".github" / "workflows" / workflow_name)
        steps = workflow["jobs"][job_name]["steps"]
        email_steps = [
            step for step in steps if step.get("name") == "Smoke-test email extra install"
        ]

        assert len(email_steps) == 1
        for snippet in required_snippets[1:]:
            assert snippet in email_steps[0]["run"]

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    for snippet in required_snippets:
        assert snippet in guide


def test_package_metadata_exposes_support_project_urls() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    urls = pyproject["project"]["urls"]

    assert urls == {
        "Source": "https://github.com/invoker-bot/pydantic-studio",
        "Documentation": "https://github.com/invoker-bot/pydantic-studio/tree/main/docs/site",
        "Issues": "https://github.com/invoker-bot/pydantic-studio/issues",
        "Changelog": "https://github.com/invoker-bot/pydantic-studio/blob/main/CHANGELOG.md",
        "Security": "https://github.com/invoker-bot/pydantic-studio/blob/main/SECURITY.md",
        "Contributing": "https://github.com/invoker-bot/pydantic-studio/blob/main/CONTRIBUTING.md",
    }

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "Source, Documentation, Issues, Changelog," in guide


def test_package_metadata_exposes_changelog_and_release_notes() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    urls = pyproject["project"]["urls"]

    assert urls["Changelog"] == (
        "https://github.com/invoker-bot/pydantic-studio/blob/main/CHANGELOG.md"
    )

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    required_snippets = [
        "# Changelog",
        "## 0.4.0",
        "Interactive editor for Pydantic models",
        "wheel and sdist install smoke gates",
        "GitHub OIDC Trusted Publishing",
    ]
    for snippet in required_snippets:
        assert snippet in changelog

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "Changelog project URL" in guide


def test_source_distribution_includes_changelog_file() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert "CHANGELOG.md" in pyproject["tool"]["uv"]["build-backend"]["source-include"]


def test_package_metadata_exposes_security_policy() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["urls"]["Security"] == (
        "https://github.com/invoker-bot/pydantic-studio/blob/main/SECURITY.md"
    )
    assert "SECURITY.md" in pyproject["tool"]["uv"]["build-backend"]["source-include"]

    policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    for snippet in (
        "# Security Policy",
        "Supported Versions",
        "Reporting a Vulnerability",
        "Do not report suspected vulnerabilities in public issues",
    ):
        assert snippet in policy

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "Security project URL" in guide


def test_package_metadata_exposes_contributing_guide() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["urls"]["Contributing"] == (
        "https://github.com/invoker-bot/pydantic-studio/blob/main/CONTRIBUTING.md"
    )
    assert "CONTRIBUTING.md" in pyproject["tool"]["uv"]["build-backend"]["source-include"]

    guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    for snippet in (
        "# Contributing",
        "uv sync",
        "uv run pytest -q",
        "Do not push to origin without maintainer confirmation",
    ):
        assert snippet in guide

    release = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "Contributing project URL" in release


def test_package_metadata_exposes_license_and_discovery_terms() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]

    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert "License :: OSI Approved :: MIT License" in project["classifiers"]
    assert project["keywords"] == [
        "config",
        "editor",
        "fastapi",
        "pydantic",
        "textual",
    ]

    guide = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    assert "MIT license classifier and PyPI search keywords" in guide


def test_release_guide_documents_external_trusted_publisher_setup() -> None:
    guide = ROOT / "docs" / "site" / "release.md"
    text = guide.read_text(encoding="utf-8")

    required_snippets = [
        "# Release",
        "GitHub Actions",
        "invoker-bot/pydantic-studio",
        ".github/workflows/publish.yml",
        "pypi",
        "https://pypi.org/p/pydantic-studio",
        "Do not create or store a `PYPI_API_TOKEN`",
        "uv run pytest -q",
        "uv run python -m pytest tests/e2e -p playwright -o \"addopts=-ra\"",
        "uv build",
        "uv run twine check dist/*",
        "$RELEASE_TAG",
    ]
    for snippet in required_snippets:
        assert snippet in text

    mkdocs = YAML(typ="safe").load(ROOT / "mkdocs.yml")
    assert {"Release": "release.md"} in mkdocs["nav"]


def test_release_guide_checks_tag_matches_package_version_before_tagging() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    required_snippets = [
        "project_version=",
        'Path("pyproject.toml").read_text(encoding="utf-8")',
        'pyproject["project"]["version"]',
        'RELEASE_TAG="v${project_version}"',
        'tag_version="${RELEASE_TAG#v}"',
        "pkg_version=$(uv run python -c 'import pydantic_studio as ps; print(ps.__version__)')",
        'if [ "$tag_version" != "$pkg_version" ]; then',
        'git tag "$RELEASE_TAG"',
    ]
    for snippet in required_snippets:
        assert snippet in text

    assert 'RELEASE_TAG="v0.4.0"' not in text
    assert text.index("project_version=") < text.index('RELEASE_TAG="v${project_version}"')
    assert text.index('if [ "$tag_version" != "$pkg_version" ]; then') < text.index(
        'git tag "$RELEASE_TAG"'
    )


def test_release_tagging_fails_on_version_read_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git_calls = tmp_path / "git-calls"
    stubs = {
        "git": """#!/bin/sh
printf '%s\\n' "$*" >> "$GIT_CALLS"
case "$*" in
  "status --short") exit 0 ;;
  "rev-parse HEAD"|"rev-parse origin/main") echo deadbeef ;;
  "rev-parse --short HEAD") echo deadbee ;;
esac
exit 0
""",
        "gh": """#!/bin/sh
echo 'completed success'
""",
        "uv": """#!/bin/sh
exit 42
""",
    }
    for name, source in stubs.items():
        executable = bin_dir / name
        executable.write_text(source, encoding="utf-8")
        executable.chmod(0o755)

    monkeypatch.setenv("GIT_CALLS", str(git_calls))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    shell = _release_tagging_shell()
    result = subprocess.run(
        ["bash", "-c", shell],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=10,
    )
    calls = git_calls.read_text(encoding="utf-8").splitlines()

    assert result.returncode != 0, (
        f"tagging unexpectedly succeeded; stdout={result.stdout!r}, "
        f"stderr={result.stderr!r}, git_calls={calls!r}"
    )
    assert not any(call.startswith(("tag ", "push ")) for call in calls)
    assert shell.splitlines()[0] == "set -euo pipefail"


def test_release_guide_requires_clean_origin_main_before_tagging() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    fetch = "git fetch origin main:refs/remotes/origin/main"
    clean = 'if [ -n "$(git status --short)" ]; then'
    origin_main = 'if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then'
    tag = 'git tag "$RELEASE_TAG"'

    for snippet in (
        fetch,
        clean,
        "Worktree has uncommitted changes",
        origin_main,
        "HEAD does not match origin/main",
    ):
        assert snippet in text

    assert text.index(fetch) < text.index(clean) < text.index(origin_main) < text.index(tag)


def test_release_guide_verifies_main_ci_status_before_tagging() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    origin_main = 'if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then'
    ci_check = "gh run list"
    tag = 'git tag "$RELEASE_TAG"'

    for snippet in (
        "GitHub CLI",
        ci_check,
        "--workflow CI",
        "--branch main",
        '--commit "$(git rev-parse HEAD)"',
        "--json conclusion,status",
        "completed success",
        "CI is not green",
    ):
        assert snippet in text

    assert text.index(origin_main) < text.index(ci_check) < text.index(tag)


def test_release_guide_pushes_verified_release_tag_after_tagging() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    tag = 'git tag "$RELEASE_TAG"'
    push = 'git push origin "$RELEASE_TAG"'
    workflow = "Pushing `$RELEASE_TAG` starts `.github/workflows/publish.yml`"

    assert push in text
    assert text.index(tag) < text.index(push) < text.index(workflow)


def test_release_guide_installs_playwright_browser_before_e2e() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    install = "uv run playwright install --with-deps chromium"
    e2e = 'uv run python -m pytest tests/e2e -p playwright -o "addopts=-ra"'

    assert install in text
    assert text.index(install) < text.index(e2e)


def test_release_guide_installs_frontend_dependencies_before_bundle_build() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    install = "pnpm install --frozen-lockfile"
    build = "pnpm build"

    assert install in text
    assert text.index(install) < text.index(build)


def test_release_guide_checks_committed_frontend_bundle_after_build() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")
    build = "pnpm build"
    drift_check = "git diff --exit-code -- src/pydantic_studio/renderers/html/static/dist"
    e2e = 'uv run python -m pytest tests/e2e -p playwright -o "addopts=-ra"'

    assert drift_check in text
    assert text.index(build) < text.index(drift_check) < text.index(e2e)


def test_release_guide_documents_independent_piesource_publish() -> None:
    text = (ROOT / "docs" / "site" / "release.md").read_text(encoding="utf-8")

    required_snippets = [
        "publish-pypi",
        "publish-piesource",
        "PIESOURCE_REPOSITORY_URL",
        "PIESOURCE_USERNAME",
        "PIESOURCE_PASSWORD",
        "PyPI publish failed",
        "piesource publish failed",
        "publish-result",
        "One or more registry publishes failed",
        "independent",
    ]
    for snippet in required_snippets:
        assert snippet in text


def test_docs_site_metadata_matches_project_source_url_without_placeholders() -> None:
    mkdocs = YAML(typ="safe").load(ROOT / "mkdocs.yml")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    source_url = pyproject["project"]["urls"]["Source"]

    assert mkdocs["repo_url"] == source_url
    assert mkdocs.get("site_url") != "https://pydantic-studio.example"
