"""E2E coverage for web boolean fields."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_bool_transport_failure_rolls_back_switch(page: Page, fastapi_url: str) -> None:
    page.route(
        "**/api/mutations",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            json={"detail": "mutation backend unavailable"},
        ),
    )
    page.goto(f"{fastapi_url}/")

    debug = page.get_by_label("debug", exact=True)
    expect(debug).to_be_visible(timeout=5000)
    expect(debug).to_have_attribute("aria-checked", "false")

    debug.click()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(debug).to_have_attribute("aria-checked", "false")
