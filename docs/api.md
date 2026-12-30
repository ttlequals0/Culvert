# API

[< Docs index](README.md) | [Project README](../README.md)

The relay serves three HTTP surfaces. The machine-readable contract remains in `contract/`, because MinusPod and Audicle vendor its fixtures. Every route the Worker serves is described in one of these documents, and a test verifies it.

| Surface | Who calls it | Specification |
|---|---|---|
| [Listener and public](#listener-and-public) | Podcast apps, MinusPod, Audicle, deploy checks | [contract/openapi.json](../contract/openapi.json) |
| [Connect and WebSocket](#connect-and-websocket) | MinusPod and Audicle instances | [contract/protocol.md](../contract/protocol.md), [contract/openapi.json](../contract/openapi.json) |
| [Admin](#admin-surface) | The operator | [contract/admin-openapi.json](../contract/admin-openapi.json) |

The contract has its own version, separate from the server version ([releasing.md](releasing.md#versions)). Fixtures are in [contract/fixtures](../contract/fixtures/README.md).

## Listener and public

| Route | Methods | Responses |
|---|---|---|
| `/r/<token>/<path>` | GET, HEAD | The origin's response via the instance's socket, or one of the relay's own responses |
| `/v1/contract` | GET, HEAD | [Contract version](glossary.md#contract-version), protocol, server version, `limits` (`maxStreams`, `windowBytes`, `chunkBytes`), and `idleExpiryDays` |
| `/v1/health` | GET, HEAD | `status`, `environment`, `version`, `protocol` |
| `/add` | GET, HEAD | A static page with buttons to add a feed to a podcast app ([Add page](how-it-works.md#add-page)) |

- `<token>` is 64 lowercase hex characters, and the rest of the path is opaque. A path of any other shape returns 404 with no `X-Culvert`. A token with no registration returns 404 with `X-Culvert: unknown_token`, so a client can tell it from a 404 that the instance returned. A method other than GET or HEAD returns 405 on a [listener](glossary.md#listener) path and 404 on `/v1/connect`, `/v1/contract`, `/v1/health`, and `/add`.
- With Always Use HTTPS enabled, the zone responds to a plain `http` request with 301 before the Worker. As a backstop, every route returns 308 to the `https` address when `ENVIRONMENT` is `production`, and 500 `internal_error` if the Worker fails unexpectedly. These have no body.
- The relay's own responses include `Cache-Control: no-store` and, on a listener path, the security headers. The meaning of each status and `X-Culvert` value is described in [protocol.md](../contract/protocol.md#listener-responses).
- `/add` returns 200 `text/html` with a `Content-Security-Policy` that allows only its own inline script and style, by hash, plus `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and `X-Robots-Tag: noindex, nofollow`. The feed address reaches the page only in the URL fragment, which a browser never sends, so the relay never receives it. The query string is ignored, and the route makes no D1 or Durable Object call.
- A serialized `req` over 65536 bytes is rejected with 400 before allocating a stream. Existing streams and the socket remain usable.
- The [kill switch](glossary.md#kill-switch) returns 429 on a listener path, and a [D1](glossary.md#d1) failure returns 503 with `Retry-After: 30`.

## Connect and WebSocket

`GET /v1/connect` with the headers `X-Culvert-Protocol`, `X-Culvert-Token`, `X-Culvert-Secret`, and `User-Agent` upgrades to a WebSocket and the relay sends `ready`. Outcomes (101, 400, 401, 410, 426, 429, 5xx), [close codes](glossary.md#close-codes), frames, error codes, and flow control are specified in [protocol.md](../contract/protocol.md).

## Admin surface

Routes under `/admin/v1`, with `Authorization: Bearer <ADMIN_TOKEN>`. The Worker checks the token before it calls the FastAPI app, which the entry module imports at load so the deploy-time snapshot holds it. With no usable `ADMIN_TOKEN` (fewer than 32 characters, or none), every admin path returns 404 as if absent. An incorrect or missing token is 401 with `WWW-Authenticate: Bearer`. A body that fails validation is 422 `invalid_request` and never echoes the input. Errors are `{"error": "<code>"}` with `Cache-Control: no-store`.

Routes: `limits` and `limits/kill-switch`, `instances/{token_hash}` and its `limits`, `bans` (list, `from-url`, `tokens/{token_hash}`, `networks/{ip_hash}`, and `networks/from-instance/{token_hash}`), `health`, and `metrics`. Each is described in [admin-openapi.json](../contract/admin-openapi.json).

Calls and examples are described in [operations.md](operations.md). `contract/admin-openapi.json` is generated from the FastAPI app by `uv run python scripts/generate_openapi.py` and never edited by hand. `--check` fails when it is out of date, and CI runs it. No MinusPod release calls the admin routes, so changing them does not change the contract version.

Outbound, the relay posts operator [webhooks](operations.md#webhooks).
