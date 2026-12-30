# Changelog

All notable changes to the server are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The wire protocol
has its own version, in `contract/README.md`.

## [Unreleased]

### Security

- A malformed `X-Culvert-Protocol` value can no longer raise before authentication. No Worker or object handler lets an exception escape: it is logged by class name and answered 500.
- A text frame over `TEXT_FRAME_BYTES` (65536) closes the socket with 4003. A socket that sends more than `WASTED_FRAMES_PER_HOUR` (200) frames that do no work in an hour is closed with 4003. After `ROTATIONS_PER_SOCKET` (5) rotations on a socket, further `rotate` frames are answered `rotate_failed`, and the socket remains open. A `rotate` with the secret already in use writes nothing.
- Every answer the relay builds includes `Cache-Control: no-store`. A relayed response retains the instance's own value.
- With `ENVIRONMENT` set to `production`, a plain `http` request is answered 308 to the `https` address before any lookup.
- A connect with malformed headers is refused before the D1 kill switch read.
- Registration rejects a row that appeared during the attempt when it is tombstoned or holds another secret, and the D1 self-heal write never clears a tombstone.
- The object records its alarm as set only after `setAlarm` succeeds, so a failed call is retried.
- A stream whose listener drains fewer than `MIN_DRAIN_BYTES` (65536) in a `STALL_TIMEOUT_S` window while bytes wait for it is now ended like a stalled one, so a trickle no longer holds a stream slot.
- A stream whose app sends nothing for `STALL_TIMEOUT_S` while nothing waits for the listener is ended the same way, with the error class `idle`. That includes a HEAD, 204, or 304 response the app never ends.
- A stream older than `STREAM_MAX_SECONDS` (21600) is ended the same way, however fast it drains, with the error class `lifetime`.
- A listener request that fails after its stream opened now releases the stream and tells the app to cancel, instead of holding one of the 8 stream slots.
- A connect that fails after the socket was accepted now closes that socket with 1011, so the app reconnects instead of waiting on a socket that never received its ready frame.
- The operator webhook does not follow redirects, treats a 3xx as a failed delivery, and gives up after 10 seconds.
- Lifting a token ban keeps the instance flagged while a network ban still covers its last network.
- The rollback script rejects an output value with a line break, and the deploy job runs in a `production` environment, whose setup is described in `docs/installation.md`.
- Cloudflare stores the request URL alongside each line that is logged during a request, so the stored logs contained the path of every relayed listener request. The Worker now calls the Durable Object at a fixed internal address with the path in a header, and `redact_query_string` is enabled. A request that the Worker rejects before it reaches the object is still stored with its path.

### Changed

- The privacy and security docs now indicate that MinusPod and Audicle both store the address values encrypted, and name Audicle's key source. Audicle's encryption is in its next release.
- The README, how-it-works, API, glossary, privacy, security, acceptable-use, installation, and contract docs now name Audicle as a second client alongside MinusPod. Its client follows the same contract, pins 0.1.0, and is in Audicle's next release. The contract version does not change.
- The `/add` page no longer names MinusPod because Audicle sends phones to it as well. The brand line is gone, and a link that is missing or not a feed on this relay now reads "Open this page from the QR code in your podcast server." Routes, headers, link checks, and both version numbers are unchanged.
- The default daily limits per instance are now 10,000 requests (`DAILY_REQUESTS`, was 2,000) and 5 GiB (`DAILY_BYTES`, was 2 GiB). An instance reached the request limit with about half of its byte limit unused. Both values are still provisional.
- Every admin response, success or error, includes `Cache-Control: no-store`. Before, only error answers did. `contract/admin-openapi.json` documents the header on 200 responses. The contract version does not change.
- The documentation follows the MinusPod layout: an index, how it works, installation, deployment, configuration, environment variables, API, security, troubleshooting, limitations, releasing, contributing, and a glossary. `contract/openapi.json` and `contract/admin-openapi.json` now describe the 308 to https, the 500 `internal_error`, `Cache-Control: no-store` and every public route's methods.

### Fixed

- After each relayed request, the Durable Object remained in memory for up to the response head timeout or the stall timeout because a canceled timer was left pending. It now clears its timers and can hibernate as soon as the request ends, which reduces billed Durable Object duration.
- Deployment errors redact the configured Cloudflare token before truncation, preventing partial tokens from appearing in the output.

- Buffered response tails retain their stream slot and stall timeout until the listener drains them. HEAD and 204, 205, or 304 responses reject binary data.
- Network bans and unbans update listener lookup rows even when object notification fails, while preserving overlapping token bans.
- Listener requests whose serialized frame exceeds 65536 bytes return 400 without disconnecting the instance. Binary frames shorter than the stream ID now reach protocol validation instead of throwing in the runtime adapter.
- `scripts/load_instance.py` could not register against a deployed relay: it sent a `cf-connecting-ip` header, and Cloudflare's edge responds to a client that sends that header itself with 403 (error 1000). The header is now sent only to a local relay, where the Worker has no edge to set it.
- The heartbeat no longer closes a healthy socket whose `ping` is late. A socket is stale only after sending no frame within `HEARTBEAT_STALE_AFTER_S`, with no open stream that received a frame in that window. An app sending a large response on a slow uplink retains its streams. The contract version remains 0.3.0, and the server version is now 0.0.6.
- The first admin request after a deploy or an idle period no longer fails with error 1101 or a CPU-limit error. The admin app and FastAPI are now imported at the top of the Worker entry module, so the deploy-time snapshot includes them and the app's middleware stack. Before, the import ran inside the first authorized admin request and counted against its 10 ms free-plan CPU budget. The admin contract does not change. The server version is now 0.0.5.
- A `req` frame whose query held a `?` failed the relay's own frame check. The check now rejects only a query that starts with `?`.
- A response the app had already encoded (`content-encoding`) was encoded a second time by the Worker. The Worker now passes the body and the header through as the app sent them. The app also receives the listener's own `accept-encoding` instead of the `br, gzip` value Cloudflare substitutes.
- A response body that the relay aborts now receives the error class, such as `socket_closed` or `stalled`, as the abort reason. The runtime recorded such an abort as an error with the message `undefined`.

### Added

- The 404 for a token with no registration now includes `X-Culvert: unknown_token`. A client could not tell this 404 from one that the instance returned. The 404 for a path that is not a feed route and a 404 from the instance are unchanged and have no marker. The kill switch is still checked first. The marker appears as the `error` field in the Worker log and as a new value in `contract/openapi.json`. The contract version is now 0.4.0, and the server version is 0.0.7.
- `GET /admin/v1/health` returns `instancesTotal`, the number of registered instances that have not expired. Banned instances are counted, as they are in `instancesSeenToday`. The admin contract version does not change.
- A heartbeat finds a socket left attached by a machine that went to sleep. The `ready` frame now includes `heartbeat.intervalSeconds` (`HEARTBEAT_INTERVAL_S`, 20 by default), and an app that sees it sends the text `ping` at that interval. The runtime responds with `pong` without waking the object. A listener request that finds a socket silent for more than `HEARTBEAT_STALE_AFTER_S` (60 by default) closes it with the new code 4005 and receives 503 `offline` immediately, where it used to wait `RESPONSE_HEAD_TIMEOUT_S` for a 504. An app that never pings is not checked, so older apps behave as before. The contract version is now 0.3.0, and the server version 0.0.4.
- `GET /add`: a static page that a phone opens from the app's QR code. It reads the feed address from the URL fragment, which the relay never receives, and offers Copy link plus Overcast, Pocket Casts, and AntennaPod buttons, with copy-and-paste steps for Apple Podcasts, Castro, and Podcast Addict. It makes no D1 or Durable Object call. The contract version is now 0.2.0, and the server version 0.0.3.
- `scripts/load_instance.py` registers stand-in instances on a relay and drives listener requests at them. It reports latency percentiles, time to first byte, throughput, errors by status and `X-Culvert` marker, WebSocket close codes, and wake latency after an idle period. It rejects a non-local relay unless `--i-own-this-relay` is passed. The smoke job runs it as a short self-test.
- The deploy job can be started by hand from Actions with `workflow_dispatch`. It deploys only from `main`, with the same checks, `production` environment, and rollback record as a push.
- A test pins `invocation_logs = false`, traces off and no log consumer in `wrangler.toml`.
- `POST /admin/v1/bans/networks/from-instance/{tokenHash}` bans the network an instance last connected from. It responds like any network ban, 404 for an unknown or expired instance and 409 `no_network_recorded` for an instance with no network on record.
- A runtime kill switch: `PUT /admin/v1/limits/kill-switch` with `{"enabled": true}` enables or disables it with no deploy, and `GET /admin/v1/limits` returns the `KILL_SWITCH` var, the runtime flag, and the effective value. The var forces it on. The Worker reads the flag in the same D1 statement as the token lookup, checks it before the token, and rejects the requests of open sockets. Migration `0004_relay_settings.sql` adds the table.
- `KILL_SWITCH_RETRY_S` (default 900) sets the `Retry-After` of a 429 from the kill switch, so clients return soon after it is lifted. Bans and daily limits retain the seconds to the next UTC midnight.
- A D1 error on the token lookup, or on the registration of a new instance, returns 503 with `Retry-After: 30` and no `X-Culvert`, and logs the exception type name only. The listener path wakes no Durable Object for it.
- `contract/openapi.json` documents the 503 on `/v1/connect` and what `Retry-After` means on each 429.
- Daily limits per instance. Requests and bytes are counted in the instance's Durable Object and reset at UTC midnight. Over a limit, a listener or a connect receives 429 `limited` with `Retry-After` set to the seconds to the reset, and a live socket is closed with 4002: immediately for bytes, and when its last stream ends for requests. The numbers are the `DAILY_REQUESTS` and `DAILY_BYTES` vars, provisional until the load test, and an operator can override them and the stream limit per instance. `ready` reports the stream limit that applies.
- A registration limit per network (`REGISTRATIONS_PER_IP_DAY`) and a kill switch (`KILL_SWITCH`) that makes the Worker respond to every listener request and connect with 429 without waking an object. Networks are stored only as an HMAC under the `IP_HASH_SECRET` secret, with an IPv6 address cut to its /48, the same rule as AdSieve. Outside development, the relay refuses to register a new instance with 503 when that secret is missing.
- Idle expiry. A registration that has not been connected for `IDLE_EXPIRY_DAYS` expires with a tombstone in D1 and in the object, and its secret hash and network hash are dropped. An instance with a socket open is never idle. A tombstoned address returns 410 to listeners and to a connect and cannot be registered again, and an address that expires while its socket is open closes the socket with 4004. `TOMBSTONE_RETENTION_DAYS` lets an operator drop old tombstones.
- D1 and each object repair each other. An object checks its D1 row on every connect and once a day, and rewrites a missing row or a stale secret hash from its own storage. It adopts a tombstone, a ban, and limit overrides from D1, and writes back a tombstone that D1 lost at the next connect. A D1 row deleted while a socket is open is back within a day, and listeners receive 404 until then.
- One alarm per object runs the hourly usage flush, the daily check, and idle expiry. The flush writes only when there was traffic, so no listener request writes to D1. Usage retains request count, bytes, active seconds, and peak streams per instance per day for `USAGE_RETENTION_DAYS`, and the relay counts errors by class with no instance in them.
- The admin API under `/admin/v1`, described by the generated `contract/admin-openapi.json`: per-instance limit overrides, bans and unbans by token hash or network hash, a ban from a reported feed address that stores only the token hash, health and metrics. It requires the `ADMIN_TOKEN` secret and returns 404 without it. FastAPI is imported only when an authorized admin request arrives. A ban reaches the instance's object, which closes its socket with 4002.
- Operator webhooks on an hourly trigger, signed like MinusPod's and AdSieve's, for a daily cap exceeding 80 percent, a cap reached, a spike in registrations, and instances over their own limit. Payloads contain only counts. A relay with no `WEBHOOK_URL` sends nothing, and each event goes out at most five times per hour.
- The smoke test also covers limits, bans, expiry, self-heal, the kill switch, an unconfigured relay, a failing database, and a signed webhook. It checks that a ban from a feed address leaves only a hash in D1.
- A CI job compares the Worker packages a fresh sync resolves with the packages the smoke test ran, and the deploy job repeats the comparison before it touches production.

- The relay enforces the flow-control window: a binary frame that would take a stream past `windowBytes` unacknowledged is dropped, the app receives `err` `window_exceeded` with the stream ID, and the response is aborted. Frames still in flight for an id the relay ended are dropped without an error.
- A stream whose listener stalls while bytes wait for it is ended: the app receives `cancel`, the response is aborted, and the slot is free. The window is the `STALL_TIMEOUT_S` var.
- Secret rotation. `rotate` replaces the stored secret hash in D1 and then in the Durable Object, and the relay responds with `rotated`. After that, only the new secret connects. A malformed secret, or a write that fails, receives `err` `rotate_failed`; the old secret remains valid, and the socket remains open.
- Keepalive is the WebSocket control-frame ping from the app, answered by the platform without waking a hibernated object.
- `scripts/smoke_worker.py` also covers window enforcement, a slow listener with its peak unacknowledged bytes, stalled listeners, rotation with a forced failure, malformed frames followed by close 4003, and a socket that drops or is replaced before `res`.
- The relay refuses to start when `ACK_EVERY_BYTES` or `CHUNK_BYTES` exceeds `WINDOW_BYTES`.
- The relay rejects a listener request with 429, `X-Culvert: limited`, and `Retry-After: 5` when the instance already has `maxStreams` streams open, before any request reaches the app.
- Every listener response, the origin's and the relay's own, includes `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`, because all instances share a single origin.

- Relay skeleton, not yet deployed: a Python Worker and a Durable Object per instance that accept the instance's hibernating WebSocket, register a token on its first authenticated connect, and relay GET and HEAD requests as streams, with status and allowlisted header pass-through, `ack`, `cancel`, and the 404, 405, 410, 502, 503, and 504 responses from the design.
- `GET /v1/health` and `GET /v1/contract`, reporting the server and contract versions.
- D1 `instances` table and migration. The Worker returns 404 for an unknown token and 410 for a tombstoned token from a single primary-key read, without waking a Durable Object.
- `wrangler.toml` with the Durable Object binding, D1 binding with a placeholder ID, limit and retention vars, and app log lines on with invocation logs and traces off.
- `scripts/smoke_worker.py`, run in CI on every pull request: a local Worker, a stand-in instance, and a multi-megabyte byte-identical relay.
- `deploy` job on main, with version recording, D1 and Durable Object migrations, a deployed-version check, and rollback. It remains disabled until `CULVERT_DEPLOY_ENABLED` is set.
- `scripts/zone_setup.py`, which sets the zone's Cache Rule and Always Use HTTPS, with `--dry-run` and `--check`.
- Tests that replay the contract fixtures, and guards that the listener path imports only the standard library, that nothing calls the Cache API, and that no log call includes a request detail.
- Logo and icon in `assets/`, in light and dark versions, shown at the top of the README.
- Takedown request form, and the privacy and acceptable-use pages in `docs/`.
- Build plan in `docs/build-plan.md`.
- Design plan in `docs/design.md`.
- Defaults for limits, retention, and identity lengths in `backend/app/config.py`, pinned by tests.
- Contract 0.1.0 in `contract/`: frame specification, OpenAPI document and fixture transcripts, checked by tests.

### Changed

- The relay sends close codes 4002 and 4004 and responds to a connect with `429 limited`. The contract version remains 0.1.0 because the codes and statuses were already specified.
- The relay sends an `ack` when fewer than one chunk of window is left by its own count, as well as every 1 MiB drained. This ensures a body shorter than the interval, or the tail of a longer body, cannot leave the app waiting.
- The relay never sends close code 1001 because a Worker redeploy or an evicted object ends the socket without a close frame. The app treats a close without a code like 1001.
- An `err` from the app with a code the relay does not know ends that stream like `origin_error`.
- A listener whose request is waiting for a response when the instance's socket drops or is replaced receives 503 `offline`.
- Design and build plan updated: checked against MinusPod 2.104.31, and unknown addresses are answered from D1 without waking a Durable Object.
- Relay work merges and deploys in stages, one pull request per phase, and MinusPod vendors the contract fixtures pinned to a Culvert commit.

### Removed

- Template files that a Cloudflare Worker does not use: the React frontend, Docker and Compose files, nginx and supervisor configuration, Alembic, SQLAlchemy models, and the FastAPI application.
