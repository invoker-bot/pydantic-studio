"""E2E: add an entry to a mapping field, rename its key, assert both
server tree and preview update.
"""

from __future__ import annotations

import socket
import threading
import time as _time
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import date
from enum import Enum
from ipaddress import IPv4Network
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

import uvicorn
from playwright.sync_api import Page, expect
from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAML

from pydantic_studio import StudioServer, build_form_tree

if TYPE_CHECKING:
    from collections.abc import Iterator


class _IntMappingSchema(BaseModel):
    ports: dict[int, str] = Field(default_factory=dict)


class _TypedMappingKeySchema(BaseModel):
    uuid_labels: dict[UUID, str] = Field(default_factory=dict)
    date_labels: dict[date, str] = Field(default_factory=dict)
    network_labels: dict[IPv4Network, str] = Field(default_factory=dict)
    route_labels: dict[tuple[int, int], str] = Field(default_factory=dict)
    bare: dict = Field(default_factory=dict)


class _FiniteKey(Enum):
    alpha = "alpha"
    beta = "beta"


class _FiniteMappingKeySchema(BaseModel):
    enum_values: dict[_FiniteKey, str] = Field(
        default_factory=lambda: {_FiniteKey.alpha: "used"}
    )
    literal_values: dict[Literal["taken", "free"], str] = Field(
        default_factory=lambda: {"taken": "used"}
    )
    bool_values: dict[bool, str] = Field(default_factory=lambda: {True: "used"})
    nullable_literal_values: dict[Literal[None, "other"], str] = Field(
        default_factory=dict
    )
    unsafe_literal_values: dict[
        Literal[9_007_199_254_740_993, "9007199254740993"], str
    ] = Field(default_factory=lambda: {9_007_199_254_740_993: "used"})


class _ConstrainedKeyMappingSchema(BaseModel):
    limits: dict[Annotated[str, Field(min_length=2)], int] = Field(
        default_factory=dict
    )


class _UnsupportedKeyMappingSchema(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    callbacks: dict[Callable[[], None], str]


def _find_free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _add_entry(page: Page, mapping_name: str, key: str) -> None:
    page.get_by_role(
        "button", name=f"add {mapping_name} entry", exact=True
    ).click()
    page.get_by_label(f"new {mapping_name} key").fill(key)
    page.get_by_role("button", name=f"confirm add {mapping_name} entry").click()
    expect(page.get_by_role("button", name=f"remove entry {key}")).to_be_visible(
        timeout=5000
    )


@contextmanager
def _serve_tree(tree) -> Iterator[str]:
    port = _find_free_port()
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


def test_add_entry_rename_key(page: Page, fastapi_url: str) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    # env starts empty - open a local draft, choose the key, and confirm.
    add_button = page.get_by_role("button", name="add env entry")
    expect(add_button).to_be_visible()
    _add_entry(page, "env", "key0")

    # The confirmed draft is now rendered as the entry key editor.
    key_input = page.get_by_label("entry key").first
    expect(key_input).to_have_value("key0", timeout=5000)
    expect(page.get_by_role("button", name="remove entry key0")).to_be_visible()

    # Rename the key to "TZ"
    key_input.fill("TZ")
    page.get_by_role("button", name="confirm rename entry 1 key").click()
    expect(page.get_by_role("button", name="remove entry TZ")).to_be_visible(
        timeout=5000
    )

    # Server should reflect the new key after the rename_key round-trip.
    response = page.context.request.get(f"{fastapi_url}/api/tree")
    body = response.json()
    env_field = next(
        f for f in body["root"]["fields"] if f["name"] == "env"
    )
    # entries is a list of (k_node, v_node) tuples; the first key node's
    # value should be "TZ" after rename.
    assert len(env_field["entries"]) == 1
    k_node, _v_node = env_field["entries"][0]
    assert k_node["value"] == "TZ"

    # Preview is YAML; the new key surfaces as "  TZ:" under env.
    preview = page.get_by_test_id("tree-preview")
    expect(preview).to_contain_text("TZ:", timeout=5000)


def test_mapping_key_draft_does_not_mutate_until_confirmed(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    before = page.context.request.get(f"{fastapi_url}/api/tree").json()
    page.get_by_role("button", name="add env entry").click()
    draft = page.get_by_label("new env key")
    expect(draft).to_be_visible()
    expect(page.get_by_role("button", name="confirm add env entry")).to_be_enabled()
    draft.fill("TZ")

    after_draft = page.context.request.get(f"{fastapi_url}/api/tree").json()
    env_field = next(
        field for field in after_draft["root"]["fields"] if field["name"] == "env"
    )
    assert env_field["entries"] == []
    assert after_draft["unsaved_count"] == before["unsaved_count"]
    assert after_draft["history"] == before["history"]
    assert after_draft["preview"] == before["preview"]

    page.get_by_role("button", name="confirm add env entry").click()
    expect(page.get_by_role("button", name="remove entry TZ")).to_be_visible(
        timeout=5000
    )

    constrained_tree = build_form_tree(_ConstrainedKeyMappingSchema)
    with _serve_tree(constrained_tree) as base_url:
        page.goto(f"{base_url}/")
        page.get_by_role("button", name="add limits entry", exact=True).click()
        constrained_draft = page.get_by_label("new limits key")
        constrained_draft.fill("x")
        page.get_by_role("button", name="confirm add limits entry").click()

        expect(constrained_draft).to_have_value("x")
        expect(page.get_by_role("alert")).to_contain_text(
            "length must be >= 2", timeout=5000
        )
        describedby = constrained_draft.get_attribute("aria-describedby")
        assert describedby is not None
        expect(page.locator(f'[id="{describedby}"]')).to_contain_text(
            "length must be >= 2"
        )
        response = page.context.request.get(f"{base_url}/api/tree")
        limits = next(
            field
            for field in response.json()["root"]["fields"]
            if field["name"] == "limits"
        )
        assert limits["entries"] == []


def test_mapping_key_draft_supports_uuid_date_and_network_keys(page: Page) -> None:
    tree = build_form_tree(_TypedMappingKeySchema)

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_role("heading", name="_TypedMappingKeySchema")).to_be_visible(
            timeout=5000
        )

        cases = (
            ("uuid_labels", "b2f39b18-4f16-4f34-9a8d-a56a146e346c"),
            ("date_labels", "2026-07-10"),
            ("network_labels", "192.168.0.0/24"),
            ("route_labels", "[1,2]"),
            ("bare", "plain"),
        )
        for mapping_name, key in cases:
            page.get_by_role("button", name=f"add {mapping_name} entry").click()
            if mapping_name == "route_labels":
                expect(
                    page.get_by_role(
                        "button", name="confirm add route_labels entry"
                    )
                ).to_be_disabled()
            page.get_by_label(f"new {mapping_name} key").fill(key)
            page.get_by_role(
                "button", name=f"confirm add {mapping_name} entry"
            ).click()
            expect(page.get_by_text("1 entry", exact=True)).to_have_count(
                cases.index((mapping_name, key)) + 1,
                timeout=5000,
            )

        response = page.context.request.get(f"{base_url}/api/tree")
        fields = {field["name"]: field for field in response.json()["root"]["fields"]}
        assert fields["uuid_labels"]["entries"][0][0]["value"] == cases[0][1]
        assert fields["date_labels"]["entries"][0][0]["value"] == cases[1][1]
        assert fields["network_labels"]["entries"][0][0]["value"] == cases[2][1]
        route_key = fields["route_labels"]["entries"][0][0]
        assert route_key["kind"] == "sequence"
        assert [item["value"] for item in route_key["items"]] == [1, 2]
        assert fields["bare"]["entries"][0][0]["value"] == "plain"
        expect(
            page.locator('input[aria-label="entry key"][value="[1,2]"]')
        ).to_be_visible()
        expect(
            page.locator('input[aria-label="entry key"][value="plain"]')
        ).to_be_visible()


def test_mapping_key_finite_selector_disables_existing_choices(page: Page) -> None:
    tree = build_form_tree(_FiniteMappingKeySchema)

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_role("heading", name="_FiniteMappingKeySchema")).to_be_visible(
            timeout=5000
        )

        page.get_by_role("button", name="add enum_values entry").click()
        page.get_by_label("new enum_values key").click()
        expect(page.get_by_role("option", name="alpha")).to_be_disabled()
        expect(page.get_by_role("option", name="beta")).to_be_enabled()
        page.get_by_role("option", name="beta").click()
        page.get_by_role("button", name="confirm add enum_values entry").click()
        expect(page.get_by_role("button", name="remove entry beta")).to_be_visible(
            timeout=5000
        )

        page.get_by_role("button", name="add literal_values entry").click()
        page.get_by_label("new literal_values key").click()
        expect(page.get_by_role("option", name="taken")).to_be_disabled()
        expect(page.get_by_role("option", name="free")).to_be_enabled()
        page.get_by_role("option", name="free").click()
        page.get_by_role("button", name="confirm add literal_values entry").click()
        expect(page.get_by_role("button", name="remove entry free")).to_be_visible(
            timeout=5000
        )

        page.get_by_role("button", name="add bool_values entry").click()
        page.get_by_label("new bool_values key").click()
        expect(page.get_by_role("option", name="true")).to_be_disabled()
        page.get_by_role("option", name="false").click()
        page.get_by_role("button", name="confirm add bool_values entry").click()
        expect(page.get_by_role("button", name="remove entry false")).to_be_visible(
            timeout=5000
        )

        page.get_by_role("button", name="add nullable_literal_values entry").click()
        page.get_by_label("new nullable_literal_values key").click()
        page.get_by_role("option", name="null").click()
        page.get_by_role(
            "button", name="confirm add nullable_literal_values entry"
        ).click()
        expect(page.get_by_role("button", name="remove entry null")).to_be_visible(
            timeout=5000
        )

        page.get_by_role("button", name="add unsafe_literal_values entry").click()
        page.get_by_label("new unsafe_literal_values key").click()
        ambiguous_options = page.get_by_role(
            "option", name="9007199254740993", exact=True
        )
        expect(ambiguous_options).to_have_count(2)
        expect(ambiguous_options.nth(0)).to_be_disabled()
        expect(ambiguous_options.nth(1)).to_be_disabled()


def test_duplicate_mapping_key_rename_announces_field_error(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    _add_entry(page, "env", "key0")
    _add_entry(page, "env", "key1")

    key_inputs = page.locator('input[aria-label="entry key"]')
    first_key = key_inputs.nth(0)
    second_key = key_inputs.nth(1)
    expect(first_key).to_have_value("key0", timeout=5000)
    expect(second_key).to_have_value("key1", timeout=5000)

    second_key.fill("key0")
    page.get_by_role("button", name="confirm rename entry 2 key").click()

    expect(second_key).to_have_attribute("aria-invalid", "true", timeout=5000)
    describedby = second_key.get_attribute("aria-describedby")
    assert describedby is not None
    alert = page.locator(f'[id="{describedby}"]')
    expect(alert).to_have_attribute("role", "alert")
    expect(alert).to_contain_text("duplicate key 'key0'")

    second_key.fill("SECOND")
    expect(second_key).not_to_have_attribute("aria-invalid", "true")
    assert second_key.get_attribute("aria-describedby") is None
    page.get_by_role("button", name="confirm rename entry 2 key").click()
    expect(page.get_by_role("button", name="remove entry SECOND")).to_be_visible(
        timeout=5000
    )


def test_mapping_key_transport_failure_retains_input(
    page: Page, fastapi_url: str
) -> None:
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    _add_entry(page, "env", "key0")

    key_input = page.get_by_label("entry key").first
    expect(key_input).to_have_value("key0", timeout=5000)
    expect(page.get_by_role("button", name="remove entry key0")).to_be_visible()

    page.route(
        "**/api/mutations",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            json={"detail": "mutation backend unavailable"},
        ),
    )

    key_input.fill("TZ")
    page.get_by_role("button", name="confirm rename entry 1 key").click()

    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("HTTP 500", timeout=5000)
    expect(alert).to_contain_text("mutation backend unavailable")
    expect(key_input).to_have_value("TZ")
    expect(page.get_by_role("button", name="remove entry key0")).to_be_visible()


def test_submit_mapping_key_constraint_error_targets_entry_key_input(
    page: Page,
) -> None:
    tree = build_form_tree(_ConstrainedKeyMappingSchema, existing={"limits": {"x": 1}})

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(
            page.get_by_role("heading", name="_ConstrainedKeyMappingSchema")
        ).to_be_visible(timeout=5000)

        key_input = page.get_by_label("entry key").first
        expect(key_input).to_have_value("x", timeout=5000)

        page.get_by_role("button", name="Save").click()

        submit_errors = page.get_by_test_id("submit-errors")
        expect(submit_errors).to_contain_text("limits.0.key", timeout=5000)
        expect(submit_errors).to_contain_text(
            "String should have at least 2 characters"
        )
        expect(key_input).to_have_attribute("aria-invalid", "true")


def test_add_entry_uses_typed_draft_key_for_int_mapping(page: Page) -> None:
    tree = build_form_tree(_IntMappingSchema)

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_role("heading", name="_IntMappingSchema")).to_be_visible(
            timeout=5000
        )

        _add_entry(page, "ports", "0")

        key_input = page.get_by_label("entry key").first
        expect(key_input).to_have_value("0", timeout=5000)

        response = page.context.request.get(f"{base_url}/api/tree")
        body = response.json()
        ports_field = next(f for f in body["root"]["fields"] if f["name"] == "ports")
        assert len(ports_field["entries"]) == 1
        key_node, _value_node = ports_field["entries"][0]
        assert key_node["kind"] == "int"
        assert key_node["value"] == 0

        key_input.fill("443")
        page.get_by_role("button", name="confirm rename entry 1 key").click()

        response = page.context.request.get(f"{base_url}/api/tree")
        body = response.json()
        ports_field = next(f for f in body["root"]["fields"] if f["name"] == "ports")
        key_node, _value_node = ports_field["entries"][0]
        assert key_node["value"] == 443

        preview = page.get_by_test_id("tree-preview")
        expect(preview).to_contain_text("443", timeout=5000)
        preview_data = YAML(typ="safe").load(preview.inner_text())
        assert preview_data["ports"].keys() == {"443"}


def test_canonical_noop_mapping_key_rename_resyncs_editor(page: Page) -> None:
    tree = build_form_tree(_IntMappingSchema, existing={"ports": {1: "one"}})

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(page.get_by_role("heading", name="_IntMappingSchema")).to_be_visible(
            timeout=5000
        )

        key_input = page.get_by_label("entry key")
        rename = page.get_by_role("button", name="confirm rename entry 1 key")
        expect(key_input).to_have_value("1")
        expect(rename).to_be_disabled()

        key_input.fill("01")
        expect(rename).to_be_enabled()
        rename.click()

        response = page.context.request.get(f"{base_url}/api/tree")
        ports = next(
            field
            for field in response.json()["root"]["fields"]
            if field["name"] == "ports"
        )
        assert ports["entries"][0][0]["value"] == 1
        expect(key_input).to_have_value("1")
        expect(rename).to_be_disabled()


def test_unsupported_mapping_key_disables_add_and_announces_error(page: Page) -> None:
    tree = build_form_tree(_UnsupportedKeyMappingSchema)

    with _serve_tree(tree) as base_url:
        page.goto(f"{base_url}/")
        expect(
            page.get_by_role("heading", name="_UnsupportedKeyMappingSchema")
        ).to_be_visible(timeout=5000)

        add_button = page.get_by_role("button", name="add callbacks entry")
        expect(add_button).to_be_disabled()
        describedby = add_button.get_attribute("aria-describedby")
        assert describedby is not None
        alert = page.locator(f'[id="{describedby}"]')
        expect(alert).to_have_attribute("role", "alert")
        expect(alert).to_contain_text("No NodeBuilder registered")


def test_readonly_mapping_descendant_disables_structural_controls(
    page: Page, readonly_env_entry_url: str
) -> None:
    page.goto(f"{readonly_env_entry_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)

    key_input = page.get_by_label("entry key").first
    expect(key_input).to_have_value("LOCKED", timeout=5000)
    expect(key_input).to_be_disabled()

    expect(page.get_by_role("button", name="remove entry LOCKED")).to_be_disabled()
    expect(page.get_by_role("button", name="add env entry")).to_be_disabled()
