"""StudioServer — FastAPI app for the HTML renderer."""

from __future__ import annotations

import html
import json
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from pydantic_studio.session import EditSession, _reject_session_parameter_conflicts

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pydantic_studio.renderers.html.security import RequestGuard
    from pydantic_studio.tree.nodes import FormTree

_HERE = Path(__file__).parent
_STATIC_DIR = _HERE / "static"
_SPA_INDEX = _STATIC_DIR / "dist" / "index.html"


def _json_for_script(value: object) -> str:
    """Serialize JSON for a raw script tag without changing runtime values."""
    return (
        json.dumps(value)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def normalize_base_path(base_path: str) -> str:
    stripped = base_path.strip()
    if stripped in {"", "/"}:
        return ""
    return "/" + stripped.strip("/")


class StudioServer:
    """FastAPI app + state for the HTML renderer.

    Args:
        tree: the FormTree to edit.
        save_path: optional path to write to on /submit.
        reveal_secrets: expose the legacy plaintext SecretNode wire shape.
            Leave disabled unless a trusted legacy client requires migration.
    """

    def __init__(
        self,
        tree: FormTree | None = None,
        save_path: str | Path | None = None,
        heartbeat_timeout_seconds: float = 300.0,
        readonly_paths: Iterable[str] = (),
        session: EditSession | None = None,
        base_path: str = "",
        session_id: str | None = None,
        *,
        csrf_protection: bool = True,
        reveal_secrets: bool = False,
        request_guard: RequestGuard | None = None,
    ) -> None:
        _reject_session_parameter_conflicts(
            "StudioServer",
            session,
            tree=tree,
            save_path=save_path,
            readonly_paths=readonly_paths,
        )
        if session is None:
            if tree is None:
                raise TypeError("StudioServer requires either tree or session")
            session = EditSession(
                tree=tree,
                save_path=save_path,
                readonly_paths=readonly_paths,
            )
        self.session = session
        self.base_path = normalize_base_path(base_path)
        self.session_id = session_id
        self.csrf_protection = csrf_protection
        self.reveal_secrets = reveal_secrets
        self.request_guard = request_guard
        self._csrf_token = secrets.token_urlsafe(32)
        self.app = FastAPI()
        self.created_at_ts: float = time.monotonic()
        self.last_heartbeat_ts: float | None = None
        self.expired: bool = False
        self.heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self._mount_static()
        self._register_routes()

    @property
    def tree(self) -> FormTree:
        return self.session.tree

    @property
    def csrf_token(self) -> str:
        """Return the per-server token used by browser state-changing requests."""
        return self._csrf_token

    @property
    def save_path(self) -> Path | None:
        return self.session.save_path

    @property
    def readonly_paths(self) -> frozenset[str]:
        return self.session.readonly_paths

    @property
    def submitted(self) -> bool:
        return self.session.submitted

    @property
    def cancelled(self) -> bool:
        return self.session.cancelled

    def _check_heartbeat_timeout(self) -> None:
        """Expire when creation or latest heartbeat exceeds the timeout."""
        activity_ts = self.last_heartbeat_ts
        if activity_ts is None:
            activity_ts = self.created_at_ts
        elapsed = time.monotonic() - activity_ts
        if elapsed > self.heartbeat_timeout_seconds:
            self.expire()

    def record_heartbeat(self) -> None:
        """Record browser activity on the monotonic process clock."""
        self.last_heartbeat_ts = time.monotonic()

    def expire(self) -> None:
        """Mark the server expired before resolving its session as cancelled."""
        self.expired = True
        self.session.cancel()

    def _mount_static(self) -> None:
        if _STATIC_DIR.exists():
            self.app.mount(
                "/static",
                StaticFiles(directory=str(_STATIC_DIR)),
                name="static",
            )

    def _register_routes(self) -> None:
        from pydantic_studio.renderers.html import routes

        routes.register(self.app, self)

    def render_spa_index(self) -> HTMLResponse:
        """Serve the built SPA index with runtime mount-path config."""
        try:
            index = _SPA_INDEX.read_text(encoding="utf-8")
        except OSError as exc:
            asset_path = html.escape(str(_SPA_INDEX), quote=True)
            error = html.escape(str(exc), quote=True)
            return HTMLResponse(
                "<!doctype html>"
                "<html>"
                "<head><title>pydantic-studio bundle unavailable</title></head>"
                "<body>"
                "<h1>pydantic-studio web bundle unavailable</h1>"
                "<p>The React web bundle could not be read. Rebuild it with "
                "<code>cd frontend &amp;&amp; pnpm build</code>, or reinstall a "
                "package that includes "
                "<code>pydantic_studio/renderers/html/static/dist/</code>.</p>"
                f"<p><strong>Missing asset:</strong> <code>{asset_path}</code></p>"
                f"<pre>{error}</pre>"
                "</body>"
                "</html>",
                status_code=500,
            )
        if self.base_path:
            escaped_base_path = html.escape(self.base_path, quote=True)
            index = index.replace(
                'src="/static/dist/',
                f'src="{escaped_base_path}/static/dist/',
            )
            index = index.replace(
                'href="/static/dist/',
                f'href="{escaped_base_path}/static/dist/',
            )
        config: dict[str, str] = {
            "basePath": self.base_path,
            "csrfToken": self.csrf_token,
        }
        if self.session_id is not None:
            config["sessionId"] = self.session_id
        config_json = _json_for_script(config)
        script = (
            "<script>"
            f"window.__PYDANTIC_STUDIO__ = {config_json};"
            "</script>"
        )
        index = index.replace("</head>", f"    {script}\n  </head>")
        return HTMLResponse(index)


def mount_html_app(
    host_app,
    path: str,
    *,
    tree: FormTree | None = None,
    save_path: str | Path | None = None,
    heartbeat_timeout_seconds: float = 300.0,
    readonly_paths: Iterable[str] = (),
    session: EditSession | None = None,
    csrf_protection: bool = True,
    reveal_secrets: bool = False,
    request_guard: RequestGuard | None = None,
) -> StudioServer:
    """Mount pydantic-studio into a Starlette-compatible ASGI host."""
    mount = getattr(host_app, "mount", None)
    if mount is None:
        raise TypeError("mount_html_app requires a host app with mount(path, app)")
    base_path = normalize_base_path(path)
    server = StudioServer(
        tree=tree,
        save_path=save_path,
        heartbeat_timeout_seconds=heartbeat_timeout_seconds,
        readonly_paths=readonly_paths,
        session=session,
        base_path=base_path,
        csrf_protection=csrf_protection,
        reveal_secrets=reveal_secrets,
        request_guard=request_guard,
    )
    mount(base_path or "/", server.app)
    return server


def run_html_app(
    tree: FormTree,
    save_path: str | Path | None = None,
    heartbeat_timeout_seconds: float = 300.0,
    readonly_paths: Iterable[str] = (),
    *,
    csrf_protection: bool = True,
    reveal_secrets: bool = False,
    request_guard: RequestGuard | None = None,
):
    """Launch the HTML renderer. Blocks until /submit, /cancel, or heartbeat timeout.

    Prints the editor URL to stdout before opening the browser so the user
    can copy/paste it (e.g. when the auto-open fails or the terminal lives
    on a different host than the desktop). When the server exits, prints
    a one-line summary indicating whether the form was saved or cancelled.

    Returns the session's :class:`~pydantic_studio.outcome.EditOutcome` —
    the same contract as the TUI's ``run_app``: persist only on
    ``outcome.submitted`` (heartbeat timeouts and Cancel both come back
    ``cancelled``).
    """
    import asyncio
    import socket
    import sys
    import webbrowser

    import uvicorn

    from pydantic_studio.outcome import EditOutcome

    studio_server = StudioServer(
        tree=tree,
        save_path=save_path,
        heartbeat_timeout_seconds=heartbeat_timeout_seconds,
        readonly_paths=readonly_paths,
        csrf_protection=csrf_protection,
        reveal_secrets=reveal_secrets,
        request_guard=request_guard,
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    url = f"http://127.0.0.1:{port}/"

    print(f"\npydantic-studio editor: {url}", file=sys.stdout)
    if save_path is not None:
        print(
            f"  edit in the browser and click Save; output will be written to {save_path}",
            file=sys.stdout,
        )
    else:
        print(
            "  edit in the browser and click Save to commit your changes",
            file=sys.stdout,
        )
    print(
        "  the terminal will return automatically when you save or cancel.\n",
        file=sys.stdout,
        flush=True,
    )

    webbrowser.open(url)

    config = uvicorn.Config(
        studio_server.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ws="none",
    )
    server = uvicorn.Server(config)

    async def watcher() -> None:
        while not server.should_exit:
            await asyncio.sleep(1.0)
            studio_server._check_heartbeat_timeout()
            if studio_server.session.done:
                server.should_exit = True

    async def main() -> None:
        watcher_task = asyncio.create_task(watcher())
        try:
            await server.serve()
        finally:
            watcher_task.cancel()

    asyncio.run(main())

    outcome = studio_server.session.outcome
    if outcome is not None and outcome.submitted:
        if save_path is not None:
            print(f"saved to {save_path}", file=sys.stdout)
        else:
            print("submitted (no save path configured)", file=sys.stdout)
        return outcome
    print("cancelled", file=sys.stdout)
    return EditOutcome(status="cancelled")
