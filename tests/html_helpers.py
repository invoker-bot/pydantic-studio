"""Test helpers for authenticated pydantic-studio HTML requests."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi.testclient import TestClient

from pydantic_studio.renderers.html.security import CSRF_HEADER_NAME

if TYPE_CHECKING:
    from pydantic_studio.renderers.html.server import StudioServer


def csrf_headers(server: StudioServer) -> dict[str, str]:
    return {CSRF_HEADER_NAME: server.csrf_token}


def studio_test_client(
    server: StudioServer, *, app: Any | None = None, **kwargs: Any
) -> TestClient:
    return TestClient(
        server.app if app is None else app,
        headers=csrf_headers(server),
        **kwargs,
    )
