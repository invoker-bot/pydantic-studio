# Stability Hardening Design

**Date:** 2026-07-10
**Status:** Scope approved; awaiting written-spec review
**Scope:** Data integrity, validate-first behavior, renderer/session correctness,
Web embedding safety, and release reproducibility

## Context

pydantic-studio has a strong verification baseline, but a focused audit found
several defects that remain possible while the normal test, lint, type, docs, and
browser gates are green. The highest-risk failures are silent or misleading:

- the browser can report **Saved** before the final field mutation reaches the
  server;
- TOML output can remove `None` elements from a sequence;
- a custom builder registry is used to build the initial tree but is lost by
  later mutations;
- several locally-invalid values mutate the tree and fail only at submit time;
- renderer and release meta-tests can pass without exercising the behavior they
  claim to protect.

This design fixes those defects with tests first. It also introduces safer Web
embedding and secret-wire behavior, while retaining explicit compatibility
escape hatches for callers that need the old behavior during migration.

## Goals

1. Eliminate known silent data loss and false-success outcomes.
2. Apply the validate-first contract consistently: a rejected local mutation
   changes neither tree state nor snapshot history.
3. Preserve a caller-supplied registry for the full editable lifetime of a tree.
4. Make supported behavior consistent across console, TUI, Web, and file formats.
5. Give embedded Web deployments usable CSRF and authentication integration
   points without requiring a framework-specific host.
6. Stop returning existing secret values to the browser by default.
7. Make CI and publishing guarantees match their names and documentation.
8. Lock every fix with a failing regression test before production code changes.

## Non-goals

- A visual redesign of the TUI or browser application.
- A full split of `tree/nodes.py`; only extraction directly required by a fix is
  allowed.
- A delta-based Web protocol or virtualized large-form renderer in this cycle.
  Scale benchmarks will be added so a later protocol change has a baseline.
- Encrypted draft storage or general-purpose secret management. Drafts that
  contain secrets remain an explicitly documented at-rest risk.
- Removing compatibility escape hatches in the same release that introduces
  them.

## Compatibility Policy

Changes fall into three categories.

### Compatible defect fixes

The following changes keep public call shapes intact and only reject or correct
behavior that is already invalid or lossy:

- serialize browser mutations before submit;
- reject TOML values that cannot round-trip;
- retain custom registries during mutation;
- support bare containers;
- reject non-`None` values for `None` annotations and foreign Enum members;
- return the real TUI outcome at the CLI boundary;
- preserve an existing file's permission bits during atomic replacement;
- expire never-opened embedded sessions.

### Additive safety controls

Authentication guards, lifecycle status, mapping-key descriptors, dependency
lanes, and benchmark gates are additive. Existing Python call sites continue to
work unless they opt into a new hook.

### Intentional default hardening with escape hatches

Two Web defaults become safer:

- state-changing API requests require a per-session CSRF token;
- existing secret values are hidden from the browser wire payload.

The bundled SPA is updated in the same commits, so normal console/TUI/Web usage
continues to work. Direct API clients can temporarily request legacy behavior
with `csrf_protection=False` and `reveal_secrets=True`. Those switches must be
documented as migration aids and retained for at least one published minor
release before removal is considered.

## Workstream A: Browser Mutation Ordering

### Problem

Field components submit on blur through independent TanStack mutations. The Save
button starts `/api/submit` without waiting for those mutations. A slow final
mutation can therefore arrive after the session is terminal and be rejected,
while the UI has already rendered **Saved**.

### Design

- Introduce one shared mutation coordinator for every tree-changing browser
  operation, including scalar edits, container operations, variant selection,
  undo, redo, submit, and cancel.
- Operations are executed in submission order. Submit is a barrier: it cannot
  start until all earlier tree mutations have settled.
- Save first flushes the focused editor, then enqueues submit.
- The application exposes one global pending state. Save, Cancel, history, and
  structural controls use it instead of checking only their local hook.
- A rejected mutation remains visible and prevents an automatically queued Save
  from reporting success.

### Acceptance tests

1. Delay `/api/mutations`, edit a field, immediately click Save, and assert that
   the saved tree contains the edit.
2. Reject the delayed mutation and assert that Save does not report success.
3. Queue two structural operations and assert server-observed ordering.

## Workstream B: TOML Round-trip Safety

### Problem

TOML has no null value. Current code skips `None` during sequence validation and
filters it during serialization, changing `[1, None, 2]` into `[1, 2]`. It can
also confuse explicit null with an omitted optional field, which matters to
presence-sensitive validators.

### Design

- Any `None` within a TOML sequence, tuple, set, mapping value, or root value is
  unrepresentable and raises a path-specific `ValueError` before the target file
  is touched.
- A field-level `None` may be omitted only when the tree records it as omitted,
  rather than explicitly supplied or edited.
- For an omitted optional field, validate the candidate mapping with the field
  absent and confirm that its effective serialized value matches the tree's
  intended value. Otherwise reject the save.
- Remove sequence filtering from the serializer. Validation, not lossy cleanup,
  decides whether output is legal.

### Acceptance tests

- Cover nested lists, fixed tuples, sets, mappings, root models, aliases, and
  presence-sensitive model validators.
- Every rejection asserts unchanged target bytes and permissions.

## Workstream C: Registry and Type Semantics

### Registry lifetime

`FormTree` retains the registry that built it as runtime-only state. All builder
lookups in seed coercion, sequence/mapping mutations, union selection, reset,
and root-variant paths use that registry rather than `default_registry()`.

- The registry is excluded from snapshots and drafts.
- `build_form_tree(..., registry=...)` attaches it.
- load and draft APIs gain an optional keyword-only `registry` argument and
  attach the supplied registry after reconstruction.
- Existing callers continue to receive the default registry.

### Bare containers

Builders match both parameterized and bare `list`, `set`, and `dict` classes.
Missing item/key/value annotations mean `Any`, not `str`. Round-trip and mutation
tests cover initially empty and pre-populated values.

### `None` and Enum validation

- `NoneBuilder` uses a constant-null representation that rejects every non-null
  value before snapshotting. Reusing a single-choice `LiteralNode` is preferred
  over adding a new wire-visible node kind if it preserves renderer behavior.
- `EnumNode` validates against the resolved Enum class or the concrete classes
  of its choices. Name-based matching remains only in snapshot rehydration.

## Workstream D: Mapping Key Creation

An empty mapping currently lacks a child key node from which the browser can
derive an editor, so the SPA invents `key0`. That fails for UUID, temporal,
network, Enum, Literal, and other supported key types.

### Design

- The server derives a non-stateful mapping-key descriptor from the mapping's
  key annotation and active registry. It is serialized with the mapping node but
  never inserted into tree state or snapshot history.
- The SPA opens a draft key editor before `add_entry` is sent.
- Finite key spaces use a selector and disable choices that already exist.
- Text-parsed key types use the same wire coercion rules as existing key rename.
- Add is disabled until the draft key is locally complete; the server remains
  authoritative and can still reject it.

## Workstream E: Session and File Correctness

### TUI outcome

The CLI calls the renderer-level `run_app()` function and then evaluates its
`EditOutcome`, matching console and Web. A real headless TUI test must exercise
cancel rather than mocking `StudioApp.run()` to return an outcome it never
returns in production.

### Atomic file metadata

All writers use one shared atomic-write helper.

- Existing files retain their permission bits when the temporary file replaces
  them.
- New files deliberately use owner-only permissions (`0600`) because configs and
  drafts may contain secrets.
- Payload creation and validation still happen before temporary file creation.
- Failure cleanup and same-directory `os.replace` remain unchanged.

Ownership preservation is not promised because changing ownership may require
privileges the editing process does not have; this limitation is documented.

### Embedded session lifetime

- Record creation and activity with a monotonic clock.
- Idle sweep uses the last heartbeat when present and creation time otherwise,
  so sessions that are created but never opened are reclaimed.
- The browser sends an immediate heartbeat when it becomes visible again and
  exposes a connection warning after two consecutive failures.
- Increase the standalone default timeout from 30 seconds to 300 seconds while
  keeping it configurable.
- An expired session keeps the existing `cancelled` outcome for compatibility,
  but API conflicts identify the reason as expiration.

## Workstream F: Web Embedding and Secret Safety

### CSRF and host authentication

- Each `StudioServer` creates a cryptographically random CSRF token.
- The token is injected into the runtime configuration and sent by the bundled
  SPA in `X-Pydantic-Studio-CSRF` for state-changing API requests.
- The server compares tokens in constant time. Missing or invalid tokens return
  `403` before session state is inspected or mutated.
- `csrf_protection=False` restores the legacy direct-API behavior during
  migration.
- Add an optional ASGI-neutral request guard callable. It runs for the SPA shell
  and API routes, may be synchronous or asynchronous, and can reject by raising
  an HTTP exception. Host middleware remains supported.
- Document that a session URL is not a substitute for user authentication.

### Secret wire representation

- The tree retains plaintext secret values because it must be able to save a
  valid config, but `tree_to_json` hides them by default.
- A hidden Secret node exposes `has_value`, a null wire `value`, and no plaintext
  default.
- The SPA renders an empty password input with a "configured" placeholder. No
  edit means no mutation, so the server-side value is preserved.
- Clearing an existing secret is an explicit action distinct from leaving it
  unchanged.
- `reveal_secrets=True` restores the prior payload for migration and debugging.
- Draft-at-rest behavior remains unchanged in this cycle and receives a
  prominent warning in security, draft, and embedding documentation.

## Workstream G: Release and CI Guarantees

1. Track the universal `uv.lock` file and remove its ignore rule.
2. Use `uv sync --locked` in normal CI and publishing. Add a meta-test that
   verifies a tracked lockfile and the actual locked flags.
3. Add a Python 3.11 lowest-direct dependency lane, separate from the locked
   primary gate.
4. Add Dependabot's `uv` ecosystem and make its meta-test assert required
   entries rather than the exact entire configuration.
5. Match any `actions/checkout@...` reference in the credentials test, assert
   the expected checkout count, and then require `persist-credentials: false`.
6. Let registry publish jobs fail normally. The aggregate job uses
   `needs.<job>.result` with `always()`, so failed-job reruns include the failed
   publisher and the aggregate result.
7. Pin external Actions to verified full commit SHAs, retaining version comments
   for maintainability.
8. Derive release examples and documentation assertions from the project
   version instead of hard-coding `0.4.0`.

## Test Strategy and Commit Boundaries

Every task follows a strict red-green-refactor cycle:

1. Add the smallest regression test that reproduces one defect.
2. Run it and record the expected failure.
3. Make the minimum production change.
4. Run the focused test and adjacent subsystem tests.
5. Run formatting/static checks relevant to changed files.
6. Commit the verified task with a scoped Conventional Commit subject.

Browser concurrency and mapping behavior require Playwright regressions. Pure
state coordination may additionally receive Vitest tests when extracting the
shared coordinator. Python mutation tests assert both unchanged value and
unchanged snapshots on failure. Writer tests assert output bytes and file mode.
Workflow tests parse YAML semantically and must first prove that the expected
step or action exists before checking its configuration.

After each workstream, run the default Python suite. Before completion, run:

- `uv run pytest -q`
- `uv run python -m pytest tests/e2e -p playwright -o "addopts=-ra"`
- `uv run ruff check`
- `uv run pyright src/pydantic_studio`
- `uv run mkdocs build --strict`
- `pnpm build` in `frontend/`, followed by the committed bundle diff check
- `uv build`, `twine check`, and wheel/sdist install smoke tests
- `git diff --check`

## Scale Baseline

Add a non-gating benchmark script or marked benchmark for 100, 1,000, and 5,000
fields. Record mutation, full Web payload, preview, and snapshot-memory costs.
The benchmark documents the current full-tree behavior but does not trigger a
protocol rewrite in this cycle.

## Completion Criteria

The hardening cycle is complete when:

- every confirmed defect has a regression that failed before its fix;
- no rejected mutation changes tree state or history;
- no supported writer silently changes effective values;
- Save cannot overtake earlier browser mutations;
- bundled Web clients work with the hardened defaults;
- compatibility switches and migration guidance are documented;
- release gates exercise the conditions their names claim to protect;
- all project verification commands pass from a clean worktree.
