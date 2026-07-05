"""E2E coverage for web decimal fields."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_decimal_transport_failure_rolls_back_input(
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

    price = page.get_by_label("price", exact=True)
    expect(price).to_be_visible(timeout=5000)
    expect(price).to_have_value("0.00")

    price.fill("1.25")
    price.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(price).to_have_value("0.00")

    preview = page.get_by_test_id("tree-preview")
    expect(preview).to_contain_text("price: '0.00'")
