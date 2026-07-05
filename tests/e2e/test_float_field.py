"""E2E coverage for web float fields."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_float_transport_failure_rolls_back_input(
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

    ratio = page.get_by_label("ratio", exact=True)
    expect(ratio).to_be_visible(timeout=5000)
    expect(ratio).to_have_value("1")

    ratio.fill("2.5")
    ratio.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(ratio).to_have_value("1")

    preview = page.get_by_test_id("tree-preview")
    expect(preview).to_contain_text("ratio: 1.0")
