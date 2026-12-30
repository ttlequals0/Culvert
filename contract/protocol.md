# Wire protocol, version 1

Contract version: see [README.md](README.md). This file specifies what crosses the WebSocket between a MinusPod or Audicle instance (the app) and the relay. [openapi.json](openapi.json) covers the HTTP routes, and [fixtures/](fixtures/) contains one transcript per scenario. How the relay behaves is described in [docs/how-it-works.md](../docs/how-it-works.md).

Terms are defined in the [glossary](../docs/glossary.md). In every example, the identity values are generated placeholders.

## Connect

`GET wss://culvert.minuspod.app/v1/connect`, a WebSocket upgrade. The app sends:

| Header | Value |
|---|---|
| `X-Culvert-Protocol` | `1` |
| `X-Culvert-Token` | The route token: 64 lowercase hex characters |
| `X-Culvert-Secret` | The instance secret: 64 lowercase hex characters |
| `User-Agent` | The app's user agent, for example, `MinusPod/0.0.0` or `Audicle/<version>` |

Outcomes of the upgrade:

| Status | `X-Culvert` | Meaning |
|---|---|---|
| 101 | none | Accepted. The relay then sends `ready`. |
| 308 | none | A plain `http` request in production. `Location` is the `https` address. |
| 400 | none | A header is missing, or the token or secret is not 64 lowercase hex characters. |
| 401 | `secret_rejected` | The secret does not match the registered hash. |
| 410 | `expired` | The token is tombstoned and cannot register while that tombstone remains. |
| 426 | `protocol` | The relay does not support the protocol number. |
| 429 | `limited` | The instance is banned or over a limit, registration from its network is rate limited, or the operator's kill switch is on. The switch is checked before the token and the secret, so it also answers a connect that would have been refused for either. If only the runtime flag is enabled, a connect with missing or malformed headers receives 400 instead. `Retry-After` is the seconds to the next UTC midnight for a ban, a daily limit, or the registration limit, and a short fixed wait while the kill switch is on. |
| 5xx | none | The relay cannot serve the connect: an unexpected failure (500, no body), a database error, or a relay that is not set up to register instances. A 503 includes `Retry-After`. The app retries with backoff. |

An unseen token registers on its first authenticated connect (trust on first use): the relay stores the hash of the secret and returns 101. A later connect for the same token must present the same secret. One socket per token: a new authenticated connect closes the previous socket with 4001.

## Close codes

| Code | Sent by | Meaning |
|---|---|---|
| 1000 | app | Normal close, on disable or shutdown. |
| 1001 | relay | Reserved for a relay that is going away. This relay never sends it: a Worker cannot send a close frame when it is redeployed, and a Durable Object that is evicted drops its sockets the same way, so the app sees a connection that ends with no close code. The app reconnects with exponential backoff and jitter on that, as it would on 1001. |
| 1011 | relay | The relay failed while accepting the connection. The app reconnects with backoff. |
| 4001 | relay | Replaced by a newer connection for the same token. |
| 4002 | relay | Banned or over a limit. Sent when the instance exceeds its daily byte limit mid-stream, when its last open stream ends over the daily request limit, and when an operator bans it or lowers a limit it has already passed. A connect right after receives 429. |
| 4003 | relay | Protocol error, sent after an `err` frame with no `id`. |
| 4004 | relay | The address expired while the socket was open: the relay's record of it was marked expired by an operator, and the daily check found out. An instance that is connected is never idle, so the idle period alone never sends this. A connect right after receives 410. |
| 4005 | relay | Unresponsive: the app had been sending `ping` and then sent none for the stale limit. Sent when a listener request finds the socket silent for longer than that. The listener receives 503 `offline` immediately. The app reconnects with backoff. |

## Keepalive

The app keeps the socket alive with WebSocket control-frame pings (RFC 6455, section 5.5.2). The relay's platform answers each ping with a pong automatically: the relay code never sees one, and an idle Durable Object remains hibernated. The relay sends no pings of its own.

A control-frame ping proves the connection to the edge, not that the app is still reachable, and a socket on a machine that went to sleep can remain attached. So the relay also offers a text heartbeat, described below.

### Heartbeat

The `ready` frame may include `heartbeat`, an object with `intervalSeconds`. When it is present, the app sends the text frame `ping` (exactly those 4 bytes, not JSON) every `intervalSeconds`. The platform responds to each one with the text frame `pong`, without waking the object, and records when it did.

- The app MUST NOT send `ping` unless `ready.heartbeat` was present.
- The relay MUST tolerate an app that never pings. A socket that has never been answered a `ping` is not checked by the heartbeat.
- A listener request that finds a socket whose last `pong` is older than the stale limit (3 times `intervalSeconds`, 60 seconds by default) treats the instance as offline: it closes that socket with 4005 and responds to the listener with 503 `offline` without waiting. A socket that has not been answered yet is not checked, so a new connection has time to send its first `ping`. A frame of any kind from the app counts as a sign of life just as a `ping` does. A socket that sent a frame within the stale limit is not stale, however old its last `pong` is, so a busy app on a slow uplink is not dropped when its `ping` queues behind body frames.
- The app may treat a missing `pong` as a dead socket and reconnect. The stale limit is a relay setting and is not reported in `ready`.

## Frames

Text frames are JSON objects with a `type`. Binary frames contain body bytes. Both sides ignore unknown frame types and unknown fields, so a newer minor version can add to a frame without breaking an older peer.

A stream is one listener request. Its `id` is an integer from 1 to 4294967295, assigned by the relay in increasing order starting at 1 on each socket. An id is unique per socket and is not reused while its stream is open.

### `ready`

Relay to app, once, right after the upgrade. The limits in force.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `ready` |
| `protocol` | integer | yes | Protocol number, `1`. |
| `contract` | string | yes | The contract version, a semantic version. |
| `maxStreams` | integer | yes | Most streams open at once on this socket. |
| `windowBytes` | integer | yes | Most bytes sent and not yet acknowledged, per stream. |
| `chunkBytes` | integer | yes | Largest payload of one binary frame. |
| `idleExpiryDays` | integer | yes | Days without a connect before the registration expires. |
| `heartbeat` | object | no | Present when the relay responds to the text `ping`. `intervalSeconds` (integer): how often the app sends it. An app that does not know the field ignores it and never pings. |

```json
{"type": "ready", "protocol": 1, "contract": "0.4.0", "maxStreams": 8, "windowBytes": 4194304, "chunkBytes": 262144, "idleExpiryDays": 90, "heartbeat": {"intervalSeconds": 20}}
```

### `req`

Relay to app. A listener request to answer.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `req` |
| `id` | integer | yes | The stream id. |
| `method` | string | yes | `GET` or `HEAD`. |
| `path` | string | yes | Everything after `/r/<token>`, starting with `/`. Never contains the token. |
| `query` | string | yes | The raw query string without `?`. May be empty. |
| `headers` | object | yes | Lowercase names. Only `range`, `if-range`, `if-none-match`, `if-modified-since`, `user-agent`, `accept`, and `accept-encoding`. The `accept-encoding` value is the listener's own, not the one Cloudflare substitutes. |
| `clientIp` | string | yes | The listener's IP address. |

```json
{"type": "req", "id": 1, "method": "GET", "path": "/0123456789abcdef", "query": "key=feedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0defeedc0de", "headers": {"user-agent": "ExamplePodcastApp/1.0", "accept": "*/*"}, "clientIp": "203.0.113.7"}
```

The serialized `req` must fit in 65536 UTF-8 bytes, including its path, query, and allowlisted headers. Oversized input receives HTTP 400 before stream allocation; existing streams and the socket remain usable.

### `res`

App to relay. The response head for a stream, sent once, before any body.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `res` |
| `id` | integer | yes | The stream id. |
| `status` | integer | yes | The origin's status, passed through as sent. |
| `headers` | object | yes | Lowercase names. Only `content-type`, `content-length`, `content-range`, `accept-ranges`, `content-encoding`, `etag`, `last-modified`, `cache-control`, `retry-after`, `location`, `content-disposition`, and `referrer-policy`. The relay drops any other header. It passes the body and `content-encoding` through as the app encoded them. |

```json
{"type": "res", "id": 1, "status": 200, "headers": {"content-type": "audio/mpeg", "content-length": "6"}}
```

### Binary frame

App to relay. A body chunk.

| Bytes | Meaning |
|---|---|
| 0 to 3 | The stream id, unsigned 32-bit, big-endian. |
| 4 onward | The payload: 1 to `chunkBytes` bytes. |

A binary frame is valid only after `res` and before `end` for its id. A frame shorter than 5 bytes, or with a payload over `chunkBytes`, is a `bad_frame`. The relay reads the 4-byte id and hands the payload on without decoding it.

### `end`

App to relay. The body is complete.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `end` |
| `id` | integer | yes | The stream id. |

```json
{"type": "end", "id": 1}
```

HEAD and status 204, 205, or 304 responses are `res` then `end`, with no binary frames. The relay rejects binary data for these responses.

### `ack`

Relay to app. Bytes that have drained to the listener.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `ack` |
| `id` | integer | yes | The stream id. |
| `bytes` | integer | yes | Bytes newly drained since the previous `ack` for this id. Not a running total. |

```json
{"type": "ack", "id": 1, "bytes": 1048576}
```

### `cancel`

Relay to app. The listener went away, or stopped reading. The relay sends the same frame for a listener that drains too little for the stall timeout (see Limits) while bytes wait for it, for an app that sends nothing for that long with nothing waiting, and for a stream older than the lifetime cap. The app stops sending for that id and sends nothing further for it, not even `end`. `cancel` ends one stream and never touches MinusPod's processing queue.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `cancel` |
| `id` | integer | yes | The stream id. |

```json
{"type": "cancel", "id": 1}
```

Frames already in flight for an id the relay ended, with `cancel` or with an `err` that includes the id, are discarded without an `err`.

### `rotate`

App to relay. Replaces the instance secret. Sent on an authenticated socket; the feed URLs do not change.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `rotate` |
| `secret` | string | yes | The new secret: 64 lowercase hex characters. |

```json
{"type": "rotate", "secret": "9a8b7c6d9a8b7c6d9a8b7c6d9a8b7c6d9a8b7c6d9a8b7c6d9a8b7c6d9a8b7c6d"}
```

### `rotated`

Relay to app. The new secret is stored. No fields beyond `type`. After it, the relay accepts only the new secret on a connect.

```json
{"type": "rotated"}
```

The relay answers `rotated` only after it has stored the new secret. If the secret is not 64 lowercase hex characters, or the relay cannot store it, it sends `err` with `rotate_failed` and no `id`. The old secret remains valid, and the socket remains open. A `rotate` with no string `secret` is a `bad_frame`. A `rotate` that contains the secret already in use is answered `rotated` with nothing written. After 5 rotations on one socket, the relay responds with `rotate_failed` and keeps the socket open. Rotation changes nothing else: the token and every feed URL stay as they are.

### `err`

Either direction.

| Field | Type | Required | Meaning |
|---|---|---|---|
| `type` | string | yes | `err` |
| `code` | string | yes | One of the error codes below. |
| `id` | integer | no | Present when the error concerns one stream. |

```json
{"type": "err", "code": "unknown_id", "id": 7}
```

An `err` with an `id` ends that stream only. An `err` with no `id` from the relay is followed by close 4003, except `rotate_failed`, which keeps the socket open.

## Error codes

| Code | Sent by | Meaning |
|---|---|---|
| `bad_frame` | relay | A frame is malformed: not JSON, not an object with a string `type`, a missing or mistyped field, a text frame over 65536 bytes, a binary frame under 5 bytes or over `chunkBytes`. No `id`, so close 4003 follows. |
| `unknown_id` | relay | The app sent a frame for an id that is not open. |
| `too_many_streams` | app | The app has no free capacity for the `req`. Before `res`, the listener receives 502 with `X-Culvert: origin_error`. |
| `window_exceeded` | relay | A binary frame would take the stream past `windowBytes` unacknowledged. The relay drops that frame and aborts the response. |
| `timeout` | relay | No `res` within 30 seconds. The listener receives 504 with `X-Culvert: timeout`. |
| `origin_error` | app | The app could not produce a response. Before `res`, the relay returns 502 to the listener with `X-Culvert: origin_error`. After `res`, it aborts the response. |
| `rotate_failed` | relay | The secret is malformed, or the relay could not store it. No `id`. |
| `internal` | either | An unexpected failure on one stream. The relay aborts that response. |

An `err` from the app with an `id` other than `origin_error`, including a code a newer minor version adds, is treated the same way: 502 `origin_error` before `res`, an abort after. An `err` from the app with no `id`, or for an id that is not open, is ignored.

## Listener responses

`GET` and `HEAD /r/<token>/<path>`. Everything the origin sends passes through as sent, status and allowed headers included. The relay rejects a serialized `req` over 65536 bytes with HTTP 400 and no `X-Culvert` header before allocating a stream. Existing streams and the socket remain usable.

The relay's own answers:

| Case | Status | `X-Culvert` | Other |
|---|---|---|---|
| Token never registered | 404 | `unknown_token` | Answered by the Worker, no socket involved. A path that is not `/r/<64 hex>/<more>` also returns 404, without `X-Culvert` |
| Token tombstoned | 410 | `expired` | Answered by the Worker |
| Registered, socket down | 503 | `offline` | `Retry-After: 300` |
| Banned, over a limit, or the kill switch on, which is checked first | 429 | `limited` | `Retry-After`: seconds to the next UTC midnight for a ban or a daily limit, 5 for `maxStreams`, a short fixed wait for the kill switch |
| The token lookup in the database failed | 503 | none | `Retry-After: 30`. Answered by the Worker, no socket involved |
| No `res` within 30 seconds | 504 | `timeout` | |
| App sent `err` before `res` | 502 | `origin_error` | |
| Method other than GET or HEAD | 405 | none | |
| Origin 503, for example JIT processing | 503 | none | The origin's `Retry-After` and body |

The relay's own answers include `Cache-Control: no-store`. In production, a plain `http` request is answered 308 with `Location` set to the `https` address, before any lookup, and an unexpected failure is answered 500 with no body. Both apply to every route.

Every listener response, the origin's and the relay's own, includes `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. The relay sets both itself; an origin cannot send either, because neither is in the returned allowlist. All instances share a single origin, so no instance may serve markup or script there. Content types and `Content-Disposition` are not restricted.

A socket that drops mid-stream aborts the response, and one that drops or is replaced before `res` answers 503 `offline`. So does a socket found silent by the heartbeat. The podcast app resumes with `Range`.

## Limits

The relay reports its limits in `ready`. The defaults:

| Limit | Default |
|---|---|
| `maxStreams` | 8 |
| `windowBytes` | 4194304 (4 MiB) |
| `chunkBytes` | 262144 (256 KiB) |
| `idleExpiryDays` | 90 |
| Text frame from the app | 65536 bytes (`TEXT_FRAME_BYTES`) |
| Wasted frames per socket | 200 per hour (`WASTED_FRAMES_PER_HOUR`) |
| Rotations per socket | 5 (`ROTATIONS_PER_SOCKET`) |
| Daily requests per instance | 10000, provisional |
| Daily bytes per instance | 5 GiB, provisional |
| Registrations per network per day | 5, provisional |
| Time to `res` | 30 seconds |
| Ack interval | 1048576 bytes (1 MiB) drained |
| Stall timeout | 60 seconds |
| Heartbeat interval | 20 seconds, reported in `ready` |
| Heartbeat stale limit | 60 seconds |
| Minimum drain per stall window | 65536 bytes |
| Stream lifetime cap | 21600 seconds (6 hours) |

The window, chunk, and stream limits are served at `GET /v1/contract`. The daily numbers are placeholders until the load test and are not part of the contract: an operator can change them, and a relay can give one instance different values. `ready` reports the stream limit that applies to that instance. The daily limits reset at UTC midnight and are best effort: a stream the platform cuts off is not counted, and an instance may exceed a limit by up to one frame. A listener over a limit receives 429 until the reset. An expired address returns 410 to listeners and connects while its tombstone remains. Optional tombstone retention can permit registration after purge. The relay refuses to start with a `chunkBytes` or an ack interval larger than `windowBytes`.

The stall timeout, minimum drain, lifetime cap, and heartbeat stale limit are relay settings, not reported in `ready`. The relay ends a stream with `cancel`, aborts the response, and frees the slot when:

- bytes wait for the listener, and it drained fewer than the minimum drain (or all that was left) over one stall window (stalled);
- nothing waits for the listener, and the app sent no frame for the stream for one stall timeout, including a bodyless response it never ends with `end` (idle);
- the stream is older than the lifetime cap, however fast it drains (lifetime).

A stream the app still wants must keep sending frames.

## Stream lifecycle

For one id: the relay sends `req`, the app sends `res` once, then binary frames while the relay sends `ack` frames as bytes drain. The app finishes sending with `end`. The relay retains the stream slot and stall watcher until buffered bytes drain. A `cancel`, an `err` with the `id`, or socket closure aborts the stream. The app may send `end` only after `res` and sends nothing more once a stream ends. A frame from the app for an id that is not open, and was not canceled, receives `err` `unknown_id`.

## Flow control

Workers WebSockets give no backpressure signal, so the protocol includes its own.

- The app may have at most `windowBytes` sent and unacknowledged on each stream (the sum of its binary payload sizes minus the sum of its `ack.bytes`), and waits for an `ack` before a frame that would exceed it. The window is per stream.
- The relay sends `ack` as bytes drain to the listener, once 1 MiB has drained since the last and also whenever fewer than `chunkBytes` of window are left by its own count (bytes received minus bytes acknowledged). This ensures the app never waits for an `ack` the relay has no reason to send. A body shorter than 1 MiB, or the tail of a longer one, is acknowledged only when the window is that tight. Nothing is acknowledged after the app sends `end`.
- The relay enforces the window with the acks it has sent. A binary frame that would exceed `windowBytes` unacknowledged is dropped, and the relay sends `err` `window_exceeded` with the `id` and aborts the response. An app that follows the rule is never counted over, because it has seen at most the acks the relay sent.
- Acknowledged bytes have drained, so the relay holds at most `windowBytes` of undrained payload per stream.

Worked example with the defaults:

| Step | Sent | Acked | Unacknowledged | App |
|---|---|---|---|---|
| 16 binary frames of 262144 bytes | 4194304 | 0 | 4194304 | Must wait: another frame would exceed the window |
| `ack` of 1048576 | 4194304 | 1048576 | 3145728 | May send 4 more frames |
| 4 more frames of 262144 bytes | 5242880 | 1048576 | 4194304 | Must wait again |

The `window` fixture runs the same rule with `windowBytes` 8 and `chunkBytes` 4.

## Versioning

The contract version, stated once in [README.md](README.md) with the rule for checking it, is reported in `ready` and at `GET /v1/contract`. The protocol number, `1`, changes only with a major version.

- A minor version adds: a new optional field, a new frame type, a new error code, a new route. Peers ignore what they do not know.
- A major version changes meaning: removing or renaming a field or frame type, changing a field's type, the byte layout of a binary frame, the flow-control rule, or the meaning of a status, close code or `X-Culvert` value. It also changes the protocol number, and a relay that does not support the requested number returns 426.
- Changes to frame formats or client-visible route semantics bump the contract version. Server input hardening that requires no new client behavior does not. Refusing an oversized `req` before forwarding it is such hardening; the contract remains 0.3.0 and MinusPod's minimum remains 0.1.0.
