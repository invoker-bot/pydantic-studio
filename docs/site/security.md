# Web security

The browser renderer has two separate request controls:

- a host-supplied request guard for authentication and authorization; and
- a per-server CSRF token for browser request protection.

The CSRF token is not a bearer identity credential. Anyone who can load the
editor shell can receive its token, so hosted applications must use a request
guard to decide who may open or call an editor session.

## Secret values on the browser wire

By default, the HTML renderer never sends an existing typed `SecretStr` or
`SecretBytes` value to the browser. Real `SecretNode` objects are serialized
with `value: null`, `default: null`, and `has_value: true` or `false`. The YAML
preview masks them too. Arbitrary data inside an `Any` field is not treated as
a typed secret merely because it contains keys such as `kind`, `value`, or
`default`.

The password input is empty when a secret is configured. Leaving that empty
input does nothing; replacing a value sends the replacement once and returns
to the empty `configured` state. Clearing is deliberately separate: use the
field's **clear** button, which sends an empty string. A rejected replacement
or clear leaves the prior secret configured and reports the error.

This boundary protects responses from `/api/tree` and `/api/mutations`; it
does not encrypt the request body containing a new replacement. Only expose an
editor over HTTPS and only after the host request guard has admitted a valid
editing session.

!!! warning "Secrets remain plaintext in authoritative storage"

    The server-side `FormTree`, its in-memory undo snapshots, and FormTree
    draft JSON retain plaintext secret values. Browser redaction does not
    encrypt memory or files. See [Draft storage](drafts.md) and use drafts only
    on trusted local storage.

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

Secret wire compatibility has a separate switch. Pass
`reveal_secrets=True` to `StudioServer`, `mount_html_app`, `run_html_app`,
`StudioEmbedManager`, or `mount_embed_app` to restore the exact legacy shape:
plaintext `value` and `default`, with no `has_value` field. This opt-in can
expose secrets to browser code, extensions, logs, and debugging tools; use it
only for a short migration on trusted clients.

`csrf_protection` and `reveal_secrets` are independent. Disabling CSRF never
reveals secrets, and enabling legacy secret reveal never disables CSRF or the
host request guard.
