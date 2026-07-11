# Changelog

All notable user-facing changes are recorded here.

## 0.5.3 - Alpha

- Makes tree mutations, snapshots, and JSON/YAML/TOML writes atomic. Persistence
  now rejects tuple mapping keys only when their exact key identity and value
  cannot be recovered, while preserving reversible serializers, validators,
  excluded fields, and supported core-schema container wrappers.
- Hardens the React-backed web editor with ordered mutations, typed mapping-key
  drafts, heartbeat recovery, CSRF checks, and secret-redacted browser payloads.
- Makes releases reproducible and retryable with a tracked universal `uv.lock`,
  a Python 3.11 lowest-direct dependency lane, verified Action SHA pins,
  Dependabot coverage, and independent registry publisher failures.
- Corrects the supported dependency floors to Pydantic 2.12, Typer 0.19, and
  Textual 7.0, replacing version ranges that failed the real lowest-version
  suite.
- Adds a manual, non-gating 100/1,000/5,000-field scale baseline for mutation,
  browser payload, preview, and snapshot measurements.

## 0.5.2 - Alpha

- Fixes `FormTree.select_root_variant` running full model validation when the
  caller omits the `seed` argument entirely. The omitted-seed default silently
  became `seed={}`, an empty *dict*, which is indistinguishable from a
  caller-supplied empty seed and therefore forced full `model_validate` on the
  target variant. Any variant with a field that has no default (e.g. a
  required enum, or a "must enable at least one option" model validator)
  could never be switched to from the TUI's variant cycler or the console
  prompt, since both omit `seed` on every switch. Omitting `seed` now builds a
  default-valued skeleton without validation, matching the plain
  (non-variant) node build path; explicitly passing `seed=None` or `seed={}`
  is unchanged and is still validated (and still rejected where invalid).

## 0.5.1 - Alpha

- Migrates the frontend to React 19.2.7 (with `react-dom` and the React type
  packages). The production bundle is regenerated; there are no API changes.
- Fixes a rejected history action (undo/redo) being silently swallowed when a
  sibling history mutation succeeds in the same commit: the rejection now
  reliably keeps its `role="alert"` announcement. React 19's more aggressive
  update batching exposed the latent race.
- Hardens releases: the publish workflow now refuses any tag whose commit is
  not on `main`. Routine CI, tooling, and frontend dependency bumps are folded
  in.

## 0.5.0 - Alpha

- Adds `StudioEmbedManager` / `mount_embed_app`, a multi-session layer on top
  of the existing single-session embed foundation: a host mounts one ASGI
  app that manages many concurrent `EditSession`s under session-scoped
  `/s/<id>` routes, each carrying the full external base path.
- Embedded sessions never auto-cancel on heartbeat timeout (that watcher
  only runs in `run_html_app`); an idle-TTL sweep (`sweep_idle_sessions`,
  default 900s) reclaims abandoned sessions instead.
- Adds `reopen_session` so a host can clear a session's terminal outcome
  and let `/api/mutations` recover after a host-side business validation
  failure post-submit, without changing `EditSession.submit()`'s existing
  terminal-outcome behavior.
- Injects a `sessionId` into the embedded frontend's runtime config and
  posts `pydantic-studio:submitted` / `pydantic-studio:cancelled` messages
  to the parent window on save/cancel, so a hosting page can identify which
  embedded session just finished.

## 0.4.0 - Alpha

- Ships the Interactive editor for Pydantic models across console prompts,
  Textual TUI, and the React-backed local web app.
- Supports YAML round-trip editing with comments, plus TOML and JSON I/O.
- Adds root model variants, task-oriented submit/cancel sessions, parse-on-load
  symmetry for validator-backed fields, and embeddable renderer entry points.
- Hardens release readiness with Python 3.11-3.14 default tests, explicit
  Playwright browser e2e tests, frontend bundle drift checks,
  wheel and sdist install smoke gates, distribution metadata checks,
  GitHub OIDC Trusted Publishing, and independent piesource publishing.
