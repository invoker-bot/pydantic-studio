# Release and Scale Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development to implement this plan task-by-task.
> Every behavior or workflow change follows superpowers:test-driven-development.

**Goal:** Make dependency, CI, publishing, and version guarantees match their
names, then record a reproducible non-gating scale baseline.

**Architecture:** Treat workflow YAML and repository metadata as executable
interfaces guarded by semantic meta-tests. Keep the primary environment locked,
exercise lowest direct dependencies in an isolated lane, and measure current
full-tree costs without introducing performance thresholds or a protocol rewrite.

**Tech Stack:** uv, GitHub Actions, Dependabot, pytest, PyYAML, Pydantic v2,
Python stdlib timing and JSON

## Global Constraints

- `uv.lock` is universal, tracked, and used by normal CI and publishing.
- The lowest-direct job is deliberately unlocked and Python 3.11-only.
- Publisher jobs fail normally; aggregate reporting must not mask failures.
- All external Actions use verified 40-character commit SHAs with version
  comments.
- Meta-tests prove the expected workflow step exists before checking its
  configuration; zero matches must fail.
- Version examples derive from `[project].version`; do not rewrite independent
  synthetic-version fixtures.
- The scale baseline is manual and non-gating with no pass/fail thresholds.
- Run shell commands through `rtk`; do not stage `.codex/config.toml`.
- Commit every task separately with its tests.

---

### Task 1: Track the universal lockfile and restore locked gates

**Files:**
- Modify: `.gitignore`
- Add: `uv.lock`
- Modify: `.github/workflows/ci.yml`
- Modify: `.github/workflows/publish.yml`
- Modify: `docs/site/release.md`
- Modify: `tests/unit/test_release_readiness_docs.py`

- [ ] **Step 1: Add lockfile and command RED tests**

Add `test_uv_lock_is_tracked_and_not_ignored` using
`git ls-files --error-unmatch uv.lock` and
`git check-ignore --no-index --quiet uv.lock`. Require these exact commands in
the workflows:

- matrix CI: `uv sync --locked --python ${{ matrix.python-version }}`;
- CI release gate: `uv sync --locked --all-extras --python 3.13`;
- publish build: `uv sync --locked --all-extras --python 3.13`.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "uv_lock or locked_resolution" -q
```

Expected: `uv.lock` is ignored/untracked and all three sync commands lack the
locked flag.

- [ ] **Step 3: Make the primary path locked**

Remove the lockfile ignore rule, add the existing universal `uv.lock`, add only
the three required flags, and update release documentation to use `--locked`.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv lock --check
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "uv_lock or locked_resolution" -q
rtk git diff --check
rtk git add .gitignore uv.lock .github/workflows docs/site/release.md \
  tests/unit/test_release_readiness_docs.py
rtk git commit -m "ci: enforce locked dependency resolution"
```

### Task 2: Exercise Python 3.11 lowest-direct dependencies

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Modify: `.github/workflows/ci.yml`
- Modify: `tests/unit/test_release_readiness_docs.py`

- [ ] **Step 1: Add the independent-lane RED test**

Add `test_ci_runs_python_311_lowest_direct_dependencies`. Require a
`lowest-direct` job on Python 3.11 with:

```text
uv sync --resolution lowest-direct --all-extras --no-default-groups --group test --python 3.11
uv run --no-sync python -m pytest -q
```

Assert the job has checkout, setup-python, setup-uv, an explicit Python-version
assertion, no `--locked`, and no dependency on the locked matrix job.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest \
  tests/unit/test_release_readiness_docs.py::test_ci_runs_python_311_lowest_direct_dependencies -q
```

Expected: `KeyError: 'lowest-direct'`.

- [ ] **Step 3: Isolate runnable test dependencies**

Create a `test` dependency group containing dependencies required by the
default pytest suite. Make `dev` include that group. Keep `pytest-cov`, `ruff`,
and `pyright` out of the lowest-direct install because they are not required by
the default suite and currently have no meaningful lower bound. Add the exact
job and commands from Step 1, then regenerate the lock.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv lock
rtk uv lock --dry-run --resolution lowest-direct --python 3.11
rtk uv run pytest \
  tests/unit/test_release_readiness_docs.py::test_ci_runs_python_311_lowest_direct_dependencies -q
rtk uv run pytest -q
rtk git add pyproject.toml uv.lock .github/workflows/ci.yml \
  tests/unit/test_release_readiness_docs.py
rtk git commit -m "ci: test lowest direct dependencies on python 3.11"
```

### Task 3: Monitor uv dependencies with Dependabot

**Files:**
- Modify: `.github/dependabot.yml`
- Modify: `tests/unit/test_release_readiness_docs.py`

- [ ] **Step 1: Replace the brittle exact-config assertion**

Add `test_dependabot_includes_required_dependency_ecosystems`. Index updates by
`(package-ecosystem, directory)` and require this subset:

- `("github-actions", "/")`
- `("uv", "/")`
- `("npm", "/frontend")`

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest \
  tests/unit/test_release_readiness_docs.py::test_dependabot_includes_required_dependency_ecosystems -q
```

Expected: `("uv", "/")` is absent.

- [ ] **Step 3: Add the uv update entry**

Configure weekly root uv updates for Monday 07:30 UTC, open-pull-request limit
5, and commit prefix `chore(deps)`. Do not forbid future ecosystems in the test.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py -q
rtk git add .github/dependabot.yml tests/unit/test_release_readiness_docs.py
rtk git commit -m "ci: monitor uv dependencies with dependabot"
```

### Task 4: Make failed publisher jobs directly retryable

**Files:**
- Modify: `.github/workflows/publish.yml`
- Modify: `docs/site/release.md`
- Modify: `tests/unit/test_release_readiness_docs.py`

- [ ] **Step 1: Reverse the masking assertions**

Require PyPI and piesource publish steps to omit `continue-on-error`. Require
publisher jobs to omit step-outcome outputs. Require the aggregate job to keep
both publishers in `needs`, run under `${{ always() }}`, and inspect:

```text
${{ needs.publish-pypi.result }}
${{ needs.publish-piesource.result }}
```

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "trusted_publishing or piesource_independently or registry_publish_failures" -q
```

Expected: both publishers currently mask failure and export step outcomes.

- [ ] **Step 3: Let jobs fail normally**

Remove `continue-on-error`, publish-step IDs, job outputs, and warning steps.
Make the aggregate shell evaluate the two job results. Document that GitHub's
Re-run failed jobs targets the failed publisher plus the dependent aggregate.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "trusted_publishing or piesource_independently or registry_publish_failures" -q
rtk uv run pytest tests/unit/test_release_readiness_docs.py -q
rtk git add .github/workflows/publish.yml docs/site/release.md \
  tests/unit/test_release_readiness_docs.py
rtk git commit -m "ci: make failed registry publishes retryable"
```

### Task 5: Pin Actions and make checkout tests non-vacuous

**Files:**
- Modify: `.github/workflows/ci.yml`
- Modify: `.github/workflows/publish.yml`
- Modify: `tests/unit/test_release_readiness_docs.py`

**Verified pins:**
- `actions/checkout@9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0 # v7.0.0`
- `actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0`
- `astral-sh/setup-uv@37802adc94f370d6bfd71619e3f0bf239e1f3b78 # v7.6.0`
- `pnpm/action-setup@b906affcce14559ad1aafd4ab0e942779e9f58b1 # v4.3.0`
- `actions/setup-node@48b55a011bda9f5d6aeb4c2d9c7362e8dae4041e # v6.4.0`
- `actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2`
- `actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0`
- `pypa/gh-action-pypi-publish@cef221092ed1bacb1cc03d23a2d87d1d172e277b # v1.14.0`

- [ ] **Step 1: Add non-vacuous RED tests**

Match any `actions/checkout@` suffix, assert checkout counts are exactly 3 in
CI and 1 in publish, then require `persist-credentials: false` on each without
requiring the whole `with` mapping to be equal.

Add a pinning test that asserts external-action step counts are exactly 11 in
CI and 10 in publish, each `uses` suffix is a 40-character lowercase SHA, and
the source line retains a `# vX.Y.Z` comment. Update existing action lookups to
match repository prefixes rather than movable version tags.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "persist_checkout or pin_external_actions" -q
```

Expected: the corrected checkout test finds four references rather than zero,
and every current action reference uses a movable tag.

- [ ] **Step 3: Apply only verified pins**

Replace each external action reference with the corresponding pin above and
retain its version comment.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "persist_checkout or pin_external_actions" -q
rtk uv run pytest tests/unit/test_release_readiness_docs.py -q
rtk git add .github/workflows tests/unit/test_release_readiness_docs.py
rtk git commit -m "ci: pin external actions to commit shas"
```

### Task 6: Derive release examples from the project version

**Files:**
- Modify: `README.md`
- Modify: `CLAUDE.md`
- Modify: `docs/site/release.md`
- Modify: `tests/unit/test_release_readiness_docs.py`

- [ ] **Step 1: Add project-version RED tests**

Add `_project_version()` backed by `tomllib`. Require README, CLAUDE, and
CHANGELOG to name the current project version. Change tag tests to reject a
hard-coded `v0.4.0`: the release shell must read `[project].version`, assign
`RELEASE_TAG="v${project_version}"`, compare it with runtime `__version__`, and
use `$RELEASE_TAG` in workflow-start instructions.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py \
  -k "current_project_version or tag_matches_package_version or pushes_verified_release_tag" -q
```

Expected: status and release docs still name `0.4.0` while `pyproject.toml`
declares `0.5.2`.

- [ ] **Step 3: Derive and synchronize examples**

Update status documents to the current project version and derive the release
tag with a stdlib TOML read. Preserve the distribution verifier's independent
synthetic `0.4.0` fixture.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest tests/unit/test_release_readiness_docs.py -q
rtk uv run mkdocs build --strict
rtk git add README.md CLAUDE.md docs/site/release.md \
  tests/unit/test_release_readiness_docs.py
rtk git commit -m "docs(release): derive examples from project version"
```

### Task 7: Record a non-gating full-tree scale baseline

**Files:**
- Create: `benchmarks/__init__.py`
- Create: `benchmarks/scale_baseline.py`
- Create: `benchmarks/README.md`
- Create: `benchmarks/scale-baseline.json`
- Create: `tests/unit/test_scale_baseline.py`

- [ ] **Step 1: Add baseline-contract RED tests**

Require default field counts `(100, 1_000, 5_000)`. For a three-field,
one-repeat run, require `mutation_ms`, `web_payload_ms`, `web_payload_bytes`,
`preview_ms`, `preview_bytes`, and `snapshot_bytes`. Parse the committed JSON
and require exactly the three default sizes; assert no timing threshold.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest tests/unit/test_scale_baseline.py -q
```

Expected: `benchmarks.scale_baseline` does not exist.

- [ ] **Step 3: Implement the measurement script**

Use `pydantic.create_model` for defaulted integer fields. Measure successful
`tree.set_value("field_0", 1)`, full `tree_to_json` plus compact JSON byte size,
`render_yaml_preview` plus byte size, and the sum of snapshot byte lengths.
Use `perf_counter_ns`, repeat each measurement, and report the median. Include
Python/package versions and repeat count in CLI output. Document that the tool
is manual, non-gating, has no threshold, and does not trigger a protocol rewrite.

- [ ] **Step 4: Generate, verify, and commit the baseline**

```bash
rtk uv run pytest tests/unit/test_scale_baseline.py -q
rtk uv run python benchmarks/scale_baseline.py \
  --fields 100 1000 5000 --repeats 3 \
  --output benchmarks/scale-baseline.json
rtk uv run pytest tests/unit/test_scale_baseline.py -q
rtk uv run ruff check benchmarks tests/unit/test_scale_baseline.py
rtk git diff --check
rtk git add benchmarks tests/unit/test_scale_baseline.py
rtk git commit -m "perf: record full-tree scale baseline"
```

