# Embedding

pydantic-studio can run as a standalone editor or as an embedded editor inside
a larger Python application.

## ASGI Web Embedding

The Web renderer exposes a mountable ASGI application. FastAPI and Starlette are
both supported hosts because both expose Starlette's `mount(...)` API, but the
public contract is ASGI rather than FastAPI-specific.

```python
from starlette.applications import Starlette

from pydantic_studio import build_form_tree, mount_html_app
from myapp.config import Settings

host = Starlette()
tree = build_form_tree(Settings)
server = mount_html_app(host, "/studio", tree=tree)
```

Open `/studio/` in the host app. The browser uses `/studio/api/*` and
`/studio/static/*`; the editor does not assume it owns the site root.

FastAPI hosts use the same helper:

```python
from fastapi import FastAPI

from pydantic_studio import build_form_tree, mount_html_app
from myapp.config import Settings

app = FastAPI()
server = mount_html_app(app, "/studio", tree=build_form_tree(Settings))
```

Hosted editors should supply a request guard that authenticates and authorizes
both the shell and API routes. The per-session CSRF token protects browser
requests, but it is not bearer authentication. See [Web security](security.md)
for synchronous and asynchronous guard examples and direct API usage.

The returned `StudioServer` exposes `server.session`. Persist only after an
explicit submit:

```python
if server.session.submitted:
    settings = server.session.tree.to_instance()
```

Every `StudioEmbedManager` session receives a distinct CSRF token. Direct API
callers must attach the matching session token, while the bundled SPA reads it
from that session's injected runtime configuration. Existing direct clients
can temporarily opt into `csrf_protection=False` while migrating, but the
request guard remains active even when CSRF protection is disabled.

Existing typed secret values are redacted from browser payloads by default.
Legacy clients that still require plaintext can opt in independently:

```python
server = mount_html_app(
    app,
    "/studio",
    tree=build_form_tree(Settings),
    request_guard=require_operator,
    csrf_protection=True,
    reveal_secrets=True,  # temporary legacy migration only
)
```

The two flags are independent; `reveal_secrets=True` does not weaken CSRF or
the request guard. It does expose plaintext to the browser and should be
removed after migration. Server memory, snapshots, and draft JSON remain
plaintext even under the default redacted browser mode. See
[Web security](security.md) and [Draft storage](drafts.md).

## Textual Embedding

Textual applications can push `StudioScreen` with an `EditSession`:

```python
from textual.app import App

from pydantic_studio import EditSession, StudioScreen, build_form_tree
from myapp.config import Settings


class HostApp(App):
    def __init__(self) -> None:
        super().__init__()
        self.session = EditSession(tree=build_form_tree(Settings))

    def on_mount(self) -> None:
        self.push_screen(StudioScreen(self.session))

    def on_studio_session_ended(self, event) -> None:
        if event.outcome.submitted:
            settings = self.session.tree.to_instance()
```

`StudioApp` and `run_app(...)` remain the standalone launchers.
