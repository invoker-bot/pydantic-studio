"""Browser-level security transport regression tests."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_spa_sends_one_runtime_csrf_token_for_state_changes(
    page: Page, fastapi_url: str
) -> None:
    observed: dict[str, str | None] = {}

    def record_request(request) -> None:
        path = request.url.split("?", 1)[0].removeprefix(fastapi_url)
        if path in {
            "/api/mutations",
            "/api/submit",
            "/api/cancel",
            "/api/heartbeat",
        }:
            observed[path] = request.headers.get("x-pydantic-studio-csrf")

    page.on("request", record_request)
    page.goto(f"{fastapi_url}/")
    name_input = page.get_by_label("name", exact=True)
    expect(name_input).to_be_visible(timeout=5000)
    runtime_token = page.evaluate("window.__PYDANTIC_STUDIO__?.csrfToken")
    assert isinstance(runtime_token, str)
    assert runtime_token

    name_input.fill("csrf-protected")
    name_input.blur()
    expect(page.get_by_test_id("tree-preview")).to_contain_text(
        "csrf-protected", timeout=5000
    )
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved", exact=False)).to_be_visible(timeout=5000)
    page.reload()
    expect(page.get_by_role("button", name="Cancel")).to_be_visible(timeout=5000)
    page.get_by_role("button", name="Cancel").click()
    page.wait_for_timeout(100)

    assert set(observed) == {
        "/api/mutations",
        "/api/submit",
        "/api/cancel",
        "/api/heartbeat",
    }
    assert set(observed.values()) == {runtime_token}
