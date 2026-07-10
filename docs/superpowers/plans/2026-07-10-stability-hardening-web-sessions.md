# Web Session Stability Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development to implement this plan task-by-task.
> Every production change follows superpowers:test-driven-development.

**Goal:** Make browser operations ordered and truthful, support typed mapping-key
creation, and reclaim abandoned Web sessions without breaking existing outcomes.

**Architecture:** Put every browser tree-changing operation behind one shared
FIFO coordinator. Derive mapping-key descriptors from the runtime tree registry
without mutating tree state. Use monotonic creation/activity timestamps for
session expiry and a visibility-aware heartbeat hook for recovery feedback.

**Tech Stack:** React 19, TanStack Query, TypeScript, FastAPI, Pydantic v2,
Playwright, pytest

## Global Constraints

- Save must never overtake a previously submitted browser mutation.
- A rejected queued mutation must prevent a queued Save from reporting success.
- Cancel waits for earlier operations but remains available after a mutation
  rejection.
- Mapping-key descriptors never enter `entries`, snapshots, or drafts.
- Unsupported mapping-key descriptors are represented as
  `key_descriptor: null` plus a human-readable `key_descriptor_error`; Web
  tree loading and existing entry traversal must remain available.
- Mapping descriptor construction must use `FormTree.registry` from core Task 2;
  it must not call `default_registry()`.
- Session clocks use `time.monotonic()` only; expired outcomes remain
  `cancelled` for compatibility.
- Rebuild and commit the production SPA bundle with every frontend task.
- Run shell commands through `rtk`; do not stage `.codex/config.toml`.
- Commit every task separately with its tests.

---

### Task 1: Serialize every browser tree operation

**Files:**
- Create: `frontend/src/api/operationCoordinator.tsx`
- Modify: `frontend/src/main.tsx`
- Modify: `frontend/src/api/mutations.ts`
- Modify: `frontend/src/api/submit.ts`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/components/form/fields/SequenceField.tsx`
- Modify: `frontend/src/components/form/fields/MappingField.tsx`
- Modify: `frontend/src/components/form/fields/GroupField.tsx`
- Modify: `frontend/src/components/form/fields/UnionField.tsx`
- Modify: `frontend/src/components/form/VariantSelector.tsx`
- Modify: `tests/e2e/test_spa_edit_flow.py`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`

**Interfaces:**
- `OperationCoordinatorProvider({children}) -> ReactElement`
- `useOperationCoordinator()` returns `enqueueMutation`, `enqueueSubmit`, and
  `enqueueTerminal`, each accepting a promise-producing operation.
- `useOperationPending() -> boolean`

- [ ] **Step 1: Add the operation-order regression**

Add `test_structural_mutations_execute_in_submission_order`. Wrap the ASGI app
so the first `/api/mutations` request waits 200 ms while the second does not.
Trigger two `add tags item` clicks inside one browser JavaScript callback and
record request ordinals immediately before forwarding them to `StudioServer`.
Assert the observed order is `[1, 2]`.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run python -m pytest tests/e2e/test_spa_edit_flow.py \
  -p playwright -o "addopts=-ra" \
  -k structural_mutations_execute_in_submission_order
```

Expected: FAIL with `[2, 1]` because independent fetches reach the server in
completion order.

- [ ] **Step 3: Implement the FIFO coordinator**

Maintain a resolved `tail` promise. For every operation, derive
`result = tail.then(operation)` and replace the tail with a promise that settles
successfully after either result branch. Increment a shared pending counter at
enqueue time, decrement in `finally`, and expose it through
`useSyncExternalStore`.

`enqueueMutation` records the most recent unacknowledged mutation rejection;
the next successful mutation clears it. `enqueueSubmit` waits for the tail and,
if a rejection remains, consumes that rejection and rejects without calling
`/api/submit`. `enqueueTerminal` waits for the tail but ignores recorded
mutation failure so Cancel remains usable.

Wrap the app in `OperationCoordinatorProvider`. Route `useApplyMutation`,
`useSubmitTree`, and `useCancelEdit` through the three coordinator methods.
Use `useOperationPending()` for App actions, history, and every structural
control instead of hook-local pending state.

- [ ] **Step 4: Build and verify adjacent browser flows**

```bash
rtk pnpm -C frontend build
rtk uv run python -m pytest \
  tests/e2e/test_spa_edit_flow.py \
  tests/e2e/test_sequence_field.py \
  tests/e2e/test_mapping_field.py \
  tests/e2e/test_variant_selector.py \
  -p playwright -o "addopts=-ra"
rtk uv run pytest -q tests/unit/test_html_static_bundle.py
rtk uv run ruff check
rtk git diff --check
```

- [ ] **Step 5: Commit**

```bash
rtk git add frontend/src src/pydantic_studio/renderers/html/static/dist \
  tests/e2e/test_spa_edit_flow.py
rtk git commit -m "fix(web): serialize tree-changing operations"
```

### Task 2: Flush focused edits before terminal actions

**Files:**
- Modify: `frontend/src/App.tsx`
- Modify: `tests/e2e/test_save_cancel.py`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`

- [ ] **Step 1: Add delayed Save regressions**

Add `test_save_waits_for_delayed_focused_field_mutation`: delay mutations, fill
the focused name input without explicitly blurring, click Save, wait for Saved,
and assert the server tree contains `saved-after-delay`.

Add `test_rejected_delayed_mutation_blocks_queued_save`: use a constrained
string, delay its invalid mutation, click Save immediately, and assert the page
does not show Saved, `server.session.submitted` is false, and both the field
error and `data-testid="action-error"` are visible.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run python -m pytest tests/e2e/test_save_cancel.py \
  -p playwright -o "addopts=-ra" \
  -k "save_waits_for_delayed_focused_field_mutation or rejected_delayed_mutation_blocks_queued_save"
```

Expected: Save submits the old valid tree before the blur mutation completes.

- [ ] **Step 3: Flush before enqueuing Save**

Add `flushFocusedEditor()` that blurs `document.activeElement` when it is an
`HTMLElement`. `handleSave` must call it before clearing errors and calling
`submit.mutate`.

Handle primary pointer activation in `onPointerDown`: prevent the native focus
transition and call the action. Handle keyboard/programmatic activation from
`onClick` only when `event.detail === 0`. Apply the same wrapper to Save,
Cancel, Undo, and Redo so a synchronous blur cannot set global pending and drop
the original action.

- [ ] **Step 4: Build, verify, and commit**

```bash
rtk pnpm -C frontend build
rtk uv run python -m pytest \
  tests/e2e/test_save_cancel.py \
  tests/e2e/test_spa_edit_flow.py \
  tests/e2e/test_required_missing_web.py \
  -p playwright -o "addopts=-ra"
rtk uv run pytest -q tests/unit/test_html_static_bundle.py
rtk git diff --check
rtk git add frontend/src/App.tsx src/pydantic_studio/renderers/html/static/dist \
  tests/e2e/test_save_cancel.py
rtk git commit -m "fix(web): flush pending edits before save"
```

### Task 3: Serialize non-stateful mapping-key descriptors

**Dependency:** Complete core plan Task 2 first. This task consumes the
read-only `FormTree.registry -> Registry` interface.

**Files:**
- Modify: `src/pydantic_studio/renderers/html/serialize.py`
- Modify: `frontend/src/api/schemas.ts`
- Modify: `tests/unit/test_html_serialize.py`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`

- [ ] **Step 1: Add descriptor RED tests**

Add `test_tree_to_json_includes_non_stateful_mapping_key_descriptor` for an
empty `dict[UUID, str]`. Assert `entries == []`, descriptor kind is `uuid`, and
snapshots remain empty. Add `test_mapping_key_descriptor_uses_tree_registry`
with a custom UUID builder whose output has a unique pattern; reset the global
registry after tree construction and assert the descriptor retains that marker.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest -q \
  tests/unit/test_html_serialize.py::test_tree_to_json_includes_non_stateful_mapping_key_descriptor \
  tests/unit/test_html_serialize.py::test_mapping_key_descriptor_uses_tree_registry
```

Expected: the first payload has no `key_descriptor`; the second cannot preserve
the tree-local builder through a default-registry lookup.

- [ ] **Step 3: Build and attach the descriptor**

For each runtime `MappingNode`, resolve `key_annotation`, build one key node via
`tree.registry.find(key_type)` and `field_info_from_annotation(key_type)`, set
its name to `key`, and dump it beside `entries` as `key_descriptor`. If
annotation resolution, field-info construction, registry lookup, or builder
construction raises `NoBuilderError`, `TypeError`, or `ValueError`, emit
`key_descriptor: null` and the exception text as `key_descriptor_error`
instead of failing the tree response. Supported mappings emit a descriptor and
`key_descriptor_error: null`.

Traverse runtime nodes and wire dictionaries in parallel through group fields,
sequence items, mapping entry pairs, and the selected union child. Sanitize the
descriptor with the existing internal-field removal, unsafe-integer conversion,
and non-finite conversion helpers. Add
`key_descriptor: FormNodeData | null` and
`key_descriptor_error: string | null` to the strict TypeScript mapping schema.
Disable key creation and rename controls, and associate the displayed error
with them, when the descriptor is unavailable. Do not mutate the runtime
`MappingNode`.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest -q tests/unit/test_html_serialize.py tests/unit/test_html_api_routes.py
rtk pnpm -C frontend build
rtk uv run pytest -q tests/unit/test_html_static_bundle.py tests/unit/test_html_server.py
rtk uv run ruff check src/pydantic_studio/renderers/html/serialize.py \
  tests/unit/test_html_serialize.py
rtk uv run pyright src/pydantic_studio
rtk git diff --check
rtk git add src/pydantic_studio/renderers/html frontend/src/api/schemas.ts \
  tests/unit/test_html_serialize.py
rtk git commit -m "feat(web): describe mapping key editors"
```

### Task 4: Draft typed mapping keys before insertion

**Files:**
- Create: `frontend/src/components/form/fields/MappingKeyDraftEditor.tsx`
- Modify: `frontend/src/components/form/fields/MappingField.tsx`
- Modify: `frontend/src/api/mutations.ts`
- Modify: `src/pydantic_studio/renderers/html/serialize.py`
- Modify: `tests/unit/test_html_serialize.py`
- Modify: `tests/e2e/test_mapping_field.py`
- Modify: `tests/e2e/test_any_field.py`
- Modify: `tests/e2e/test_container_constraints.py`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`

**Interfaces:**
- `MappingKeyDraft` is null or an object with `value: unknown` and optional
  `choiceIndex: number`.
- `MappingKeyDraftEditor` receives a nullable descriptor, existing key nodes, draft,
  `onChange`, and disabled state.
- `add_entry.key` and `rename_key.new_key` become unknown wire values and gain
  optional `key_choice_index` and `new_key_choice_index` respectively.

- [ ] **Step 1: Add literal and browser RED tests**

Add `test_dispatch_add_entry_decodes_literal_key_choice_index` with an unsafe
integer Literal key. Add E2E tests proving opening Add does not mutate before
confirmation, UUID/date/network keys can be created, and existing Enum/Literal
choices are disabled. Update existing mapping, Any, and constraint tests to
open the draft, supply a key, and explicitly confirm.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest -q \
  tests/unit/test_html_serialize.py::test_dispatch_add_entry_decodes_literal_key_choice_index
rtk uv run python -m pytest tests/e2e/test_mapping_field.py \
  -p playwright -o "addopts=-ra" \
  -k "draft_does_not_mutate or supports_uuid_date_and_network or finite_selector"
```

Expected: Add immediately invents `key0`, no draft editor exists, and unsafe
Literal keys lose identity or are rejected.

- [ ] **Step 3: Implement the draft flow**

Extract a node-based Literal choice-index decoder and apply it before existing
mapping-key wire coercion for add and rename operations.

Make Add open a local panel without sending a mutation. Use selectors for
Enum, Literal, and bool, disabling already-used finite choices. Use
descriptor-kind inputs for UUID, temporal, network, email, URL, path, and
numeric types. Parse sequence/tuple keys from JSON and enable confirmation only
for an array. Confirmation has aria-label `confirm add <mapping name> entry`.
Disable it for incomplete, pending, read-only, or max-length states. Close and
clear after success; retain draft and error after failure. Remove
`nextDefaultKey`.

If `key_descriptor` is null, do not open a draft or send add/rename mutations;
keep the controls disabled and render `key_descriptor_error` as their
associated explanation.

- [ ] **Step 4: Verify and commit**

```bash
rtk pnpm -C frontend build
rtk uv run pytest -q tests/unit/test_html_serialize.py tests/unit/test_html_api_routes.py
rtk uv run python -m pytest \
  tests/e2e/test_mapping_field.py tests/e2e/test_any_field.py \
  tests/e2e/test_container_constraints.py \
  -p playwright -o "addopts=-ra"
rtk uv run pytest -q tests/unit/test_html_static_bundle.py
rtk uv run ruff check
rtk uv run pyright src/pydantic_studio
rtk git diff --check
rtk git add frontend/src src/pydantic_studio/renderers/html \
  tests/unit/test_html_serialize.py tests/e2e
rtk git commit -m "fix(web): draft typed mapping keys before insertion"
```

### Task 5: Expire never-opened sessions from monotonic creation time

**Files:**
- Modify: `src/pydantic_studio/renderers/html/server.py`
- Modify: `src/pydantic_studio/renderers/html/routes.py`
- Modify: `src/pydantic_studio/renderers/html/embed.py`
- Modify: `tests/unit/test_html_server.py`
- Modify: `tests/unit/test_html_embed_manager.py`
- Modify: `tests/unit/test_html_api_routes.py`
- Modify: `README.md`
- Modify: `docs/site/architecture.md`

**Interfaces:**
- `StudioServer.created_at_ts: float`
- `StudioServer.last_heartbeat_ts: float | None`
- `StudioServer.expired: bool`
- `record_heartbeat() -> None`; `expire() -> None`
- Standalone heartbeat timeout default is `300.0` seconds in `StudioServer`,
  `mount_html_app`, and `run_html_app`.

- [ ] **Step 1: Add lifecycle RED tests**

Add tests for never-opened creation TTL, reclaimed outcome staying cancelled,
all state-changing routes reporting expiration, monotonic heartbeat recording,
and the five-minute default. Backdate timestamp attributes directly; do not
sleep.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest -q \
  tests/unit/test_html_embed_manager.py::test_idle_ttl_sweep_expires_never_opened_session_from_creation_time \
  tests/unit/test_html_embed_manager.py::test_idle_ttl_sweep_marks_reclaimed_session_cancelled \
  tests/unit/test_html_api_routes.py::test_expired_server_state_changing_routes_report_expiration \
  tests/unit/test_html_server.py::test_heartbeat_records_monotonic_activity_timestamp \
  tests/unit/test_html_server.py::test_default_heartbeat_timeout_is_five_minutes
```

Expected: never-opened sessions are skipped, wall-clock timestamps are used,
and the default is 30 seconds.

- [ ] **Step 3: Implement monotonic expiry**

Initialize creation time from `time.monotonic`, heartbeat to null, and expired
to false. `record_heartbeat` stores a monotonic value. `expire` sets the flag
then cancels the session. Sweep against last heartbeat when present, otherwise
creation time; expire before removing the mount. Terminal detail prioritizes
`session expired`. Mutation, submit, cancel, and heartbeat endpoints return 409
with that detail when expired, while `EditOutcome` remains cancelled.

- [ ] **Step 4: Verify and commit**

```bash
rtk uv run pytest -q tests/unit/test_html_server.py \
  tests/unit/test_html_embed_manager.py tests/unit/test_html_api_routes.py \
  tests/unit/test_html_embedding.py
rtk uv run ruff check src/pydantic_studio/renderers/html tests/unit/test_html_server.py \
  tests/unit/test_html_embed_manager.py tests/unit/test_html_api_routes.py
rtk uv run pyright src/pydantic_studio
rtk uv run mkdocs build --strict
rtk git diff --check
rtk git add src/pydantic_studio/renderers/html tests/unit README.md docs/site/architecture.md
rtk git commit -m "fix(web): expire unopened embedded sessions"
```

### Task 6: Warn and recover on heartbeat failures

**Files:**
- Create: `frontend/src/api/heartbeat.ts`
- Modify: `frontend/src/App.tsx`
- Create: `tests/e2e/test_heartbeat.py`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`

**Interfaces:**
- `sendHeartbeat() -> Promise<void>` rejects non-2xx responses.
- `useHeartbeat(enabled)` returns `consecutiveFailures` and `disconnected`.

- [ ] **Step 1: Add the visibility recovery RED test**

Route heartbeat to two 503 responses, assert the connection warning appears,
then let requests continue and dispatch `visibilitychange` while visible.
Assert a heartbeat is sent immediately, returns 200, and clears the warning.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run python -m pytest tests/e2e/test_heartbeat.py \
  -p playwright -o "addopts=-ra"
```

Expected: failures are swallowed, no visibility listener exists, and no warning
is rendered.

- [ ] **Step 3: Implement the hook and warning**

Send immediately on mount, every ten seconds, and whenever a visible document
receives `visibilitychange`. Allow at most one in-flight heartbeat. Reset the
failure count on success; mark disconnected after two consecutive failures.
Remove timers/listeners when disabled and enable only while App status is
editing. Render a role-alert `data-testid="connection-warning"` with text
`Connection lost. Reconnecting… Unsaved changes may not reach the server.`

- [ ] **Step 4: Verify and commit**

```bash
rtk pnpm -C frontend build
rtk uv run python -m pytest tests/e2e/test_heartbeat.py \
  tests/e2e/test_save_cancel.py -p playwright -o "addopts=-ra"
rtk uv run pytest -q tests/unit/test_html_api_routes.py \
  tests/unit/test_html_server.py tests/unit/test_html_static_bundle.py
rtk uv run ruff check
rtk git diff --check
rtk git add frontend/src src/pydantic_studio/renderers/html/static/dist \
  tests/e2e/test_heartbeat.py
rtk git commit -m "fix(web): recover heartbeat after tab visibility changes"
```
