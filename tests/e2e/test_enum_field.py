"""E2E coverage for web enum fields."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_enum_transport_failure_rolls_back_selection(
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

    level = page.get_by_role("combobox", name="level")
    expect(level).to_be_visible(timeout=5000)
    expect(level).to_contain_text("INFO")

    level.click()
    page.get_by_role("option", name="DEBUG").click()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(level).to_contain_text("INFO")
