"""E2E for Phase 5 network + web fields: url, email, ip address/network.

Each test fills the input, blurs to commit, then asserts the server
tree reflects the new value.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect


def test_edit_url_field_updates_tree(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    homepage = page.get_by_label("homepage", exact=True)
    expect(homepage).to_be_visible(timeout=5000)
    homepage.fill("https://pydantic.dev")
    homepage.blur()

    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    field = next(f for f in body["root"]["fields"] if f["name"] == "homepage")
    assert field["kind"] == "url"
    # HttpUrl normalizes (may add trailing slash); assert the prefix.
    assert field["value"].startswith("https://pydantic.dev")
    # The component shows a short type chip; verify the target_type_name
    # carries through the API so the chip renders.
    assert field["target_type_name"].endswith(("HttpUrl", "Url"))


def test_url_transport_failure_rolls_back_input(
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

    homepage = page.get_by_label("homepage", exact=True)
    expect(homepage).to_be_visible(timeout=5000)
    original = homepage.input_value()
    assert original.startswith("https://example.com")

    homepage.fill("https://pydantic.dev/docs")
    homepage.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(homepage).to_have_value(original)


def test_edit_email_field_updates_tree(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    contact = page.get_by_label("contact", exact=True)
    expect(contact).to_be_visible(timeout=5000)
    contact.fill("support@pydantic.dev")
    contact.blur()

    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    field = next(f for f in body["root"]["fields"] if f["name"] == "contact")
    # conftest.py now annotates contact as EmailStr (email-validator is
    # pinned in the dev dependency group), so the registry maps it to
    # an EmailNode (kind == "email").
    assert field["kind"] == "email"
    assert field["value"] == "support@pydantic.dev"


def test_email_transport_failure_rolls_back_input(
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

    contact = page.get_by_label("contact", exact=True)
    expect(contact).to_be_visible(timeout=5000)
    expect(contact).to_have_value("ops@example.com")

    contact.fill("support@pydantic.dev")
    contact.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(contact).to_have_value("ops@example.com")


def test_edit_ip_address_field_updates_tree(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    bind_ip = page.get_by_label("bind_ip", exact=True)
    expect(bind_ip).to_be_visible(timeout=5000)
    bind_ip.fill("10.42.0.1")
    bind_ip.blur()

    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    field = next(f for f in body["root"]["fields"] if f["name"] == "bind_ip")
    assert field["kind"] == "ip_address"
    assert field["version"] == 4
    assert field["value"] == "10.42.0.1"


def test_ip_address_transport_failure_rolls_back_input(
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

    bind_ip = page.get_by_label("bind_ip", exact=True)
    expect(bind_ip).to_be_visible(timeout=5000)
    expect(bind_ip).to_have_value("127.0.0.1")

    bind_ip.fill("10.42.0.1")
    bind_ip.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(bind_ip).to_have_value("127.0.0.1")


def test_ip_network_transport_failure_rolls_back_input(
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

    subnet = page.get_by_label("subnet", exact=True)
    expect(subnet).to_be_visible(timeout=5000)
    expect(subnet).to_have_value("10.0.0.0/24")

    subnet.fill("10.42.0.0/24")
    subnet.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(subnet).to_have_value("10.0.0.0/24")
