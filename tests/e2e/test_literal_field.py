"""E2E coverage for literal fields in the browser renderer."""

from __future__ import annotations

import socket
import threading
import time as _time
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING, Literal

import uvicorn
from playwright.sync_api import Page, expect
from pydantic import BaseModel

from pydantic_studio import StudioServer, build_form_tree

if TYPE_CHECKING:
    from collections.abc import Iterator


_UNSAFE_LITERAL = 9_007_199_254_740_993
_NEXT_UNSAFE_LITERAL = 9_007_199_254_740_995


class _BigLiteralSchema(BaseModel):
    choice: Literal[9_007_199_254_740_993, 9_007_199_254_740_995] = _UNSAFE_LITERAL


class _AmbiguousLiteralSchema(BaseModel):
    choice: Literal[1, "1"] = 1


def _find_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _serve_big_literal_tree() -> Iterator[str]:
    port = _find_free_port()
    server = StudioServer(tree=build_form_tree(_BigLiteralSchema), save_path=None)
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


def test_big_int_literal_field_preserves_precision(page: Page) -> None:
    with _serve_big_literal_tree() as url:
        page.goto(f"{url}/")

        choice = page.get_by_role("combobox", name="choice")
        expect(choice).to_be_visible(timeout=5000)
        expect(choice).to_contain_text(str(_UNSAFE_LITERAL))

        choice.click()
        page.get_by_role("option", name=str(_NEXT_UNSAFE_LITERAL)).click()

        preview = page.get_by_test_id("tree-preview")
        expect(preview).to_contain_text(f"choice: {_NEXT_UNSAFE_LITERAL}", timeout=5000)
        response = page.context.request.get(f"{url}/api/tree")
        body = response.json()
        choice_field = next(
            field for field in body["root"]["fields"] if field["name"] == "choice"
        )
        assert choice_field["value"] == str(_NEXT_UNSAFE_LITERAL)


def test_literal_transport_failure_rolls_back_selection(page: Page) -> None:
    with _serve_big_literal_tree() as url:
        page.route(
            "**/api/mutations",
            lambda route: route.fulfill(
                status=500,
                content_type="application/json",
                json={"detail": "mutation backend unavailable"},
            ),
        )
        page.goto(f"{url}/")

        choice = page.get_by_role("combobox", name="choice")
        expect(choice).to_be_visible(timeout=5000)
        expect(choice).to_contain_text(str(_UNSAFE_LITERAL))

        choice.click()
        page.get_by_role("option", name=str(_NEXT_UNSAFE_LITERAL)).click()

        alert = page.get_by_role("alert")
        expect(alert).to_contain_text("HTTP 500", timeout=5000)
        expect(alert).to_contain_text("mutation backend unavailable")
        expect(choice).to_contain_text(str(_UNSAFE_LITERAL))


@contextmanager
def _serve_ambiguous_literal_tree() -> Iterator[str]:
    port = _find_free_port()
    server = StudioServer(tree=build_form_tree(_AmbiguousLiteralSchema), save_path=None)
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


def test_literal_field_distinguishes_choices_with_same_display_text(page: Page) -> None:
    with _serve_ambiguous_literal_tree() as url:
        page.goto(f"{url}/")

        choice = page.get_by_role("combobox", name="choice")
        expect(choice).to_be_visible(timeout=5000)

        choice.click()
        page.get_by_role("option", name="1").nth(1).click()

        response = page.context.request.get(f"{url}/api/tree")
        body = response.json()
        choice_field = next(
            field for field in body["root"]["fields"] if field["name"] == "choice"
        )
        assert choice_field["value"] == "1"
