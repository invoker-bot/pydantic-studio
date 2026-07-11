"""E2E for the SPA's Save / Cancel action bar.

Phases 1-5 shipped all field components but never wired a top-level
action bar to call ``POST /api/submit`` / ``POST /api/cancel``. Without
these, the SPA is a read-only editor: edits propagate to the FormTree
but the user has no way to commit them. These tests pin the action bar
shape and the success-state UX so the gap can't silently reopen.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time as _time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import uvicorn
from playwright.sync_api import Page, expect
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from pydantic_studio import StudioServer, build_form_tree
from pydantic_studio.session import SubmitResult

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.middleware.base import RequestResponseEndpoint
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.types import ASGIApp


class _BrokenSubmitSchema(BaseModel):
    name: str = "demo-service"


class _DelayedMutationSchema(BaseModel):
    name: str = Field(default="demo-service", min_length=2)


@dataclass(frozen=True)
class _DelayedMutationState:
    base_url: str
    server: StudioServer
    mutation_started: threading.Event
    release_mutation: threading.Event
    submit_requests: list[None]


class _MutationGateMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app: ASGIApp,
        mutation_started: threading.Event,
        release_mutation: threading.Event,
        submit_requests: list[None],
    ) -> None:
        super().__init__(app)
        self._mutation_started = mutation_started
        self._release_mutation = release_mutation
        self._submit_requests = submit_requests

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        if request.url.path == "/api/mutations":
            self._mutation_started.set()
            await asyncio.to_thread(self._release_mutation.wait)
        elif request.url.path == "/api/submit":
            self._submit_requests.append(None)
        return await call_next(request)


_FETCH_START_PROBE = """
(() => {
  const paths = [];
  Object.defineProperty(window, "__pydanticStudioFetchStartPaths", {
    value: paths,
  });
  const originalFetch = window.fetch.bind(window);
  window.fetch = (...args) => {
    const input = args[0];
    const url = input instanceof Request ? input.url : String(input);
    paths.push(new URL(url, window.location.href).pathname);
    return originalFetch(...args);
  };
})();
"""


def _fetch_start_paths(page: Page) -> list[str]:
    return page.evaluate("window.__pydanticStudioFetchStartPaths.slice()")


def _find_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _serve_broken_action_tree(action: Literal["submit", "cancel"]) -> Iterator[str]:
    port = _find_free_port()
    tree = build_form_tree(_BrokenSubmitSchema)
    server = StudioServer(tree=tree, save_path=None)

    def fail_action():
        raise RuntimeError(f"{action} backend unavailable")

    if action == "submit":
        server.session.submit = fail_action
    else:
        server.session.cancel = fail_action
    config = uvicorn.Config(
        server.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ws="none",
    )
    uvi = uvicorn.Server(config)
    thread = threading.Thread(target=uvi.run, daemon=True)
    thread.start()

    deadline = _time.time() + 5.0
    while _time.time() < deadline:
        try:
            with closing(socket.create_connection(("127.0.0.1", port), timeout=0.2)):
                break
        except OSError:
            _time.sleep(0.05)
    else:
        raise RuntimeError(f"uvicorn never bound to :{port}")

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        uvi.should_exit = True
        thread.join(timeout=2.0)


@contextmanager
def _serve_save_failure_tree() -> Iterator[str]:
    port = _find_free_port()
    tree = build_form_tree(_BrokenSubmitSchema)
    server = StudioServer(tree=tree, save_path=None)

    def fail_to_save() -> SubmitResult:
        return SubmitResult(
            ok=False,
            errors=("could not save to config.ini: unsupported file extension",),
            paths=(),
        )

    server.session.submit = fail_to_save
    config = uvicorn.Config(
        server.app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ws="none",
    )
    uvi = uvicorn.Server(config)
    thread = threading.Thread(target=uvi.run, daemon=True)
    thread.start()

    deadline = _time.time() + 5.0
    while _time.time() < deadline:
        try:
            with closing(socket.create_connection(("127.0.0.1", port), timeout=0.2)):
                break
        except OSError:
            _time.sleep(0.05)
    else:
        raise RuntimeError(f"uvicorn never bound to :{port}")

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        uvi.should_exit = True
        thread.join(timeout=2.0)


@contextmanager
def _serve_delayed_mutation_tree() -> Iterator[_DelayedMutationState]:
    port = _find_free_port()
    tree = build_form_tree(_DelayedMutationSchema)
    server = StudioServer(tree=tree, save_path=None)
    mutation_started = threading.Event()
    release_mutation = threading.Event()
    submit_requests: list[None] = []
    app = _MutationGateMiddleware(
        server.app,
        mutation_started,
        release_mutation,
        submit_requests,
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ws="none",
    )
    uvi = uvicorn.Server(config)
    thread = threading.Thread(target=uvi.run, daemon=True)
    thread.start()

    deadline = _time.time() + 5.0
    while _time.time() < deadline:
        try:
            with closing(socket.create_connection(("127.0.0.1", port), timeout=0.2)):
                break
        except OSError:
            _time.sleep(0.05)
    else:
        release_mutation.set()
        raise RuntimeError(f"uvicorn never bound to :{port}")

    try:
        yield _DelayedMutationState(
            base_url=f"http://127.0.0.1:{port}",
            server=server,
            mutation_started=mutation_started,
            release_mutation=release_mutation,
            submit_requests=submit_requests,
        )
    finally:
        release_mutation.set()
        uvi.should_exit = True
        thread.join(timeout=2.0)


def test_save_and_cancel_buttons_visible(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)
    expect(page.get_by_role("button", name="Save")).to_be_visible()
    expect(page.get_by_role("button", name="Cancel")).to_be_visible()


def test_save_click_marks_submitted_and_shows_success(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    page.get_by_role("button", name="Save").click()

    expect(page.get_by_text("Saved", exact=False)).to_be_visible(timeout=5000)
    status = page.get_by_role("status")
    expect(status).to_contain_text("Saved")
    expect(status).to_have_attribute("aria-atomic", "true")
    expect(page.get_by_role("button", name="Save")).to_have_count(0)


def test_save_waits_for_delayed_focused_field_mutation(page: Page) -> None:
    with _serve_delayed_mutation_tree() as state:
        page.add_init_script(_FETCH_START_PROBE)
        page.goto(f"{state.base_url}/")
        name_input = page.get_by_label("name", exact=True)
        expect(name_input).to_be_visible(timeout=5000)

        name_input.fill("saved-after-delay")
        expect(name_input).to_be_focused()
        page.get_by_role("button", name="Save").click()

        assert state.mutation_started.wait(timeout=5.0)
        fetch_starts = _fetch_start_paths(page)
        assert "/api/mutations" in fetch_starts
        assert "/api/submit" not in fetch_starts
        state.release_mutation.set()

        expect(page.get_by_text("Saved", exact=True)).to_be_visible(timeout=5000)
        assert _fetch_start_paths(page).count("/api/submit") == 1
        assert state.server.session.submitted is True
        assert state.server.tree.to_python()["name"] == "saved-after-delay"
        assert len(state.submit_requests) == 1


def test_rejected_delayed_mutation_blocks_queued_save(page: Page) -> None:
    with _serve_delayed_mutation_tree() as state:
        page.add_init_script(_FETCH_START_PROBE)
        page.goto(f"{state.base_url}/")
        name_input = page.get_by_label("name", exact=True)
        expect(name_input).to_be_visible(timeout=5000)

        name_input.fill("x")
        expect(name_input).to_be_focused()
        page.get_by_role("button", name="Save").click()

        assert state.mutation_started.wait(timeout=5.0)
        fetch_starts = _fetch_start_paths(page)
        assert "/api/mutations" in fetch_starts
        assert "/api/submit" not in fetch_starts
        state.release_mutation.set()

        expect(page.locator("#field-name-error")).to_contain_text(
            "length must be >= 2", timeout=5000
        )
        expect(page.get_by_test_id("action-error")).to_contain_text(
            "Save failed", timeout=5000
        )
        assert _fetch_start_paths(page).count("/api/submit") == 0
        expect(page.get_by_text("Saved", exact=True)).to_have_count(0)
        assert state.server.session.submitted is False
        assert state.server.tree.to_python()["name"] == "demo-service"
        assert state.submit_requests == []


def test_cancel_click_shows_cancelled_state(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    page.get_by_role("button", name="Cancel").click()

    expect(page.get_by_text("Cancelled", exact=False)).to_be_visible(timeout=5000)
    status = page.get_by_role("status")
    expect(status).to_contain_text("Cancelled")
    expect(status).to_have_attribute("aria-atomic", "true")
    expect(page.get_by_role("button", name="Save")).to_have_count(0)


def test_save_transport_failure_is_announced(page: Page) -> None:
    with _serve_broken_action_tree("submit") as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

        page.get_by_role("button", name="Save").click()

        alert = page.get_by_role("alert")
        expect(alert).to_contain_text("Save failed", timeout=5000)
        expect(alert).to_contain_text("HTTP 500")
        expect(alert).to_contain_text("submit backend unavailable")
        expect(page.get_by_role("button", name="Save")).to_be_enabled()


def test_save_bad_request_transport_failure_is_announced(
    page: Page, fastapi_url: str
) -> None:
    page.route(
        "**/api/submit",
        lambda route: route.fulfill(
            status=400,
            content_type="text/plain",
            body="proxy rejected submit",
        ),
    )
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    page.get_by_role("button", name="Save").click()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("Save failed", timeout=5000)
    expect(alert).to_contain_text("POST /api/submit failed: HTTP 400")
    expect(alert).not_to_contain_text("ZodError")
    expect(alert).not_to_contain_text("Unexpected token")
    expect(page.get_by_role("button", name="Save")).to_be_enabled()


def test_save_persistence_failure_is_announced_as_save_error(page: Page) -> None:
    with _serve_save_failure_tree() as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

        page.get_by_role("button", name="Save").click()

        submit_errors = page.get_by_test_id("submit-errors")
        expect(submit_errors).to_contain_text("1 save error:", timeout=5000)
        expect(submit_errors).to_contain_text("could not save to config.ini")
        expect(submit_errors).not_to_contain_text("validation error")
        expect(page.get_by_role("button", name="Save")).to_be_enabled()


def test_action_error_clears_after_successful_edit(page: Page) -> None:
    with _serve_broken_action_tree("submit") as base_url:
        page.goto(f"{base_url}/")
        name_input = page.get_by_label("name", exact=True)
        expect(name_input).to_be_visible(timeout=5000)

        page.get_by_role("button", name="Save").click()
        action_error = page.get_by_test_id("action-error")
        expect(action_error).to_contain_text("Save failed", timeout=5000)

        name_input.fill("edited-after-save-failure")
        name_input.blur()

        expect(page.get_by_test_id("tree-preview")).to_contain_text(
            "edited-after-save-failure", timeout=5000
        )
        expect(action_error).to_have_count(0)


def test_cancel_transport_failure_is_announced(page: Page) -> None:
    with _serve_broken_action_tree("cancel") as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

        page.get_by_role("button", name="Cancel").click()

        alert = page.get_by_role("alert")
        expect(alert).to_contain_text("Cancel failed", timeout=5000)
        expect(alert).to_contain_text("HTTP 500")
        expect(alert).to_contain_text("cancel backend unavailable")
        expect(page.get_by_role("button", name="Cancel")).to_be_enabled()
