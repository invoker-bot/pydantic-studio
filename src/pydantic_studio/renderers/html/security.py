"""Request authorization boundary for the HTML renderer."""

from __future__ import annotations

import inspect
import secrets
from collections.abc import Awaitable, Callable
from typing import TypeAlias

from fastapi import HTTPException
from starlette.requests import Request

CSRF_HEADER_NAME = "X-Pydantic-Studio-CSRF"
CSRF_REJECTION_DETAIL = "missing or invalid CSRF token"

RequestGuard: TypeAlias = Callable[[Request], Awaitable[None] | None]


async def authorize_request(
    request: Request,
    *,
    request_guard: RequestGuard | None,
    csrf_protection: bool,
    csrf_token: str,
    require_csrf: bool,
) -> None:
    """Run host authorization before the optional per-server CSRF check."""
    if request_guard is not None:
        result = request_guard(request)
        if inspect.isawaitable(result):
            await result

    if not csrf_protection or not require_csrf:
        return
    supplied_token = request.headers.get(CSRF_HEADER_NAME)
    if supplied_token is None or not secrets.compare_digest(
        supplied_token.encode(), csrf_token.encode()
    ):
        raise HTTPException(status_code=403, detail=CSRF_REJECTION_DETAIL)
