"""E2E: AnyField - dict[str, Any] entries support the AnyField editor.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

_UNSAFE_INT = 9_007_199_254_740_993


def _add_metadata_entry(page: Page) -> None:
    page.get_by_role("button", name="add metadata entry").click()
    page.get_by_label("new metadata key").fill("key0")
    page.get_by_role("button", name="confirm add metadata entry").click()


def test_any_field_parses_json_value(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    # metadata starts empty. Add an entry via the field-specific +Add button.
    _add_metadata_entry(page)

    # The new entry's value field is an AnyField - takes raw text or JSON.
    # Locate the "any value (JSON or raw string)" placeholder input.
    any_input = page.get_by_placeholder(
        "any value (JSON or raw string)"
    ).first
    expect(any_input).to_be_visible(timeout=5000)

    # Type a JSON number, blur
    any_input.fill("42")
    any_input.blur()

    # Server tree should show the value as a number (not a string).
    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    metadata_field = next(
        f for f in body["root"]["fields"] if f["name"] == "metadata"
    )
    assert len(metadata_field["entries"]) == 1
    _key_node, value_node = metadata_field["entries"][0]
    assert value_node["kind"] == "any"
    assert value_node["value"] == 42      # parsed as int, not string
    assert value_node["mode"] == "int"


def test_any_field_displays_existing_unsafe_int_without_precision_loss(
    page: Page, unsafe_any_metadata_url: str
) -> None:
    page.goto(f"{unsafe_any_metadata_url}/")

    any_input = page.get_by_placeholder("any value (JSON or raw string)").first
    expect(any_input).to_be_visible(timeout=5000)
    expect(any_input).to_have_value(str(_UNSAFE_INT))

    response = page.context.request.get(f"{unsafe_any_metadata_url}/api/tree")
    body = response.json()
    metadata_field = next(
        field for field in body["root"]["fields"] if field["name"] == "metadata"
    )
    _key_node, value_node = metadata_field["entries"][0]
    assert value_node["kind"] == "any"
    assert value_node["mode"] == "int"
    assert value_node["value"] == str(_UNSAFE_INT)


def test_any_transport_failure_rolls_back_input(
    page: Page, unsafe_any_metadata_url: str
) -> None:
    page.route(
        "**/api/mutations",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            json={"detail": "mutation backend unavailable"},
        ),
    )
    page.goto(f"{unsafe_any_metadata_url}/")

    any_input = page.get_by_placeholder("any value (JSON or raw string)").first
    expect(any_input).to_be_visible(timeout=5000)
    expect(any_input).to_have_value(str(_UNSAFE_INT))

    any_input.fill("42")
    any_input.blur()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(any_input).to_have_value(str(_UNSAFE_INT))


def test_any_field_edits_unsafe_int_without_precision_loss(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    _add_metadata_entry(page)
    any_input = page.get_by_placeholder("any value (JSON or raw string)").first
    expect(any_input).to_be_visible(timeout=5000)

    any_input.fill(str(_UNSAFE_INT))
    any_input.blur()

    preview = page.get_by_test_id("tree-preview")
    expect(preview).to_contain_text(f"key0: {_UNSAFE_INT}", timeout=5000)
    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    metadata_field = next(
        field for field in body["root"]["fields"] if field["name"] == "metadata"
    )
    _key_node, value_node = metadata_field["entries"][0]
    assert value_node["kind"] == "any"
    assert value_node["mode"] == "int"
    assert value_node["value"] == str(_UNSAFE_INT)
