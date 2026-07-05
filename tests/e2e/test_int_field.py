"""E2E coverage for integer fields in the browser renderer."""

from __future__ import annotations

import socket
import threading
import time as _time
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING

import uvicorn
from playwright.sync_api import Page, expect
from pydantic import BaseModel

from pydantic_studio import StudioServer, build_form_tree

if TYPE_CHECKING:
    from collections.abc import Iterator


_UNSAFE_INT = 9_007_199_254_740_993
_NEXT_UNSAFE_INT = 9_007_199_254_740_995


class _BigIntSchema(BaseModel):
    account_id: int = _UNSAFE_INT


def _find_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _serve_big_int_tree() -> Iterator[str]:
    port = _find_free_port()
    server = StudioServer(tree=build_form_tree(_BigIntSchema), save_path=None)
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


def test_big_int_field_displays_without_javascript_precision_loss(page: Page) -> None:
    with _serve_big_int_tree() as url:
        page.goto(f"{url}/")

        account_id = page.get_by_label("account_id", exact=True)
        expect(account_id).to_be_visible(timeout=5000)
        expect(account_id).to_have_value(str(_UNSAFE_INT))

        account_id.fill(str(_NEXT_UNSAFE_INT))
        account_id.blur()

        preview = page.get_by_test_id("tree-preview")
        expect(preview).to_contain_text(f"account_id: {_NEXT_UNSAFE_INT}", timeout=5000)
        response = page.context.request.get(f"{url}/api/tree")
        body = response.json()
        account_field = next(
            field for field in body["root"]["fields"] if field["name"] == "account_id"
        )
        assert account_field["value"] == str(_NEXT_UNSAFE_INT)


def test_int_transport_failure_rolls_back_input(
    page: Page, fastapi_url: str
) -> None:
    page.route(
        "**/api/mutations",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            json={"detail": "mutation backend unavailable"},
        ),
    )
    page.goto(f"{fastapi_url}/")

    workers = page.get_by_label("workers", exact=True)
    expect(workers).to_be_visible(timeout=5000)
    expect(workers).to_have_value("4")

    workers.fill("8")
    workers.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(workers).to_have_value("4")

    preview = page.get_by_test_id("tree-preview")
    expect(preview).to_contain_text("workers: 4")
