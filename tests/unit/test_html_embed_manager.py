"""StudioEmbedManager — multi-session embed layer on top of StudioServer."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from pydantic_studio import EditSession, build_form_tree
from pydantic_studio.renderers.html import StudioEmbedManager, mount_embed_app
from tests.html_helpers import csrf_headers


class _Schema(BaseModel):
    name: str = "alpha"
    workers: int = 4


def _session_headers(manager: StudioEmbedManager, session_id: str) -> dict[str, str]:
    server, _route = manager._sessions[session_id]
    return csrf_headers(server)


def test_create_session_isolates_two_concurrent_sessions() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid_a = manager.create_session(tree=build_form_tree(_Schema))
    sid_b = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)

    resp_a = client.post(
        f"/s/{sid_a}/api/mutations",
        headers=_session_headers(manager, sid_a),
        json={"op": "set_value", "path": "name", "value": "from-a"},
    )
    assert resp_a.status_code == 200

    tree_a = client.get(f"/s/{sid_a}/api/tree").json()
    tree_b = client.get(f"/s/{sid_b}/api/tree").json()
    name_field_a = next(f for f in tree_a["root"]["fields"] if f["name"] == "name")
    name_field_b = next(f for f in tree_b["root"]["fields"] if f["name"] == "name")
    assert name_field_a["value"] == "from-a"
    assert name_field_b["value"] == "alpha"


def test_session_base_path_carries_full_external_prefix() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)

    index = client.get(f"/s/{sid}/")
    assert index.status_code == 200
    assert f'"basePath": "/config-studio/s/{sid}"' in index.text
    assert f'"sessionId": "{sid}"' in index.text


def test_mount_embed_app_mounts_manager_onto_host_at_prefix() -> None:
    host = FastAPI()
    manager = mount_embed_app(host, "/config-studio")
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(host)

    resp = client.get(f"/config-studio/s/{sid}/api/tree")
    assert resp.status_code == 200
    assert resp.json()["root"]["kind"] == "group"


def test_mount_embed_app_rejects_host_without_mount() -> None:
    class _NoMount:
        pass

    with pytest.raises(TypeError, match="mount"):
        mount_embed_app(_NoMount(), "/config-studio")


def test_get_session_returns_edit_session_usable_while_active() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid = manager.create_session(tree=build_form_tree(_Schema))

    session = manager.get_session(sid)
    assert isinstance(session, EditSession)
    assert session.outcome is None
    instance = session.tree.to_instance()
    assert instance.name == "alpha"


def test_close_session_removes_route_and_404s() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)

    assert client.get(f"/s/{sid}/api/tree").status_code == 200
    manager.close_session(sid)
    assert client.get(f"/s/{sid}/api/tree").status_code == 404


def test_get_outcome_is_none_until_submit_then_reopen_resets_it() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)

    assert manager.get_outcome(sid) is None

    submit_resp = client.post(
        f"/s/{sid}/api/submit", headers=_session_headers(manager, sid)
    )
    assert submit_resp.status_code == 200
    outcome = manager.get_outcome(sid)
    assert outcome is not None
    assert outcome.submitted

    # Terminal outcome -> mutations 409 (host business validation failed,
    # host must reopen to let the user keep editing).
    mutation_resp = client.post(
        f"/s/{sid}/api/mutations",
        headers=_session_headers(manager, sid),
        json={"op": "set_value", "path": "name", "value": "still-editing"},
    )
    assert mutation_resp.status_code == 409

    manager.reopen_session(sid)
    assert manager.get_outcome(sid) is None

    mutation_resp = client.post(
        f"/s/{sid}/api/mutations",
        headers=_session_headers(manager, sid),
        json={"op": "set_value", "path": "name", "value": "still-editing"},
    )
    assert mutation_resp.status_code == 200


def test_idle_ttl_sweep_closes_abandoned_sessions() -> None:
    manager = StudioEmbedManager("/config-studio", idle_ttl_seconds=1.0)
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)
    client.get(
        f"/s/{sid}/api/heartbeat", headers=_session_headers(manager, sid)
    )

    # Fresh heartbeat -> sweep is a no-op.
    manager.sweep_idle_sessions()
    assert client.get(f"/s/{sid}/api/tree").status_code == 200

    # Force the recorded heartbeat into the past so the TTL has elapsed.
    server, _route = manager._sessions[sid]
    server.last_heartbeat_ts -= 10.0
    manager.sweep_idle_sessions()
    assert client.get(f"/s/{sid}/api/tree").status_code == 404


def test_idle_ttl_sweep_expires_never_opened_session_from_creation_time() -> None:
    manager = StudioEmbedManager("/config-studio", idle_ttl_seconds=1.0)
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)
    server, _route = manager._sessions[sid]
    server.created_at_ts = time.monotonic() - 10.0

    manager.sweep_idle_sessions()

    assert sid not in manager._sessions
    assert client.get(f"/s/{sid}/api/tree").status_code == 404


def test_idle_ttl_sweep_marks_reclaimed_session_cancelled() -> None:
    manager = StudioEmbedManager("/config-studio", idle_ttl_seconds=1.0)
    sid = manager.create_session(tree=build_form_tree(_Schema))
    session = manager.get_session(sid)
    server, _route = manager._sessions[sid]
    server.created_at_ts = time.monotonic() - 10.0

    manager.sweep_idle_sessions()

    assert session.outcome is not None
    assert session.outcome.cancelled


def test_idle_ttl_sweep_disabled_when_none() -> None:
    manager = StudioEmbedManager("/config-studio", idle_ttl_seconds=None)
    sid = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)
    client.get(
        f"/s/{sid}/api/heartbeat", headers=_session_headers(manager, sid)
    )

    server, _route = manager._sessions[sid]
    server.last_heartbeat_ts -= 10_000.0
    manager.sweep_idle_sessions()
    assert client.get(f"/s/{sid}/api/tree").status_code == 200


def test_manager_app_has_no_catch_all_so_runtime_mounts_are_reachable() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid_first = manager.create_session(tree=build_form_tree(_Schema))
    client = TestClient(manager.app)
    assert client.get(f"/s/{sid_first}/api/tree").status_code == 200

    # A session created *after* the client already exists (simulating a
    # runtime-added mount happening after other routes were registered)
    # must still be reachable — nothing upstream should shadow it.
    sid_second = manager.create_session(tree=build_form_tree(_Schema))
    assert client.get(f"/s/{sid_second}/api/tree").status_code == 200
    assert client.get("/does-not-exist").status_code == 404


def test_create_session_supports_readonly_paths() -> None:
    manager = StudioEmbedManager("/config-studio")
    sid = manager.create_session(
        tree=build_form_tree(_Schema), readonly_paths=("name",)
    )
    client = TestClient(manager.app)

    resp = client.post(
        f"/s/{sid}/api/mutations",
        headers=_session_headers(manager, sid),
        json={"op": "set_value", "path": "name", "value": "blocked"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mutation_result"]["ok"] is False


def test_embed_sessions_have_distinct_tokens_and_propagate_security_options() -> None:
    from fastapi import HTTPException, Request

    def guard(_request: Request) -> None:
        raise HTTPException(status_code=401, detail="host guard")

    manager = StudioEmbedManager(
        "/config-studio",
        csrf_protection=False,
        reveal_secrets=True,
        request_guard=guard,
    )
    sid_a = manager.create_session(tree=build_form_tree(_Schema))
    sid_b = manager.create_session(tree=build_form_tree(_Schema))
    server_a, _route_a = manager._sessions[sid_a]
    server_b, _route_b = manager._sessions[sid_b]

    assert server_a.csrf_token != server_b.csrf_token
    assert server_a.csrf_protection is False
    assert server_a.reveal_secrets is True
    assert server_a.request_guard is guard
    assert TestClient(manager.app).get(f"/s/{sid_a}/").status_code == 401


def test_mount_embed_app_propagates_security_options() -> None:
    from fastapi import Request

    def guard(_request: Request) -> None:
        return None

    host = FastAPI()
    manager = mount_embed_app(
        host,
        "/config-studio",
        csrf_protection=False,
        reveal_secrets=True,
        request_guard=guard,
    )

    assert manager.csrf_protection is False
    assert manager.reveal_secrets is True
    assert manager.request_guard is guard
