"""E2E coverage for the SPA's required-missing header counter."""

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


class _RequiredNullContainersSchema(BaseModel):
    items: list[str]
    labels: dict[str, int]


def _find_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _serve_required_null_containers() -> Iterator[str]:
    port = _find_free_port()
    tree = build_form_tree(
        _RequiredNullContainersSchema,
        existing={"items": None, "labels": None},
    )
    server = StudioServer(tree=tree, save_path=None)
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


def test_required_null_containers_appear_in_missing_counter(page: Page) -> None:
    with _serve_required_null_containers() as url:
        page.goto(f"{url}/")
        expect(page.get_by_role("button", name="Save")).to_be_visible(timeout=5000)

        expect(page.get_by_test_id("required-jump")).to_contain_text(
            "2 required missing",
            timeout=5000,
        )
