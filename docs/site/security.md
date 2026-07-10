# Web security

The browser renderer has two separate request controls:

- a host-supplied request guard for authentication and authorization; and
- a per-server CSRF token for browser request protection.

The CSRF token is not a bearer identity credential. Anyone who can load the
editor shell can receive its token, so hosted applications must use a request
guard to decide who may open or call an editor session.

## Host authentication

Pass a synchronous guard when the host already has request-local authentication:

```python
from fastapi import HTTPException, Request

from pydantic_studio import build_form_tree, mount_html_app


def require_operator(request: Request) -> None:
    if request.headers.get("X-Operator") != "allowed":
        raise HTTPException(status_code=401, detail="authentication required")


server = mount_html_app(
    host,
    "/studio",
    tree=build_form_tree(Settings),
    request_guard=require_operator,
)
```

Asynchronous guards are supported too:

```python
async def require_operator(request: Request) -> None:
    operator = await load_operator(request)
    if operator is None:
        raise HTTPException(status_code=401, detail="authentication required")
```

The guard runs on the shell, tree API, and every state-changing endpoint. On
state-changing requests it runs before CSRF validation, body parsing, session
state inspection, tree access, or heartbeat updates. An `HTTPException` raised
by the guard is returned unchanged.

## CSRF-protected API calls

Each `StudioServer` creates a unique token and injects it into the SPA runtime
configuration. The bundled SPA sends it as `X-Pydantic-Studio-CSRF` for
mutation, submit, cancel, and heartbeat requests. Direct API clients must send
the same header:

```python
headers = {"X-Pydantic-Studio-CSRF": server.csrf_token}
response = client.post(
    "/api/mutations",
    headers=headers,
    json={"op": "set_value", "path": "name", "value": "production"},
)
```

Missing and invalid tokens receive `403` with
`{"detail": "missing or invalid CSRF token"}`. Read-only shell and tree
requests do not require the CSRF header, but they still run the host guard.
Embedded manager sessions receive distinct tokens; use the token belonging to
the session whose `/s/<id>/api/*` endpoint is being called.

## Legacy migration switch

`csrf_protection=False` temporarily preserves pre-token direct API clients.
This does not disable `request_guard`, and a token is still generated so the
SPA startup protocol remains consistent. Treat the switch as a migration aid,
not as authentication or a hosted deployment default.

The repository's loopback-only Vite development helper uses this switch
because Vite serves its own `index.html` and cannot receive the runtime token
injected by `StudioServer`. Packaged and mounted applications stay protected
by default; do not copy that development setting into a hosted deployment.
