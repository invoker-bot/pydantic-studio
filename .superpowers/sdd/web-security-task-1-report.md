# Web Security Task 1 Report

## Outcome

Fixed the missing host authorization hook and missing per-session CSRF boundary
for the HTML shell/API and embedded sessions.

## Vulnerable path and invariant

- Vulnerable source: cross-site or otherwise unauthenticated requests reaching
  the mounted HTML renderer.
- State-changing sinks: `POST /api/mutations`, `POST /api/submit`,
  `POST /api/cancel`, and state-changing `GET /api/heartbeat`.
- Prior behavior: the shell/API had no host request guard and the four sinks
  accepted requests without a session token.
- Enforced invariant: the host request guard runs first; CSRF validation runs
  second; only then may a handler inspect the body, session outcome, tree, or
  heartbeat timestamp. Missing and invalid tokens both return exactly
  `403 {"detail": "missing or invalid CSRF token"}`.

## Compatibility contract

- The bundled SPA and direct API callers using the per-server token continue
  to work.
- `csrf_protection=False` is an explicit migration mode for legacy direct API
  callers. It still generates a token and never disables `request_guard`.
- CSRF is browser request protection, not identity authentication. Hosted
  applications must supply a synchronous or asynchronous host guard.
- Each `StudioServer`, including every `StudioEmbedManager` session, has a
  distinct token.
- The Vite contributor backend explicitly opts into the local legacy mode
  because Vite owns its index and cannot receive server-injected runtime
  configuration. The general server and mounted APIs remain protected by
  default.

## RED evidence

Before production changes:

```text
rtk uv run pytest -q \
  tests/unit/test_html_server.py::test_index_injects_unique_csrf_token_into_runtime_config \
  tests/unit/test_html_api_routes.py::test_state_changing_routes_require_csrf_token \
  tests/unit/test_html_api_routes.py::test_async_request_guard_can_reject_before_mutation
```

Result: 3 failed as intended. Runtime config lacked `csrfToken`, unprotected
state-changing requests returned 200, and `StudioServer` rejected the new
`request_guard` keyword.

```text
rtk uv run python -m pytest \
  tests/e2e/test_web_security.py::test_spa_sends_one_runtime_csrf_token_for_state_changes \
  -p playwright -o "addopts=-ra"
```

Result: 1 failed as intended because the browser runtime token was `None`.

The Vite compatibility regression also failed before its fix because
`frontend/scripts/dev-backend.py` did not pass `csrf_protection=False`.

## GREEN implementation and proof

- Added `security.py` with async `authorize_request`, sync/async guard support,
  and `secrets.compare_digest` token comparison.
- Added a read-only per-server token generated with `secrets.token_urlsafe(32)`
  even when CSRF protection is disabled.
- Applied guard-only authorization to the shell and tree endpoint, and guard +
  CSRF authorization to all four state-changing endpoints before state access.
- Propagated both security options through standalone, mount, and multi-session
  embed helpers.
- Added the runtime token and one lowest-level frontend header helper used by
  mutation, submit, cancel, and heartbeat transports; rebuilt the committed
  bundle.
- Migrated positive TestClient calls to `tests/html_helpers.py`; missing and
  invalid-token tests remain on raw clients, and embed calls attach the token
  for the matching session.

## Security closure, bypass review, and legitimate control

- Closure: missing/invalid requests to all four sinks return the exact 403 and
  leave tree serialization, snapshots, outcome, and heartbeat timestamp
  unchanged.
- Ordering: an async host guard raises its own 401 before mutation; invalid
  CSRF with malformed JSON still returns the CSRF 403 rather than parsing the
  body. Shell/tree run the host guard without requiring CSRF.
- Comparison: a focused test observes `secrets.compare_digest` receiving the
  supplied and server tokens.
- Bypass review: disabling CSRF allows legacy tokenless mutation but a guard
  rejection still blocks cancel; embedded sessions have distinct tokens and
  direct embed tests attach the per-session header.
- Legitimate control: the browser test observes one runtime token on mutation,
  submit, cancel, and heartbeat. Existing HTML route tests and the save/cancel
  and SPA edit flows remain green.

## Verification results

All commands used a 5-minute timeout ceiling.

- Focused HTML unit gate: `119 passed`.
- Focused browser gate: `18 passed`.
- Frontend: `rtk pnpm -C frontend build` passed.
- Ruff targeted gate: passed.
- Pyright production gate: `0 errors, 0 warnings`.
- MkDocs strict gate: passed.
- `git diff --check`: passed.
- Default suite: `1820 passed`.
- Explicit browser suite: `95 passed`.

One parallelized MkDocs attempt collided with another `uv run` while both
updated the editable install and exited before MkDocs started; the required
sequential MkDocs command was rerun and passed.

README and CLAUDE now report the verified aggregate: 1915 tests, comprising
1820 default and 95 browser tests.

## Remaining risk

- CSRF tokens are intentionally delivered to clients allowed to load the
  shell; they do not replace host authentication or authorization.
- `csrf_protection=False` remains available for migration and must not be used
  as a hosted security control. Its repository use is limited to the loopback
  Vite contributor helper and is documented as such.
