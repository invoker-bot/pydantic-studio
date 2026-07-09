# Web Security Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development to implement this plan task-by-task.
> Every production change follows superpowers:test-driven-development.

**Goal:** Protect embedded Web state changes with CSRF and host-authentication
hooks, and stop returning existing secret values to the browser by default.

**Architecture:** Centralize request authorization at the route boundary before
body parsing or state inspection. Keep plaintext secrets in the authoritative
server tree but transform only real Secret nodes at serialization time. Preserve
legacy behavior behind independent, documented migration switches.

**Tech Stack:** FastAPI/Starlette ASGI, Python `secrets`, React 19, TypeScript,
Playwright, pytest, MkDocs

## Global Constraints

- Complete Web sessions Task 5 first so public timeout defaults are already
  `300.0` seconds.
- If Web sessions Task 1 has centralized transports, add CSRF headers at those
  lowest transport helpers; do not reintroduce component-level fetches.
- Request guards run before CSRF checks. CSRF checks run before request-body,
  session-state, or heartbeat access.
- Missing and invalid tokens share status 403 and detail
  `missing or invalid CSRF token`.
- `csrf_protection=False` and `reveal_secrets=True` are independent migration
  switches retained for at least one published minor release.
- A session URL and CSRF token are not user authentication.
- Secret-shaped user data inside `AnyValueNode` must never be rewritten.
- Draft and snapshot at-rest behavior remains plaintext and must be documented.
- Rebuild and commit the production SPA bundle with frontend changes.
- Run shell commands through `rtk`; do not stage `.codex/config.toml`.

---

### Task 1: Add per-session CSRF and an ASGI request guard

**Files:**
- Create: `src/pydantic_studio/renderers/html/security.py`
- Modify: `src/pydantic_studio/renderers/html/server.py`
- Modify: `src/pydantic_studio/renderers/html/routes.py`
- Modify: `src/pydantic_studio/renderers/html/embed.py`
- Modify: `frontend/src/api/base.ts`
- Modify: `frontend/src/api/mutations.ts`
- Modify: `frontend/src/api/submit.ts`
- Modify: `frontend/src/api/heartbeat.ts`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`
- Create: `tests/html_helpers.py`
- Modify: `tests/unit/test_html_api_routes.py`
- Modify: `tests/unit/test_html_server.py`
- Modify: `tests/unit/test_html_embedding.py`
- Modify: `tests/unit/test_html_embed_manager.py`
- Create: `tests/e2e/test_web_security.py`
- Create: `docs/site/security.md`
- Modify: `docs/site/embedding.md`
- Modify: `mkdocs.yml`

**Interfaces:**
- `RequestGuard` accepts a Starlette `Request` and returns either null or an
  awaitable resolving to null.
- `authorize_request(request, *, request_guard, csrf_protection, csrf_token,
  require_csrf) -> None` is async.
- `StudioServer` gains keyword-only `csrf_protection: bool = True` and
  `request_guard: RequestGuard | None = None`, plus read-only `csrf_token`.
- Propagate both options through `mount_html_app`, `run_html_app`,
  `StudioEmbedManager`, and `mount_embed_app`.
- Runtime config gains `csrfToken`; frontend `csrfHeaders()` returns
  `X-Pydantic-Studio-CSRF` when configured.

- [ ] **Step 1: Add route, propagation, and browser RED tests**

Cover all of the following with named focused tests:

- index injects a unique token and embedded sessions receive distinct tokens;
- mutation, submit, cancel, and heartbeat require the header;
- invalid CSRF is rejected before body/session inspection and leaves tree,
  outcome, snapshots, and heartbeat unchanged;
- token comparison calls `secrets.compare_digest`;
- `csrf_protection=False` preserves direct legacy API calls;
- synchronous guards run for shell and API routes;
- asynchronous guards can raise `HTTPException` before mutation;
- mount and embed helpers propagate both security options;
- the bundled SPA sends the same runtime token on mutation, submit, cancel, and
  heartbeat.

- [ ] **Step 2: Confirm RED**

```bash
rtk uv run pytest -q \
  tests/unit/test_html_server.py::test_index_injects_unique_csrf_token_into_runtime_config \
  tests/unit/test_html_api_routes.py::test_state_changing_routes_require_csrf_token \
  tests/unit/test_html_api_routes.py::test_async_request_guard_can_reject_before_mutation
rtk uv run python -m pytest \
  tests/e2e/test_web_security.py::test_spa_sends_one_runtime_csrf_token_for_state_changes \
  -p playwright -o "addopts=-ra"
```

Expected: `StudioServer` rejects the new keywords, runtime config lacks a token,
and existing requests succeed without the header.

- [ ] **Step 3: Implement authorization before state access**

Always create a token with `secrets.token_urlsafe(32)`, even when protection is
disabled, so the SPA has one startup protocol. `authorize_request` invokes the
guard, awaits it when needed, and then performs constant-time token comparison
when required.

Invoke guard-only authorization for `/` and `GET /api/tree`. Invoke guard plus
CSRF for `POST /api/mutations`, `POST /api/submit`, `POST /api/cancel`, and the
state-changing `GET /api/heartbeat`. Place calls before JSON parsing, terminal
checks, tree access, or timestamp updates. Let guard `HTTPException` propagate.

Add `csrfHeaders` to the lowest frontend fetch helpers. Extend the runtime
window type with `csrfToken`.

- [ ] **Step 4: Migrate positive TestClient use**

In `tests/html_helpers.py`, define the header constant, `csrf_headers(server)`,
and `studio_test_client(server, *, app=None, **kwargs)` that creates a
`TestClient` with the server token. Migrate positive route tests to the helper;
keep missing/invalid-token tests on raw clients. For the embed manager, attach
the matching session token per request rather than a global client header.

- [ ] **Step 5: Document the boundary**

Document synchronous/asynchronous guard examples, host authentication, direct
API token use, distinct embed tokens, and the migration switch. State that CSRF
is browser request protection rather than bearer authentication, and disabling
CSRF does not disable the request guard.

- [ ] **Step 6: Verify and commit**

```bash
rtk uv run pytest -q tests/unit/test_html_server.py \
  tests/unit/test_html_api_routes.py tests/unit/test_html_embedding.py \
  tests/unit/test_html_embed_manager.py tests/unit/test_html_static_bundle.py
rtk pnpm -C frontend build
rtk uv run python -m pytest tests/e2e/test_web_security.py \
  tests/e2e/test_save_cancel.py tests/e2e/test_spa_edit_flow.py \
  -p playwright -o "addopts=-ra"
rtk uv run ruff check src/pydantic_studio/renderers/html tests/html_helpers.py \
  tests/unit/test_html_api_routes.py tests/unit/test_html_server.py \
  tests/unit/test_html_embedding.py tests/unit/test_html_embed_manager.py
rtk uv run pyright src/pydantic_studio
rtk uv run mkdocs build --strict
rtk git diff --check
rtk git add src/pydantic_studio/renderers/html frontend/src tests/html_helpers.py \
  tests/unit tests/e2e/test_web_security.py docs/site mkdocs.yml
rtk git commit -m "feat(web): harden embedded requests with CSRF guards"
```

### Task 2: Hide secret wire values and require explicit clear

**Files:**
- Modify: `src/pydantic_studio/renderers/html/serialize.py`
- Modify: `src/pydantic_studio/renderers/html/routes.py`
- Modify: `src/pydantic_studio/renderers/html/server.py`
- Modify: `src/pydantic_studio/renderers/html/embed.py`
- Modify: `frontend/src/api/schemas.ts`
- Modify: `frontend/src/components/form/fields/SecretField.tsx`
- Rebuild: `src/pydantic_studio/renderers/html/static/dist/`
- Modify: `tests/unit/test_html_serialize.py`
- Modify: `tests/unit/test_html_api_routes.py`
- Modify: `tests/unit/test_html_embedding.py`
- Modify: `tests/unit/test_html_embed_manager.py`
- Modify: `tests/unit/test_html_static_bundle.py`
- Modify: `tests/e2e/test_special_fields.py`
- Create: `docs/site/drafts.md`
- Modify: `docs/site/security.md`
- Modify: `docs/site/embedding.md`
- Modify: `docs/site/architecture.md`
- Modify: `docs/site/tutorial.md`
- Modify: `mkdocs.yml`
- Modify after live collection: `README.md`
- Modify after live collection: `CLAUDE.md`

**Interfaces:**
- `tree_to_json(tree, *, reveal_secrets: bool = False) -> dict[str, Any]`
- Add independent keyword-only `reveal_secrets: bool = False` to server, mount,
  run, embed-manager, and embed-mount APIs.
- Hidden Secret wire nodes have null `value`, null `default`, and boolean
  `has_value`. Legacy reveal mode retains old plaintext fields and omits
  `has_value`.

- [ ] **Step 1: Add serializer and API RED tests**

Test default redaction for values and defaults, nested group/sequence/mapping/
union secrets, preservation of secret-shaped Any data, and exact legacy shape
under `reveal_secrets=True`. Assert `/api/tree` and mutation responses contain
no existing secret in nodes, defaults, or preview. Test mount/embed propagation
and all four CSRF/reveal switch combinations.

- [ ] **Step 2: Confirm serializer RED**

```bash
rtk uv run pytest -q \
  tests/unit/test_html_serialize.py::test_tree_to_json_redacts_secret_values_and_defaults_by_default \
  tests/unit/test_html_serialize.py::test_tree_to_json_reveal_secrets_restores_legacy_secret_shape \
  tests/unit/test_html_api_routes.py::test_api_tree_and_mutation_responses_never_expose_existing_secrets
```

Expected: plaintext SecretStr and SecretBytes hex are present, and the new
keyword is rejected.

- [ ] **Step 3: Redact only real Secret nodes**

After the tree model dump, traverse runtime nodes and wire nodes in parallel
through group fields, sequence items, both sides of mapping entries, and the
selected union child. For a real Secret node, replace value/default with null
and set `has_value = bool(original_value)`. Do not recurse generically into
arbitrary payload dictionaries. In reveal mode, skip this transformation and
do not add `has_value`. Pass the server flag from `_tree_payload`.

- [ ] **Step 4: Add hidden and legacy frontend behavior**

Allow optional `has_value` in the strict Secret schema and derive compatibility
as `node.has_value ?? node.value !== null`. In hidden mode render an empty
password input and `configured` placeholder when a value exists. A no-op blur
must send no mutation. A replacement sends one mutation, then returns to empty
configured state. Add an explicit button with aria-label `clear <field>` that
sends an empty string; existing bytes coercion produces empty bytes. On failed
clear or replacement, preserve configured state and show the error. In legacy
reveal mode, retain plaintext initialization.

- [ ] **Step 5: Add browser RED tests, then make them GREEN**

Rename existing secret edit coverage to assert that replacement remains
redacted. Update transport rollback to expect an empty input and configured
placeholder. Add no-op preservation, explicit-clear/`has_value=false`, and
replacement-without-plaintext tests.

```bash
rtk uv run python -m pytest \
  tests/e2e/test_special_fields.py::test_secret_noop_blur_preserves_server_value \
  tests/e2e/test_special_fields.py::test_secret_clear_is_explicit_and_updates_has_value \
  -p playwright -o "addopts=-ra"
```

Expected before frontend implementation: the old secret is rendered in the
input and no explicit Clear control exists.

- [ ] **Step 6: Document residual at-rest risk and migration**

Document that server tree/session memory, snapshots, and draft JSON retain
plaintext secrets; preview and browser payloads are masked by default. Add a
prominent draft-storage warning, trusted-local-storage guidance, two independent
migration switches, and links from architecture and tutorial pages. Add
Security and Drafts to MkDocs navigation.

- [ ] **Step 7: Run Workstream F gates and update live counts**

```bash
rtk pnpm -C frontend build
rtk uv run pytest -q tests/unit/test_html_serialize.py \
  tests/unit/test_html_api_routes.py tests/unit/test_html_embedding.py \
  tests/unit/test_html_embed_manager.py tests/unit/test_html_static_bundle.py \
  tests/unit/test_html_render.py
rtk uv run python -m pytest tests/e2e/test_special_fields.py \
  tests/e2e/test_web_security.py tests/e2e/test_save_cancel.py \
  -p playwright -o "addopts=-ra"
rtk uv run python -m pytest --collect-only -q
rtk uv run python -m pytest tests/e2e -p playwright \
  -o "addopts=-ra" --collect-only -q
```

Use only those live collection results when updating README and CLAUDE counts.

- [ ] **Step 8: Full verification and commit**

```bash
rtk uv run pytest -q
rtk uv run python -m pytest tests/e2e -p playwright -o "addopts=-ra"
rtk uv run ruff check
rtk uv run pyright src/pydantic_studio
rtk uv run mkdocs build --strict
rtk pnpm -C frontend build
rtk git diff --check
rtk git add src/pydantic_studio/renderers/html frontend/src tests docs/site \
  mkdocs.yml README.md CLAUDE.md
rtk git commit -m "fix(web): redact secrets from browser payloads"
```

