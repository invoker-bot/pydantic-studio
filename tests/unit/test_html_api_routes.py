"""Tests for the JSON API routes added in shadcn redesign Phase 1."""

from __future__ import annotations

import time as _time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from pydantic_studio import build_form_tree
from pydantic_studio.renderers.html import StudioServer
from pydantic_studio.session import SubmitResult
from pydantic_studio.variants import VariantRegistry, VariantSpec, build_variant_form_tree
from tests.html_helpers import studio_test_client

if TYPE_CHECKING:
    import pytest
    from fastapi import Request


class _Demo(BaseModel):
    name: str = Field(description="Service identifier")
    workers: int = 4


class _AliasRequired(BaseModel):
    api_key: str = Field(alias="api: key")


class _Profile(BaseModel):
    name: str = "alpha"
    role: str = "user"


class _WithProfile(BaseModel):
    profile: _Profile = Field(default_factory=_Profile)
    workers: int = 4


class _WithTags(BaseModel):
    tags: list[str] = Field(default_factory=list)


class _RootEmail(BaseModel):
    address: str = "ops@example.com"


class _RootSlack(BaseModel):
    channel: str = "#ops"


class _RootRequiredSlack(BaseModel):
    channel: str


class _WithNonFiniteFloat(BaseModel):
    value: float = float("nan")


class _WithFragileExcludeIf(BaseModel):
    name: str = "alpha"
    count: int | None = Field(default=None, exclude_if=lambda value: value > 0)


class _WithAnyPayload(BaseModel):
    payload: Any = None


class _WithSecret(BaseModel):
    api_key: SecretStr = SecretStr("default-api-secret")


class _WithUnsupportedCallbackList(BaseModel):
    callbacks: list[Callable[[], None]]


class _WithUnsupportedCallbacks(BaseModel):
    callbacks: dict[str, Callable[[], None]]


class _WithUnsupportedCallbackKeys(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    callbacks: dict[Callable[[], None], str]


class _WithIntPorts(BaseModel):
    ports: dict[int, int] = Field(default_factory=dict)


class _ApiStructuredSeed(BaseModel):
    ports: dict[int, int] = Field(default_factory=dict)


class _WithStructuredUnion(BaseModel):
    value: str | _ApiStructuredSeed = "seeded"


class _WithUnsupportedUnion(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    value: int | Callable[[int], int] = 1


def _client(existing: dict | None = None) -> TestClient:
    tree = build_form_tree(_Demo, existing=existing)
    server = StudioServer(tree=tree, save_path=None)
    return studio_test_client(server)


def _server_and_client(
    existing: dict | None = None,
) -> tuple[StudioServer, TestClient]:
    """Like ``_client``, but also returns the StudioServer so tests can
    assert side-effects on ``server.submitted`` / ``server.cancelled`` /
    ``server.last_heartbeat_ts``.
    """
    tree = build_form_tree(_Demo, existing=existing)
    server = StudioServer(tree=tree, save_path=None)
    return server, studio_test_client(server)


def test_state_changing_routes_require_csrf_token() -> None:
    server = StudioServer(tree=build_form_tree(_Demo, existing={"name": "before"}))
    client = TestClient(server.app)

    requests = (
        ("post", "/api/mutations", {"op": "set_value", "path": "name", "value": "after"}),
        ("post", "/api/submit", None),
        ("post", "/api/cancel", None),
        ("get", "/api/heartbeat", None),
    )
    for method, path, payload in requests:
        response = client.request(method, path, json=payload)
        assert response.status_code == 403
        assert response.json() == {"detail": "missing or invalid CSRF token"}

    assert server.tree.to_python()["name"] == "before"
    assert server.session.outcome is None
    assert server.last_heartbeat_ts is None


def test_api_tree_and_mutation_responses_never_expose_existing_secrets() -> None:
    server = StudioServer(
        tree=build_form_tree(
            _WithSecret,
            existing={"api_key": SecretStr("existing-api-secret")},
        )
    )
    client = studio_test_client(server)

    initial = client.get("/api/tree")
    mutation = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "api_key", "value": "replacement-secret"},
    )

    assert initial.status_code == 200
    assert mutation.status_code == 200
    for response in (initial, mutation):
        body = response.json()
        encoded = response.text
        assert "existing-api-secret" not in encoded
        assert "default-api-secret" not in encoded
        assert "replacement-secret" not in encoded
        tree_payload = body.get("tree", body)
        field = tree_payload["root"]["fields"][0]
        assert field["value"] is None
        assert field["default"] is None
        assert field["has_value"] is True
        assert "existing-api-secret" not in tree_payload["preview"]
        assert "replacement-secret" not in tree_payload["preview"]
    assert server.tree.root.fields[0].value == "replacement-secret"


def test_csrf_and_reveal_switches_are_independent() -> None:
    for csrf_protection in (False, True):
        for reveal_secrets in (False, True):
            server = StudioServer(
                tree=build_form_tree(
                    _WithSecret,
                    existing={"api_key": SecretStr("switch-secret")},
                ),
                csrf_protection=csrf_protection,
                reveal_secrets=reveal_secrets,
            )
            raw_client = TestClient(server.app)

            without_token = raw_client.post(
                "/api/mutations",
                json={"op": "set_value", "path": "api_key", "value": "updated"},
            )
            assert without_token.status_code == (403 if csrf_protection else 200)

            response = studio_test_client(server).get("/api/tree")
            field = response.json()["root"]["fields"][0]
            if reveal_secrets:
                assert field["value"] == (
                    "switch-secret" if csrf_protection else "updated"
                )
                assert "has_value" not in field
            else:
                assert field["value"] is None
                assert field["default"] is None
                assert field["has_value"] is True


def test_async_request_guard_can_reject_before_mutation() -> None:
    from fastapi import HTTPException

    async def reject_request(_request: Request) -> None:
        raise HTTPException(status_code=401, detail="host authentication required")

    server = StudioServer(
        tree=build_form_tree(_Demo, existing={"name": "before"}),
        request_guard=reject_request,
    )
    response = studio_test_client(server).post(
        "/api/mutations",
        headers={"X-Pydantic-Studio-CSRF": server.csrf_token},
        json={"op": "set_value", "path": "name", "value": "after"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "host authentication required"}
    assert server.tree.to_python()["name"] == "before"
    assert server.tree.snapshots == []


def test_invalid_csrf_is_rejected_before_state_or_body_inspection() -> None:
    server = StudioServer(tree=build_form_tree(_Demo, existing={"name": "before"}))
    client = TestClient(server.app)
    before = server.tree.model_dump_json(exclude={"schema_class"})
    server.expired = True

    responses = (
        client.post(
            "/api/mutations",
            headers={"X-Pydantic-Studio-CSRF": "invalid"},
            content=b"not-json",
        ),
        client.post("/api/submit", headers={"X-Pydantic-Studio-CSRF": "invalid"}),
        client.post("/api/cancel", headers={"X-Pydantic-Studio-CSRF": "invalid"}),
        client.get("/api/heartbeat", headers={"X-Pydantic-Studio-CSRF": "invalid"}),
    )

    assert [response.status_code for response in responses] == [403, 403, 403, 403]
    assert all(
        response.json() == {"detail": "missing or invalid CSRF token"}
        for response in responses
    )
    assert server.tree.model_dump_json(exclude={"schema_class"}) == before
    assert server.tree.snapshots == []
    assert server.session.outcome is None
    assert server.last_heartbeat_ts is None
    assert server.expired is True


def test_csrf_token_uses_constant_time_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_studio.renderers.html import security

    compared: list[tuple[bytes, bytes]] = []

    def compare_digest(supplied: bytes, expected: bytes) -> bool:
        compared.append((supplied, expected))
        return True

    monkeypatch.setattr(security.secrets, "compare_digest", compare_digest)
    server = StudioServer(tree=build_form_tree(_Demo))
    response = studio_test_client(server).get(
        "/api/heartbeat", headers={"X-Pydantic-Studio-CSRF": "candidate"}
    )

    assert response.status_code == 200
    assert compared == [(b"candidate", server.csrf_token.encode())]


def test_non_ascii_raw_csrf_header_is_rejected_without_heartbeat_state_change() -> None:
    server = StudioServer(tree=build_form_tree(_Demo, existing={"name": "before"}))
    before = server.tree.model_dump_json(exclude={"schema_class"})
    client = TestClient(server.app, raise_server_exceptions=False)

    response = client.get(
        "/api/heartbeat",
        headers=[(b"x-pydantic-studio-csrf", b"\xff")],
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "missing or invalid CSRF token"}
    assert server.tree.model_dump_json(exclude={"schema_class"}) == before
    assert server.tree.snapshots == []
    assert server.session.outcome is None
    assert server.last_heartbeat_ts is None


def test_empty_and_valid_csrf_headers_keep_exact_rejection_and_success_contracts() -> None:
    server = StudioServer(tree=build_form_tree(_Demo))
    client = TestClient(server.app)

    empty = client.get(
        "/api/heartbeat",
        headers=[(b"x-pydantic-studio-csrf", b"")],
    )
    valid = client.get(
        "/api/heartbeat",
        headers=[
            (b"x-pydantic-studio-csrf", server.csrf_token.encode("ascii"))
        ],
    )

    assert empty.status_code == 403
    assert empty.json() == {"detail": "missing or invalid CSRF token"}
    assert valid.status_code == 200
    assert valid.json() == {"ok": True}
    assert server.last_heartbeat_ts is not None


def test_disabling_csrf_preserves_legacy_api_but_not_request_guard() -> None:
    from fastapi import HTTPException

    guarded_paths: list[str] = []

    def guard(request: Request) -> None:
        guarded_paths.append(request.url.path)
        if request.url.path == "/api/cancel":
            raise HTTPException(status_code=401, detail="not authenticated")

    server = StudioServer(
        tree=build_form_tree(_Demo, existing={"name": "before"}),
        csrf_protection=False,
        request_guard=guard,
    )
    client = TestClient(server.app)

    mutation = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "after"},
    )
    cancel = client.post("/api/cancel")

    assert mutation.status_code == 200
    assert server.tree.to_python()["name"] == "after"
    assert cancel.status_code == 401
    assert guarded_paths == ["/api/mutations", "/api/cancel"]


def test_sync_request_guard_runs_for_shell_and_tree_routes() -> None:
    guarded_paths: list[str] = []

    def guard(request: Request) -> None:
        guarded_paths.append(request.url.path)

    server = StudioServer(tree=build_form_tree(_Demo), request_guard=guard)
    client = studio_test_client(server)

    assert client.get("/").status_code == 200
    assert client.get("/api/tree").status_code == 200
    assert guarded_paths == ["/", "/api/tree"]


def test_api_tree_returns_json_with_schema_and_root() -> None:
    client = _client({"name": "alpha", "workers": 8})
    response = client.get("/api/tree")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["schema_name"].endswith("_Demo")
    assert body["root"]["kind"] == "group"
    names = {f["name"] for f in body["root"]["fields"]}
    assert {"name", "workers"} <= names


def test_api_tree_returns_json_for_non_finite_float_defaults() -> None:
    tree = build_form_tree(_WithNonFiniteFloat)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.get("/api/tree")

    assert response.status_code == 200
    body = response.json()
    value = next(f for f in body["root"]["fields"] if f["name"] == "value")
    assert value["value"] == "NaN"
    assert value["default"] == "NaN"


def test_api_tree_reports_unsupported_empty_mapping_key_without_mutating_tree() -> None:
    tree = build_form_tree(_WithUnsupportedCallbackKeys)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)
    before = tree.model_dump_json(exclude={"schema_class"})
    cursor = tree.cursor

    response = client.get("/api/tree")

    assert response.status_code == 200
    callbacks = next(
        field for field in response.json()["root"]["fields"] if field["name"] == "callbacks"
    )
    assert callbacks["entries"] == []
    assert callbacks["key_descriptor"] is None
    assert "No NodeBuilder registered" in callbacks["key_descriptor_error"]
    assert "collections.abc.Callable[[], None]" in callbacks["key_descriptor_error"]
    assert tree.snapshots == []
    assert tree.cursor == cursor
    assert tree.model_dump_json(exclude={"schema_class"}) == before


def test_api_tree_exception_returns_json_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_studio.renderers.html import routes

    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def broken_tree_payload(_server: StudioServer) -> dict[str, object]:
        raise RuntimeError("tree backend unavailable")

    monkeypatch.setattr(routes, "_tree_payload", broken_tree_payload)
    response = studio_test_client(server, raise_server_exceptions=False).get("/api/tree")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "tree load failed: tree backend unavailable"}


def test_api_mutations_accept_non_finite_float_wire_strings() -> None:
    tree = build_form_tree(_WithNonFiniteFloat)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "value", "value": "Infinity"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {"ok": True, "errors": []}
    value = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "value")
    assert value["value"] == "Infinity"


def test_api_tree_includes_unsaved_count() -> None:
    client = _client({"name": "alpha"})
    body = client.get("/api/tree").json()
    assert body["unsaved_count"] == 0


def test_api_mutations_set_value_returns_updated_tree() -> None:
    client = _client({"name": "before", "workers": 4})
    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "after"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["validation"] == {"ok": True, "errors": []}
    name_field = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "after"


def test_api_mutations_output_type_error_returns_validation_envelope() -> None:
    tree = build_form_tree(_WithFragileExcludeIf)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "after"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {"ok": True, "errors": []}
    assert body["validation"]["ok"] is False
    assert any(
        "'>' not supported" in error["message"]
        for error in body["validation"]["errors"]
    )
    name_field = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "after"


def test_api_mutations_tree_payload_exception_returns_json_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_studio.renderers.html import routes

    tree = build_form_tree(_Demo, existing={"name": "before", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def broken_tree_payload(_server: StudioServer) -> dict[str, object]:
        raise RuntimeError("tree backend unavailable")

    monkeypatch.setattr(routes, "_tree_payload", broken_tree_payload)
    response = studio_test_client(server, raise_server_exceptions=False).post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "after"},
    )

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "detail": "mutation response failed: tree backend unavailable"
    }


def test_api_mutations_validation_failure_returns_unchanged_tree() -> None:
    client = _client({"name": "alpha", "workers": 4})
    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "workers", "value": "not-an-int"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["validation"]["ok"] is False
    workers_field = next(
        f for f in body["tree"]["root"]["fields"] if f["name"] == "workers"
    )
    assert workers_field["value"] == 4


def test_api_mutations_unknown_op_returns_400() -> None:
    client = _client({"name": "alpha"})
    response = client.post(
        "/api/mutations", json={"op": "nuke", "path": "name"}
    )
    assert response.status_code == 400
    body = response.json()
    assert "nuke" in body["detail"]


def test_api_mutations_missing_op_returns_400() -> None:
    client = _client({"name": "alpha"})
    response = client.post(
        "/api/mutations", json={"path": "name", "value": "beta"}
    )
    assert response.status_code == 400
    assert "op is required" in response.json()["detail"]


def test_api_mutations_non_string_op_returns_400() -> None:
    client = _client({"name": "alpha"})
    response = client.post(
        "/api/mutations", json={"op": 123, "path": "name", "value": "beta"}
    )
    assert response.status_code == 400
    assert "op must be a string" in response.json()["detail"]


def test_api_mutations_non_object_request_returns_400() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post("/api/mutations", json=["set_value", "name"])

    assert response.status_code == 400
    assert "JSON object" in response.json()["detail"]


def test_api_mutations_invalid_json_returns_400() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        content=b"{not-json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400
    assert "invalid JSON" in response.json()["detail"]


def test_api_mutations_missing_required_argument_returns_400() -> None:
    client = _client({"name": "alpha", "workers": 4})

    response = client.post(
        "/api/mutations",
        json={"op": "remove_item", "path": "name"},
    )

    assert response.status_code == 400
    assert "index is required" in response.json()["detail"]


def test_api_mutations_bad_numeric_argument_returns_400() -> None:
    client = _client({"name": "alpha", "workers": 4})

    response = client.post(
        "/api/mutations",
        json={"op": "remove_item", "path": "name", "index": "nan"},
    )

    assert response.status_code == 400
    assert "mutation failed" in response.json()["detail"]


def test_api_mutations_non_string_path_returns_400() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": None, "value": "beta"},
    )

    assert response.status_code == 400
    assert "path must be a string" in response.json()["detail"]


def test_api_mutations_missing_path_returns_400() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "value": "beta"},
    )

    assert response.status_code == 400
    assert "path is required" in response.json()["detail"]


def test_api_mutations_missing_set_value_payload_returns_400() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name"},
    )

    assert response.status_code == 400
    assert "value is required" in response.json()["detail"]


def test_api_mutations_add_entry_with_unsupported_value_type_returns_validation_error() -> None:
    tree = build_form_tree(_WithUnsupportedCallbacks)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={
            "op": "add_entry",
            "path": "callbacks",
            "key": "startup",
            "value": "noop",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert any(
        "No NodeBuilder registered" in error
        for error in body["mutation_result"]["errors"]
    )
    callbacks = server.tree.root.find("callbacks")
    assert callbacks is not None
    assert callbacks.entries == []


def test_api_mutations_set_value_with_unsupported_sequence_item_returns_validation_error() -> None:
    tree = build_form_tree(_WithUnsupportedCallbackList)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "callbacks", "value": ["noop"]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert any(
        "No NodeBuilder registered" in error
        for error in body["mutation_result"]["errors"]
    )
    callbacks = server.tree.root.find("callbacks")
    assert callbacks is not None
    assert callbacks.items == []


def test_api_mutations_set_value_with_unsupported_mapping_value_returns_validation_error() -> None:
    tree = build_form_tree(_WithUnsupportedCallbacks)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={
            "op": "set_value",
            "path": "callbacks",
            "value": {"startup": "noop"},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert any(
        "No NodeBuilder registered" in error
        for error in body["mutation_result"]["errors"]
    )
    callbacks = server.tree.root.find("callbacks")
    assert callbacks is not None
    assert callbacks.entries == []


def test_api_set_value_duplicate_coerced_mapping_keys_returns_validation_error() -> None:
    tree = build_form_tree(_WithIntPorts)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={
            "op": "set_value",
            "path": "ports",
            "value": {"80": "8080", "080": "9090"},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert body["mutation_result"]["errors"] == ["duplicate key 80 after coercion"]
    ports = server.tree.root.find("ports")
    assert ports is not None
    assert ports.entries == []


def test_api_rename_key_validation_error_targets_entry_key_path() -> None:
    tree = build_form_tree(_WithIntPorts, existing={"ports": {80: 1, 81: 2}})
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "rename_key", "path": "ports", "index": 1, "new_key": "80"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {"ok": False, "errors": ["duplicate key 80"]}
    assert body["validation"]["errors"][0] == {
        "path": "ports.1.key",
        "message": "duplicate key 80",
    }


def test_api_select_variant_duplicate_coerced_mapping_keys_returns_validation_error() -> None:
    tree = build_form_tree(_WithStructuredUnion)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={
            "op": "select_variant",
            "path": "value",
            "variant_index": 1,
            "seed": {"ports": {"80": "8080", "080": "9090"}},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert body["mutation_result"]["errors"] == ["duplicate key 80 after coercion"]
    value = server.tree.root.find("value")
    assert value is not None
    assert value.selected_index == 0
    assert value.selected.value == "seeded"


def test_api_mutations_set_value_with_unsupported_union_variant_returns_validation_error() -> None:
    tree = build_form_tree(_WithUnsupportedUnion)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "value", "value": "not-an-int"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert any(
        "No NodeBuilder registered" in error
        for error in body["mutation_result"]["errors"]
    )
    value = server.tree.root.find("value")
    assert value is not None
    assert value.selected_index == 0
    assert value.selected.value == 1


def test_api_submit_marks_server_submitted_and_returns_ok() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    response = client.post("/api/submit")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert server.submitted is True


def test_api_mutations_after_submit_are_rejected_without_mutating() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    assert client.post("/api/submit").status_code == 200

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "beta"},
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "session already submitted"}
    assert server.tree.root.find("name").value == "alpha"
    assert server.submitted is True


def test_api_submit_validation_failure_returns_400_with_errors() -> None:
    # Required field 'name' deliberately unset
    server, client = _server_and_client()
    response = client.post("/api/submit")
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert body["errors"]
    assert server.submitted is False


def test_api_submit_validation_failure_uses_form_error_paths() -> None:
    tree = build_form_tree(_AliasRequired)
    server = StudioServer(tree=tree, save_path=None)
    response = studio_test_client(server).post("/api/submit")

    assert response.status_code == 400
    assert response.json() == {
        "ok": False,
        "errors": [{"path": "api_key", "message": "Field required"}],
    }
    assert server.submitted is False


def test_api_submit_output_type_error_returns_400_with_errors() -> None:
    tree = build_form_tree(_WithFragileExcludeIf)
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post("/api/submit")

    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert any(
        "'>' not supported" in error["message"]
        for error in body["errors"]
    )
    assert server.submitted is False


def test_api_submit_after_cancel_returns_conflict_without_changing_outcome() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    assert client.post("/api/cancel").status_code == 200

    response = client.post("/api/submit")

    assert response.status_code == 409
    assert response.json() == {"detail": "session already cancelled"}
    assert server.cancelled is True
    assert server.submitted is False


def test_api_submit_preserves_errors_without_paths() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def submit_pathless_error() -> SubmitResult:
        return SubmitResult(ok=False, errors=("model-level failure",), paths=())

    server.session.submit = submit_pathless_error
    response = studio_test_client(server).post("/api/submit")

    assert response.status_code == 400
    assert response.json() == {
        "ok": False,
        "errors": [{"path": "", "message": "model-level failure"}],
    }


def test_api_submit_validation_fallback_exception_returns_json_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_studio.renderers.html import serialize

    def broken_validation_envelope(_tree) -> dict[str, object]:
        raise RuntimeError("validation backend unavailable")

    monkeypatch.setattr(serialize, "validation_envelope", broken_validation_envelope)
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def submit_without_errors() -> SubmitResult:
        return SubmitResult(ok=False, errors=(), paths=())

    server.session.submit = submit_without_errors
    response = studio_test_client(server, raise_server_exceptions=False).post("/api/submit")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "detail": "submit response failed: validation backend unavailable"
    }


def test_api_submit_exception_returns_json_detail() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def broken_submit() -> SubmitResult:
        raise RuntimeError("submit backend unavailable")

    server.session.submit = broken_submit
    response = studio_test_client(server, raise_server_exceptions=False).post("/api/submit")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "submit failed: submit backend unavailable"}
    assert server.submitted is False


def test_api_cancel_marks_server_cancelled() -> None:
    server, client = _server_and_client({"name": "x"})
    response = client.post("/api/cancel")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert server.cancelled is True


def test_api_cancel_after_submit_returns_conflict_without_changing_outcome() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    assert client.post("/api/submit").status_code == 200

    response = client.post("/api/cancel")

    assert response.status_code == 409
    assert response.json() == {"detail": "session already submitted"}
    assert server.submitted is True
    assert server.cancelled is False


def test_api_mutations_after_cancel_are_rejected_without_mutating() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    assert client.post("/api/cancel").status_code == 200

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "beta"},
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "session already cancelled"}
    assert server.tree.root.find("name").value == "alpha"
    assert server.cancelled is True


def test_api_cancel_exception_returns_json_detail() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)

    def broken_cancel() -> None:
        raise RuntimeError("cancel backend unavailable")

    server.session.cancel = broken_cancel
    response = studio_test_client(server, raise_server_exceptions=False).post("/api/cancel")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "cancel failed: cancel backend unavailable"}
    assert server.cancelled is False


def test_api_heartbeat_returns_ok_and_records_timestamp() -> None:
    server, client = _server_and_client({"name": "x"})
    before = _time.monotonic()
    response = client.get("/api/heartbeat")
    after = _time.monotonic()
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert before <= server.last_heartbeat_ts <= after


def test_expired_server_state_changing_routes_report_expiration() -> None:
    server, client = _server_and_client({"name": "alpha", "workers": 4})
    server.expire()

    responses = (
        client.post(
            "/api/mutations",
            json={"op": "set_value", "path": "name", "value": "beta"},
        ),
        client.post("/api/submit"),
        client.post("/api/cancel"),
        client.get("/api/heartbeat"),
    )

    for response in responses:
        assert response.status_code == 409
        assert response.json() == {"detail": "session expired"}
    assert client.get("/api/tree").status_code == 200
    assert server.tree.root.find("name").value == "alpha"
    assert server.session.cancelled
    assert server.last_heartbeat_ts is None


def test_studio_server_exposes_session_and_compat_flags() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    assert server.session.tree is tree
    assert server.submitted is False
    assert server.cancelled is False

    response = studio_test_client(server).post("/api/submit")
    assert response.status_code == 200
    assert server.session.submitted is True
    assert server.submitted is True
    assert server.cancelled is False


def test_api_cancel_uses_session_outcome() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None)
    response = studio_test_client(server).post("/api/cancel")
    assert response.status_code == 200
    assert server.session.cancelled is True
    assert server.cancelled is True


def test_api_tree_includes_readonly_paths() -> None:
    """The server's readonly_paths reach the SPA via /api/tree — the
    frontend renders those fields inside a disabled fieldset."""
    from pydantic import BaseModel

    from pydantic_studio import build_form_tree
    from pydantic_studio.renderers.html.server import StudioServer

    class _S(BaseModel):
        path: str = "x"
        name: str = "y"

    server = StudioServer(
        tree=build_form_tree(_S), save_path=None, readonly_paths={"path"}
    )
    client = studio_test_client(server)
    payload = client.get("/api/tree").json()
    assert payload["readonly_paths"] == ["path"]


def test_api_tree_disables_readonly_undo_when_next_snapshot_changes_readonly_path() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    assert tree.set_value("name", "beta").ok is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    payload = client.get("/api/tree").json()

    assert payload["history"] == {"can_undo": False, "can_redo": False}


def test_api_tree_disables_readonly_undo_for_lossless_any_snapshot_state() -> None:
    initial = {1: "integer key", "1": "string key"}
    changed = {1: "changed integer", "1": "changed string"}
    tree = build_form_tree(_WithAnyPayload, existing={"payload": initial})
    assert tree.set_value("payload", changed).ok is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"payload"})
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.get("/api/tree")

    assert response.status_code == 200
    assert response.json()["history"] == {"can_undo": False, "can_redo": False}


def test_api_tree_readonly_history_supports_local_schema_classes() -> None:
    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        child: LocalChild = Field(default_factory=LocalChild)

    tree = build_form_tree(LocalConfig)
    assert tree.set_value("child.token", "edited").ok is True
    server = StudioServer(
        tree=tree,
        save_path=None,
        readonly_paths={"child.token"},
    )
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.get("/api/tree")

    assert response.status_code == 200
    assert response.json()["history"] == {"can_undo": False, "can_redo": False}


def test_api_tree_disables_readonly_redo_when_next_snapshot_changes_readonly_path() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    assert tree.set_value("name", "beta").ok is True
    assert tree.undo() is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    payload = client.get("/api/tree").json()

    assert payload["history"] == {"can_undo": False, "can_redo": False}


def test_api_mutations_tree_includes_readonly_paths() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "workers", "value": 8},
    )

    assert response.status_code == 200
    assert response.json()["tree"]["readonly_paths"] == ["name"]


def test_api_mutations_reject_readonly_path_without_mutating() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "name", "value": "beta"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["name is read-only — value is managed by the caller"],
    }
    assert body["validation"]["errors"][0] == {
        "path": "name",
        "message": "name is read-only — value is managed by the caller",
    }
    assert server.tree.root.find("name").value == "alpha"
    name_field = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "alpha"


def test_api_mutations_reject_readonly_descendant_without_mutating() -> None:
    tree = build_form_tree(_WithProfile)
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"profile"})
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "profile.name", "value": "beta"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["profile.name is read-only — value is managed by the caller"],
    }
    assert server.tree.root.find("profile").find("name").value == "alpha"


def test_api_mutations_reject_bracket_form_readonly_path_without_mutating() -> None:
    tree = build_form_tree(_WithTags, existing={"tags": ["locked", "free"]})
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"tags[0]"})
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={"op": "set_value", "path": "tags.0", "value": "edited"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["tags.0 is read-only — value is managed by the caller"],
    }
    assert server.tree.root.find("tags").items[0].value == "locked"


def test_api_mutations_reject_root_variant_switch_when_any_path_is_readonly() -> None:
    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=_RootEmail),
                VariantSpec(id="slack", model=_RootSlack),
            ]
        ),
        selected_id="email",
    )
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"address"})
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={"op": "select_root_variant", "variant_id": "slack"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["root variant is read-only — value is managed by the caller"],
    }
    assert body["validation"]["errors"][0] == {
        "path": "",
        "message": "root variant is read-only — value is managed by the caller",
    }
    assert server.tree.schema_class is _RootEmail
    assert server.tree.variant is not None
    assert server.tree.variant.selected_id == "email"
    assert server.tree.root.find("address").value == "ops@example.com"
    assert server.tree.root.find("channel") is None


def test_api_mutations_reject_readonly_undo_without_mutating() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    assert tree.set_value("name", "beta").ok is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    response = client.post("/api/mutations", json={"op": "undo"})

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["undo would modify read-only path 'name'"],
    }
    assert body["validation"]["errors"][0] == {
        "path": "",
        "message": "undo would modify read-only path 'name'",
    }
    assert server.tree.root.find("name").value == "beta"
    name_field = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "beta"
    assert body["tree"]["history"] == {"can_undo": False, "can_redo": False}


def test_api_mutations_reject_readonly_undo_for_lossless_any_snapshot_state() -> None:
    initial = {1: "integer key", "1": "string key"}
    changed = {1: "changed integer", "1": "changed string"}
    tree = build_form_tree(_WithAnyPayload, existing={"payload": initial})
    assert tree.set_value("payload", changed).ok is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"payload"})
    client = studio_test_client(server, raise_server_exceptions=False)

    response = client.post("/api/mutations", json={"op": "undo"})

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["undo would modify read-only path 'payload'"],
    }
    assert server.tree.root.find("payload").value == changed
    assert body["tree"]["history"] == {"can_undo": False, "can_redo": False}


def test_api_mutations_reject_readonly_redo_without_mutating() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    assert tree.set_value("name", "beta").ok is True
    assert tree.undo() is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    response = client.post("/api/mutations", json={"op": "redo"})

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {
        "ok": False,
        "errors": ["redo would modify read-only path 'name'"],
    }
    assert server.tree.root.find("name").value == "alpha"
    name_field = next(f for f in body["tree"]["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "alpha"
    assert body["tree"]["history"] == {"can_undo": False, "can_redo": False}


def test_api_mutations_allows_readonly_undo_when_path_is_unchanged() -> None:
    tree = build_form_tree(_Demo, existing={"name": "alpha", "workers": 4})
    assert tree.set_value("workers", 8).ok is True
    server = StudioServer(tree=tree, save_path=None, readonly_paths={"name"})
    client = studio_test_client(server)

    response = client.post("/api/mutations", json={"op": "undo"})

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"] == {"ok": True, "errors": []}
    assert server.tree.root.find("name").value == "alpha"
    assert server.tree.root.find("workers").value == 4


def test_api_mutations_root_variant_validation_error_uses_root_path() -> None:
    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=_RootEmail),
                VariantSpec(id="slack", model=_RootRequiredSlack),
            ]
        ),
        selected_id="email",
    )
    server = StudioServer(tree=tree, save_path=None)
    client = studio_test_client(server)

    response = client.post(
        "/api/mutations",
        json={
            "op": "select_root_variant",
            "variant_id": "slack",
            "path": None,
            "seed": {"channel": None},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["mutation_result"]["ok"] is False
    assert body["validation"]["errors"][0]["path"] == ""
    assert "channel: value is required" in body["validation"]["errors"][0]["message"]
    assert tree.schema_class is _RootEmail
    assert tree.root.find("address") is not None
    assert tree.root.find("channel") is None


def test_run_html_app_signature_matches_run_app_contract() -> None:
    """run_html_app mirrors the TUI session contract: readonly_paths in,
    EditOutcome out — `hft config gen/edit --web` depends on it."""
    import inspect

    from pydantic_studio.renderers.html.server import run_html_app

    signature = inspect.signature(run_html_app)
    assert "readonly_paths" in signature.parameters
    assert signature.parameters["csrf_protection"].default is True
    assert signature.parameters["reveal_secrets"].default is False
    assert signature.parameters["request_guard"].default is None


def test_legacy_form_routes_are_not_registered() -> None:
    """The web renderer is now the React SPA plus JSON API only."""
    client = _client({"name": "alpha", "workers": 4})

    for method, path in (
        ("post", "/field/name"),
        ("post", "/seq/tags/add"),
        ("post", "/map/env/add"),
        ("post", "/union/notifier/select"),
        ("post", "/submit"),
        ("post", "/cancel"),
        ("get", "/heartbeat"),
    ):
        response = getattr(client, method)(path)
        assert response.status_code == 404, path
