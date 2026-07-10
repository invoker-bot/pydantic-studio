"""Tests for the HTML renderer's FastAPI server."""

from __future__ import annotations

from fastapi.testclient import TestClient

from pydantic_studio import build_form_tree
from tests.fixtures.schemas import Server


def test_index_injects_unique_csrf_token_into_runtime_config() -> None:
    import json
    import re

    from pydantic_studio.renderers.html import StudioServer

    servers = [StudioServer(tree=build_form_tree(Server)) for _ in range(2)]
    tokens: list[str] = []
    for server in servers:
        response = TestClient(server.app).get("/")
        match = re.search(
            r"window\.__PYDANTIC_STUDIO__ = (?P<config>\{.*?\});",
            response.text,
        )
        assert match is not None
        config = json.loads(match.group("config"))
        assert config["csrfToken"] == server.csrf_token
        tokens.append(config["csrfToken"])

    assert tokens[0] != tokens[1]


def test_index_route_serves_spa_shell() -> None:
    """`/` must serve the React SPA's index.html, not the legacy Jinja page.

    Regression for the incomplete cutover discovered after Phase 5: the
    SPA bundle was committed to static/dist/ but `/` was still routed to
    ``server.render_index`` (Jinja2 + HTMX), so users running
    ``run_html_app`` landed on the pre-redesign page even though all 25
    field components had shipped.
    """
    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(tree=tree, save_path=None)
    client = TestClient(studio_server.app)
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    text = response.text
    assert '<div id="root">' in text
    assert 'src="/static/dist/assets/index-' in text
    assert ".js" in text
    assert "hx-post" not in text
    assert "hx-get" not in text


def test_spa_bundle_referenced_by_index_is_reachable() -> None:
    """The Vite-emitted script tag in /'s index.html must resolve.

    Guards against bundle/index version skew — e.g., if `/` somehow
    serves an older index.html that references a deleted asset hash.
    """
    import re

    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(tree=tree, save_path=None)
    client = TestClient(studio_server.app)
    index_text = client.get("/").text
    match = re.search(r'src="(/static/dist/assets/index-[^"]+\.js)"', index_text)
    assert match is not None, "SPA bundle script tag missing from index.html"
    bundle_response = client.get(match.group(1))
    assert bundle_response.status_code == 200
    assert len(bundle_response.content) > 10000


def test_index_route_missing_spa_bundle_returns_diagnostic_html(
    monkeypatch,
    tmp_path,
) -> None:
    from pydantic_studio.renderers.html import StudioServer
    from pydantic_studio.renderers.html import server as html_server

    missing_index = tmp_path / "missing" / "index.html"
    monkeypatch.setattr(html_server, "_SPA_INDEX", missing_index)
    tree = build_form_tree(Server)
    studio_server = StudioServer(tree=tree, save_path=None)
    client = TestClient(studio_server.app, raise_server_exceptions=False)

    response = client.get("/")

    assert response.status_code == 500
    assert "text/html" in response.headers["content-type"]
    assert "pydantic-studio web bundle unavailable" in response.text
    assert "frontend" in response.text
    assert "pnpm build" in response.text
    assert str(missing_index) in response.text


def test_index_injects_runtime_base_path_for_mounted_app() -> None:
    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(tree=tree, save_path=None, base_path="/studio")
    client = TestClient(studio_server.app)
    response = client.get("/")
    assert response.status_code == 200
    text = response.text
    assert (
        'window.__PYDANTIC_STUDIO__ = {"basePath": "/studio", '
        f'"csrfToken": "{studio_server.csrf_token}"}};'
    ) in text
    assert 'src="/studio/static/dist/assets/index-' in text
    assert 'href="/studio/static/dist/assets/index-' in text


def test_index_embeds_base_path_config_without_html_entity_mangling() -> None:
    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(
        tree=tree,
        save_path=None,
        base_path="/studio/<tenant>&region",
    )
    client = TestClient(studio_server.app)

    text = client.get("/").text
    script_start = text.index("window.__PYDANTIC_STUDIO__")
    script_end = text.index("</script>", script_start)
    config_script = text[script_start:script_end]

    assert config_script == (
        'window.__PYDANTIC_STUDIO__ = {"basePath": '
        '"/studio/\\u003ctenant\\u003e\\u0026region", '
        f'"csrfToken": "{studio_server.csrf_token}"}};'
    )
    assert "&lt;tenant&gt;" not in config_script


def test_index_escapes_base_path_asset_attributes() -> None:
    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(
        tree=tree,
        save_path=None,
        base_path="/studio/<tenant>&region",
    )
    client = TestClient(studio_server.app)

    text = client.get("/").text

    assert 'src="/studio/&lt;tenant&gt;&amp;region/static/dist/assets/index-' in text
    assert 'href="/studio/&lt;tenant&gt;&amp;region/static/dist/assets/index-' in text


def test_base_path_normalization() -> None:
    from pydantic_studio.renderers.html.server import normalize_base_path

    assert normalize_base_path("") == ""
    assert normalize_base_path("/") == ""
    assert normalize_base_path("studio") == "/studio"
    assert normalize_base_path("/studio") == "/studio"
    assert normalize_base_path("/studio/") == "/studio"


def test_heartbeat_timeout_marks_cancelled_before_first_heartbeat() -> None:
    """Creation time is the activity baseline before the first heartbeat."""
    import time

    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(
        tree=tree,
        save_path=None,
        heartbeat_timeout_seconds=0.1,
    )
    studio_server.created_at_ts = time.monotonic() - 1.0
    studio_server._check_heartbeat_timeout()
    assert studio_server.cancelled is True
    assert studio_server.expired is True


def test_heartbeat_timeout_cancels_session() -> None:
    import time

    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(
        tree=tree,
        save_path=None,
        heartbeat_timeout_seconds=0.1,
    )
    studio_server.last_heartbeat_ts = time.monotonic() - 1.0
    studio_server._check_heartbeat_timeout()
    assert studio_server.session.cancelled is True
    assert studio_server.cancelled is True


def test_heartbeat_recent_does_not_cancel() -> None:
    import time

    from pydantic_studio.renderers.html import StudioServer

    tree = build_form_tree(Server)
    studio_server = StudioServer(
        tree=tree,
        save_path=None,
        heartbeat_timeout_seconds=10.0,
    )
    studio_server.last_heartbeat_ts = time.monotonic()
    studio_server._check_heartbeat_timeout()
    assert studio_server.cancelled is False


def test_heartbeat_records_monotonic_activity_timestamp() -> None:
    import time

    from pydantic_studio.renderers.html import StudioServer

    server = StudioServer(tree=build_form_tree(Server), save_path=None)
    before = time.monotonic()
    server.record_heartbeat()
    after = time.monotonic()

    assert server.last_heartbeat_ts is not None
    assert before <= server.last_heartbeat_ts <= after


def test_default_heartbeat_timeout_is_five_minutes() -> None:
    import inspect

    from pydantic_studio.renderers.html.server import (
        StudioServer,
        mount_html_app,
        run_html_app,
    )

    for callable_ in (StudioServer, mount_html_app, run_html_app):
        parameter = inspect.signature(callable_).parameters[
            "heartbeat_timeout_seconds"
        ]
        assert parameter.default == 300.0


def test_vite_dev_backend_explicitly_uses_local_legacy_csrf_mode(
    monkeypatch,
) -> None:
    import importlib.util
    from pathlib import Path

    script = Path(__file__).parents[2] / "frontend" / "scripts" / "dev-backend.py"
    spec = importlib.util.spec_from_file_location("pydantic_studio_dev_backend", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    captured: dict[str, object] = {}

    class FakeServer:
        app = object()

        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(module, "StudioServer", FakeServer)
    monkeypatch.setattr(module.uvicorn, "run", lambda *_args, **_kwargs: None)

    module.main()

    assert captured["csrf_protection"] is False
