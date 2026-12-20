# Culvert design

Status: draft 4, 2026-12-19. The relay is built and not deployed; see [status.md](status.md).
Checked against: MinusPod 2.104.31, AdSieve 0.7.1.
Hostname: `culvert.minuspod.app`

Items marked **OPEN** are undecided. Items marked **VERIFY** are facts not yet confirmed by test.

## 1. Problem and goal

Podcast apps that fetch feeds from their vendor's servers (Pocket Casts, Overcast, Castro) need a public feed URL. For a self-hosted MinusPod that means a tunnel, a reverse proxy or a port-forward, which is the main setup hurdle after Docker Compose.

Culvert gives an instance with no inbound access a public feed address from one setting. The instance dials out to the relay, and the relay passes podcast app requests down that connection.

Scope:

- Culvert serves only what a podcast app fetches: feeds, episode audio, artwork, transcripts, chapters and the OPML export. GET and HEAD only.
- It gives no access to the MinusPod web UI or API.
- It serves nothing while the instance is offline.
- It has no accounts, sign-up or payment.
- It does not hide traffic from the relay operator. TLS terminates at Cloudflare.

Culvert is a simplicity feature. Where two designs are otherwise equal, the one with less user friction wins.

## 2. Architecture

```
Podcast app --HTTPS--> Worker (router) --> Durable Object (one per instance)
                                                  ^
                                                  | WebSocket, opened from the instance
                                                  |
                                           MinusPod relay client
                                                  |
                                                  v in-process call
                                           MinusPod feed routes
```

- The Worker checks the URL shape, hashes the route token and reads that hash's row in D1. No row answers 404, a tombstone answers 410, and otherwise it hands off to the Durable Object named by the hash. Neither 404 nor 410 wakes a Durable Object.
- The Durable Object holds the instance socket, multiplexes listener requests over it and enforces that instance's limits. It uses SQLite storage and the Hibernation WebSocket API.
- The relay client is new code inside MinusPod. It keeps the socket up, turns each relayed request into a call to MinusPod's own feed routes and streams the answer back.
- D1 is the registry for the admin API and the Worker's lookup for listener requests, and holds a second copy of each secret hash and tombstone.

The relay runs on Cloudflare Workers, on the free plan to start, and is written in Python like AdSieve.

## 3. Identity

MinusPod generates three values, each 64 lowercase hex characters:

| Value | Visibility | Use |
|---|---|---|
| Route token | Public. In every remote feed URL. Sent to the relay. | Routes a request to the instance |
| Instance secret | Private. Sent to the relay on socket connect only. | Proves ownership of the route token |
| Slug key | Private. Never leaves MinusPod. | Keys the slug hash |

The model follows AdSieve's generated instance ID, with separate values. The AdSieve ID is not reused, so pattern submissions cannot be linked to listening traffic.

### 3.1 Trust on first use

The relay issues nothing. The first authenticated connect for an unseen route token states a secret, and the relay stores its hash. Every later connect must present the same secret.

- The Durable Object is named by `sha256(route_token)` and stores `sha256(instance_secret)`. No raw value is stored on the relay.
- First registration wins.
- One socket per instance. A new authenticated connect closes the previous socket.
- The instance secret can be rotated over an authenticated socket. Feed URLs do not change.

### 3.2 Remote URLs

```
https://culvert.minuspod.app/r/<route_token>/<slug_hash>?key=<feed_key>
https://culvert.minuspod.app/r/<route_token>/episodes/<slug_hash>/<episode_id>.mp3?key=<feed_key>
```

- `slug_hash` is `HMAC-SHA256(slug_key, slug)`, truncated to 16 hex characters. The show name does not appear in remote URLs.
- The HMAC key is the slug key's 64-character hex string as ASCII bytes. The slug is UTF-8.
- The hash is computed on request and never stored. Real slugs in the database do not change. The same slug key and slug always give the same hash.
- The relay treats everything after the route token as opaque.
- The slug hash keeps show names out of URLs, URL logs and vendor URL lists. The relay still passes the RSS itself, so it can see the show in transit.

URL lengths with a 64-character token, a 16-character slug hash and MinusPod's 12-character episode ID:

| URL | Global key (64) | Scoped key (81) |
|---|---|---|
| Feed | 181 | 198 |
| Audio | 207 | 224 |

All remote URLs stay under 255 characters. Pocket Casts has a known, unfixed problem with long private feed URLs and publishes no limit, so it is first in the test matrix.

### 3.3 Expiry

- A registration that has not connected for `IDLE_EXPIRY_DAYS` (default 90) is deleted by a Durable Object alarm.
- "Last connected" is the last moment a socket was open: a connect sets it, the socket closing sets it, and the daily alarm sets it while a socket is open. An instance with a socket open is never idle, however long the socket lives, and the idle period starts when the socket closes. The object keeps this time in its own storage. D1 keeps only the last-connected day, which a connect or the daily check while connected refreshes, so it is for the admin routes and not for expiry.
- On expiry the object writes the tombstone to D1 first and to its own storage last, drops everything else it holds and blanks the secret hash and the network hash in D1. The token hash and the tombstone stay. A tombstoned token cannot be registered again and answers 410. Without the tombstone, anyone holding an old feed URL could claim the address.
- An address that expires while its socket is open, because an operator tombstoned the D1 row, closes the socket with 4004 at the next daily check.
- Daily usage counters are dropped after `USAGE_RETENTION_DAYS` (default 30) by the hourly trigger.
- `TOMBSTONE_RETENTION_DAYS` defaults to keeping tombstones. When it is set, the object's alarm deletes the tombstone, in D1 and in its own storage, that many days after expiry, and the address can be claimed again.
- The relay reports the idle expiry at `/v1/contract`, so MinusPod shows the real number.

### 3.4 Second copy in D1

- At registration, secret rotation and tombstoning, the Durable Object also writes the hash or tombstone to D1, one write per event.
- A Durable Object that wakes with empty storage checks D1 before it accepts a first registration. If D1 has a record, the presented secret must match it.
- D1 is on the listener path (section 2), so a missing row means 404 for that instance's listeners until the row is back. The Durable Object checks its D1 row on every connect and on a daily alarm, and writes it back if missing, so a D1 restore heals itself.
- Either store can be lost without opening a takeover window. Only hashes are stored in both.
- Rotation writes D1 first and the Durable Object's storage last. The Durable Object's hash is what a connect checks while its storage exists, so it changes only once D1 already holds the new one, and a failed rotation never changes what the relay accepts. If the storage write fails after D1 succeeded, the relay writes the old hash back to D1 and answers `rotate_failed`. If that write-back fails too, D1 is ahead of the Durable Object, which keeps the old secret; the connect-time D1 check (C-6.3) rewrites D1 from the Durable Object. `rotated` is sent only after both writes. A malformed secret is `rotate_failed` and writes nothing.
- Which store wins is fixed per field. The object's storage wins for the secret hash and the registration day: a row that differs is rewritten from the object. A tombstone in either store wins over its absence in the other, because it only ever makes the relay stricter. D1 wins for bans and limit overrides, which an operator sets there, so the object adopts them at each connect and daily check. A missing row is rewritten from the object, with the ban state read from the `bans` table.
- A D1 failure during the connect-time check does not refuse an instance whose object has its storage: the object is authoritative, and the daily check moves up to a retry interval. A first registration, with empty storage, needs D1 and fails without it.
- An object whose storage and D1 row are both gone has nothing to compare with and registers the next connect as new. Only a tombstone survives such a loss, and only while one of the two stores holds it.

## 4. Wire protocol, version 1

### 4.1 Connect

`GET wss://culvert.minuspod.app/v1/connect` with headers `X-Culvert-Protocol`, `X-Culvert-Token`, `X-Culvert-Secret` and MinusPod's user agent. The relay answers 101 and sends `ready` with the limits in force, so limits can change without an app release.

### 4.2 Frames

Text frames, JSON:

| Type | Direction | Fields |
|---|---|---|
| `ready` | relay to app | `protocol`, `contract`, `maxStreams`, `windowBytes`, `chunkBytes`, `idleExpiryDays` |
| `req` | relay to app | `id`, `method`, `path`, `query`, `headers`, `clientIp` |
| `res` | app to relay | `id`, `status`, `headers` |
| `end` | app to relay | `id` |
| `ack` | relay to app | `id`, `bytes` |
| `cancel` | relay to app | `id` |
| `rotate` | app to relay | `secret` |
| `rotated` | relay to app | none |
| `err` | either | `id`, `code` |

Binary frames: a 4-byte big-endian request ID, then the payload. Default chunk 256 KiB.

### 4.3 Requests and responses

- Methods: GET and HEAD.
- Forwarded to the app: `Range`, `If-Range`, `If-None-Match`, `If-Modified-Since`, `User-Agent`, `Accept`, `Accept-Encoding`, and the listener's IP. MinusPod uses the IP for feed rate limits and Download History, and the user agent for the JIT blocklist. The relay stores and logs neither.
- Returned to the listener: `Content-Type`, `Content-Length`, `Content-Range`, `Accept-Ranges`, `Content-Encoding`, `ETag`, `Last-Modified`, `Cache-Control`, `Retry-After`, `Location`, `Content-Disposition`, `Referrer-Policy`.
- Status codes pass through as sent, including 206, 302, 304, 401, 410 and 503. JIT processing works unchanged: the origin's 503 and `Retry-After` reach the app as they do today.
- The relay adds `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox` to every listener response, the origin's and its own. All instances share one origin, so none may serve markup or script there. Content types and `Content-Disposition` are not restricted.
- The relay never parses RSS and never interprets ranges.

### 4.4 Caching

- The origin's `Cache-Control` passes through. Forcing `no-store` would stop apps sending conditional requests, and every poll would pull the full feed.
- The relay never calls the Workers Cache API. A test asserts it.
- The zone has a Cache Rule that bypasses cache for `culvert.minuspod.app`. This is a required step for any deployment and is in the operations doc and in MinusPod's "Cloudflare caching" section.

Transport:

- Every remote URL is HTTPS, with a certificate Cloudflare issues and renews for the hostname. The socket from the instance is `wss`. The instance needs no certificate of its own, even when its local address is plain HTTP.
- "Always Use HTTPS" is on for the hostname. This is a required step for any deployment, listed in the operations doc next to the Cache Rule.
- MinusPod writes only `https` remote URLs, in feeds, the copy button and OPML. The redirect is a backstop for a URL someone typed by hand.

### 4.5 Flow control

Workers WebSockets give no backpressure signal, so the protocol carries its own.

- The app may have at most `windowBytes` unacknowledged per stream. Default 4 MiB. The relay enforces it: a frame past the window is dropped, the app gets `err` `window_exceeded` and the response is aborted. The relay counts with the acks it has sent, which an app that follows the rule never exceeds.
- The relay sends `ack` as bytes drain to the listener. Default every 1 MiB, and also whenever fewer than one chunk of window is left by the relay's count. Acking at the interval alone would leave an app blocked behind a tail smaller than the interval. `ACK_EVERY_BYTES` and `CHUNK_BYTES` may not exceed `WINDOW_BYTES`; the relay fails at settings load otherwise.
- Acknowledged bytes have drained, so the Durable Object holds at most one window of undrained payload per stream.
- When a listener disconnects, the relay sends `cancel`. The app stops that one byte stream. `cancel` replaces the TCP close MinusPod sees today and never touches the processing queue. Only MinusPod cancels a job.
- A listener that stops reading is cut off the same way. A watcher task per body stream sleeps until `STALL_TIMEOUT_S` (default 60) after the last drained byte, and ends the stream if bytes still wait and none drained: `cancel` to the app, the response aborted, the slot freed. It is a plain timer in the request's context: the stream's open response keeps the Durable Object in memory, and ending the stream cancels the timer. A stream with nothing waiting is the app's to finish, so a slow app is not cut off. One stuck listener otherwise holds one of the eight slots forever.

### 4.6 Failure behavior

| Case | Listener sees |
|---|---|
| Token never registered (no D1 row) | 404, answered by the Worker |
| Token tombstoned | 410, answered by the Worker |
| Instance registered, socket down | 503, `Retry-After: 300`, `X-Culvert: offline` |
| Instance banned, over a limit, or already at its stream cap | 429, `Retry-After`, `X-Culvert: limited` |
| The D1 lookup fails | 503, `Retry-After: 30`, no `X-Culvert`, answered by the Worker |
| No `res` within 30 s | 504, `X-Culvert: timeout` |
| Socket drops mid-stream | Response aborted. The app resumes with `Range`. |
| Listener stops reading for `STALL_TIMEOUT_S` | Response aborted, `cancel` to the app |
| Socket drops or is replaced before `res` | 503, `Retry-After: 300`, `X-Culvert: offline` |
| Method other than GET or HEAD | 405 |
| App could not produce a response | 502, `X-Culvert: origin_error` |
| Origin 503 (JIT, awaiting approval) | The origin's 503 and headers, no `X-Culvert` header |

- An offline instance always answers 503. The relay keeps no feed copy.
- The app reconnects with exponential backoff and jitter.
- Keepalive is the WebSocket control-frame ping from the app. The runtime answers it without waking a hibernated Durable Object. There is no text ping pair, and the relay sends no pings. Checked on local workerd: after the object had been idle for 15 seconds, pings were answered in about 1 ms and neither the constructor nor `webSocketMessage` ran, while an ordinary frame after the same idle time did wake it.
- A redeploy or an evicted Durable Object ends the socket with no close frame. The app sees an abnormal close without a code and reconnects with backoff, as for 1001, which the relay cannot send. Local workerd stopped mid-stream gave the client close code 1006 and no close frame.

### 4.7 Contract version

The contract has its own version, reported at `/v1/contract` and in `ready`. MinusPod pins a version and checks it strictly, by the rule in its `community_contract.py`: same major, relay minor equal or newer. On a mismatch MinusPod pauses Culvert and reports that the relay version is not supported.

## 5. Relay service

### 5.1 Python rules

Python was chosen so the relay can be maintained alongside AdSieve. Two rules keep it inside the platform's budget:

- Audio bytes are never converted into Python objects. The Durable Object reads the 4-byte request ID and hands the JavaScript buffer to the response stream.
- The listener path and the Durable Object import only the standard library, because every wake from hibernation pays for top-level imports.

Reference point: AdSieve's FastAPI Worker measures 10 to 159 ms of CPU per request against the free plan's 10 ms figure (AdSieve changelog, 0.7.1). Culvert's cost per frame is unknown until the load test measures it.

Because the free plan already tolerates AdSieve, Python is expected to fit. The load test measures it, and no fallback is chosen unless the data calls for one.

Route handling is split:

- The listener path, the socket and the Durable Object use plain handlers with no framework.
- The admin routes use FastAPI, for validation and a generated OpenAPI document as in AdSieve. FastAPI is imported only when an admin request arrives. Nothing on the listener path may import it.

### 5.2 Routes

| Route | Purpose |
|---|---|
| `GET, HEAD /r/<token>/<path>` | Listener traffic |
| `GET /v1/connect` | Instance socket |
| `GET /v1/contract` | Contract version and public limits |
| `GET /v1/health` | Liveness |
| `/admin/v1/*` | Limits, bans, health, metrics. Admin token as a Worker secret. |

The Worker rejects any path that is not one of the shapes MinusPod's feed routes serve, without waking a Durable Object. A well-formed token with no D1 row is answered 404 and a tombstoned one 410, also without waking one. `/v1/connect` is not checked this way: an unseen token still reaches its Durable Object to register, guarded by the registration rate limit.

### 5.3 Admin API

The routes live under `/admin/v1`, take `Authorization: Bearer <ADMIN_TOKEN>` and are documented in `contract/admin-openapi.json`, which is generated from the FastAPI app and never edited by hand. A token under 32 characters, or none, turns the routes off: they answer 404 as if absent. A wrong or missing token is 401. Both answers come from the Worker before FastAPI is imported, so an unauthorized request costs no import.

- Limits: `PUT /instances/{tokenHash}/limits` sets per-instance overrides for streams, daily requests and daily bytes. `GET /limits` shows the defaults and the kill switch. `PUT /limits/kill-switch` sets or clears the runtime kill switch. The `KILL_SWITCH` var is a deploy-time override that forces it on. The flag is a row in `relay_settings` that the Worker reads in the same statement as the token lookup, so the listener path makes one D1 query. Open sockets stay open, because a Worker cannot enumerate Durable Objects, and their requests are refused at the Worker.
- Bans: ban and unban by token hash or by network hash. A ban can also come from a reported feed URL, or name the network an instance last connected from by its token hash. The URL route takes the URL in the body, hashes the token in it and stores only the hash. It never stores or logs the URL, the path or the key, and a validation failure does not echo the input. A reason is free text up to 200 characters and may not contain an address or a long hex value.
- Health: the relay's version, instances seen today, instances with traffic today and the day's error counts by class with each as a percentage of the listener requests that reached an object. There is no live socket count: a Durable Object cannot be enumerated, and writing at every connect and disconnect would spend the D1 write cap. "Seen today" counts instances whose last-connected day is today, which a connect or the daily check while connected sets.
- Metrics: totals for requests, bytes and Durable Object duration against the plan caps, and the busiest instances by usage today. The totals are read from the `usage` table, so they lag by up to the flush interval, and the duration, request and write figures are estimates (section 5.8).

A ban or a limit change is written to D1 and then pushed to that instance's Durable Object by name, since the object is named by the token hash. The object re-reads D1, closes its socket with 4002 if the instance is now limited, and keeps a ban flag of its own. If the push fails the D1 change holds: the Worker answers a banned token 429 from its row, and the object adopts the change at its next connect or daily check. A network ban reaches the instances whose last connect came from that network.

Metrics lag by up to an hour. Limit enforcement is immediate, because it happens inside each Durable Object.

### 5.4 Stored data

Durable Object, per instance: token hash, secret hash, tombstone, banned flag, counters for the current window.

D1, three tables. The Worker reads `instances` by token hash on every listener request:

| Table | Columns |
|---|---|
| `usage` | token hash, day, request count, bytes relayed, active seconds, peak concurrent streams |
| `instances` | token hash, secret hash, registration day, last-connected day, salted IP hash of the registration, salted IP hash of the last connect, limit overrides, tombstone flag |
| `bans` | token hash or IP hash, reason, date |

- The Worker's one D1 query per listener request is a primary-key lookup plus the kill switch row, and it is the only database call on the listener path.
- Each Durable Object flushes its usage on an hourly alarm if it had traffic, so no single request causes a D1 write.
- A ban by token hash is also set as a flag in that instance's Durable Object.
- D1 has point-in-time restore, 7 days on the free plan. A daily export to B2, as AdSieve does, is optional, because nothing in D1 is irreplaceable.
- Never stored anywhere: route token, instance secret, slug key, paths, slug hashes, query strings, feed keys, listener IPs, user agents, show or episode identifiers.
- The `instances` table also carries a ban mirror and the day of expiry. The ban lives in `bans`; the column lets the Worker answer a banned token 429 from the row it already reads, without waking an object.
- A fourth table, `relay_counters`, holds relay-wide counts with no instance in them: errors by class per day, and the operator notices sent per hour.
- A fifth table, `relay_settings`, holds the runtime kill switch flag.
- Each Durable Object also keeps its counters, schedule and last-connected time in its own storage.

### 5.5 Limits

Free plan caps fail for the whole account at once, so per-instance caps exist from the first release.

- Concurrent streams per instance: 8.
- A stream whose listener drains nothing for 60 seconds is ended (`STALL_TIMEOUT_S`), so a stuck listener cannot hold a slot.
- Per-instance daily request and byte thresholds, set by the `DAILY_REQUESTS` and `DAILY_BYTES` Worker vars, with per-instance overrides in `instances`.
- Registration rate limit per source IP hash, `REGISTRATIONS_PER_IP_DAY`. It counts instances registered today from the network, by a hash written only at registration. A later connect from another network does not change the count, and the limit needs no table of its own. The count and the insert are one SQL statement, which SQLite runs atomically, so concurrent first connects from one network cannot all pass the check. A row put back by the self-heal has no registration network and is not counted. The hash is salted with the `IP_HASH_SECRET` Worker secret, and an IPv6 address is cut to its /48 first, as in AdSieve, so one network counts once. An IPv4-mapped IPv6 address counts as the IPv4 address.
- A global kill switch, the `KILL_SWITCH` var or the runtime flag that `PUT /admin/v1/limits/kill-switch` sets in D1. While either is on the Worker answers every listener request and connect with 429 and wakes no object. It checks the switch first, so an unknown or tombstoned token gets 429 too. Open sockets stay open, and their requests are refused at the Worker. `Retry-After` is `KILL_SWITCH_RETRY_S` (default 900), so clients return soon after the switch is cleared.
- Limits are best effort. An ID is free to regenerate, with the IP hash as the backstop.
- Over a limit, a listener gets 429 `limited` with `Retry-After` set to the seconds to the next UTC midnight. A connect gets the same. A live socket is closed with 4002: at once when its bytes pass the daily limit, so a stream can be cut, and once its last stream ends when its requests pass the daily limit, so a running stream is never cut for a request count. Per-instance counters live in the object, reset at the day boundary and are saved once per finished stream. An object evicted mid-stream loses that stream's counts, so an instance can overshoot by a stream, and a frame in flight can pass the byte limit by one chunk.
- The relay refuses to register a new instance outside development when `IP_HASH_SECRET` is missing or under 32 characters, with 503. AdSieve fails closed the same way, for every write and in every environment. Culvert refuses only the registration, because an instance that is already registered can still be served without the hash; it stops recording the network. In development the hash is skipped, with no network ban and no registration limit, so a local run needs no secret. The environment is the `ENVIRONMENT` var, which `wrangler.toml` sets to `production`.

**OPEN 5b**: default values for the daily thresholds and the registration rate limit. Set after the load test. Until then the shipped defaults are provisional placeholders chosen to be conservative: 2000 requests and 2 GiB per instance per day, and 5 registrations per network per day. They are named vars in `wrangler.toml`, and `GET /admin/v1/limits` marks them provisional.

### 5.6 Capacity on the free plan

- Durable Objects: 100,000 requests and 13,000 GB-s of duration per day, across the account. Duration is billed at a flat 128 MB, so the cap is about 28 hours of active relaying per day across all instances.
- A connected, idle instance costs nothing while hibernated.
- Incoming WebSocket frames bill at 20:1.
- D1: 100,000 row writes per day and 5 million rows read per day. Each listener request reads two: the instance row and the kill switch row.
- Workers do not limit response body size, so an episode of any size streams through. The 100 MB limit on the Free and Pro plans applies to request bodies only.
- A WebSocket message may be up to 32 MiB. Frames here are 256 KiB.
- Workers: 100,000 requests per day on the free plan, across the account, counted by the Worker for every listener request, connect and admin call.
- Durable Object storage on SQLite bills rows read and written. The free plan allows 100,000 rows written per day, and each `put`, each delete and each `setAlarm` is one row. A finished listener stream writes one row (its counters), a connect writes a few, and the alarm writes its schedule.
- The free plan allows 5 cron triggers per account, shared with AdSieve. Culvert uses one.
- Past a cap, further operations fail until the daily reset. There is no bill.
- Moving to the paid plan is a plan switch with no code or URL change.

### 5.7 Logging and privacy

- `wrangler.toml` follows AdSieve: app log lines on, invocation logs off, traces off.
- Log fields: hour-rounded timestamp, route class, status, bytes, error class.
- Never logged: path, query, token, token hash, listener IP, user agent, range values.

The privacy statement makes four points:

1. The relay stores no content and caches nothing.
2. Logs carry no instance or listener identifiers.
3. Per-instance request and byte totals are kept by token hash, for limit enforcement, and dropped on a short window.
4. Traffic is visible in transit to the relay operator and Cloudflare.

### 5.8 Operator notifications

The free plan's caps stop the relay for everyone, so the operator is told before one is reached.

- Webhooks in the same payload shape and HMAC signature MinusPod and AdSieve use, set with the `WEBHOOK_URL` and `WEBHOOK_SECRET` Worker secrets. The body is `{"event", "timestamp", ...fields}` and `X-MinusPod-Signature` is `sha256=` and the HMAC-SHA256 of the body under the secret. They are optional, and a relay with no URL sends nothing and writes nothing.
- Events: a daily cap passing 80 percent (`Relay Cap Warning`), a cap reached (`Relay Cap Reached`), a spike in registrations (`Relay Registration Spike`), instances passing their own limit (`Relay Instances Over Limit`). The caps watched are Durable Object requests, Durable Object duration, D1 writes and Worker requests, set by `CAP_DO_REQUESTS`, `CAP_DO_GB_S`, `CAP_D1_WRITES` and `CAP_WORKER_REQUESTS`, and the warning level by `CAP_WARN_PERCENT`.
- A payload holds counts and percentages only: the cap's name, the amount used, the limit, the percent, the number of registrations today or the number of instances over their limit. It never holds a token, a token hash, a network hash or an address, because privacy point 2 says nothing identifies a server outside the stores, and a count is enough to act on. Naming an instance is what the admin routes are for.
- Usage is read from the totals the Durable Objects flush to D1, checked on an hourly trigger, so a warning can lag by up to an hour. The totals are estimates. Worker requests are the relayed listener requests, which leaves out requests the Worker answered alone. Durable Object requests add the incoming frames at 20 to 1, from bytes over the chunk size. Duration is active seconds at 128 MB. D1 writes are at least one per instance with traffic plus one per instance seen today, and the Cloudflare dashboard has the true figures.
- Each cap level and each spike goes out once per UTC day, and an event name goes out at most 5 times an hour, with one `Notifications Suppressed` notice for the rest, as in AdSieve. Delivery runs only on the hourly trigger, so it never delays or fails a relayed request. A receiver that fails is tried twice and then skipped, and the event is not retried.

### 5.9 Complaints and acceptable use

Complaints are handled the way AdSieve handles takedowns.

- A takedown request form in the repository, a GitHub issue. It is public, so the form tells the reporter to remove everything from `?key=` onward before pasting a feed URL.
- A short acceptable-use statement, linked from MinusPod's enable prompt. The relay is for a person's own listening, a remote feed URL is not to be shared publicly, and the operator may limit or ban an instance.
- On a valid request the operator bans the instance from the reported URL. The relay stores no content and sees only hashed slugs, so it cannot inspect or remove anything. Banning the instance is its only action.

### 5.10 Access and hosting

- The official relay is open to anyone, with no sign-up. Limits are tightened only if usage requires it.
- The relay is a conduit. It stores no content, and relayed traffic passes through the operator's Cloudflare account.
- Cloudflare enforcement is per account, so a complaint or a terms action against a relay can affect everything else on the same account. Cloudflare's terms exempt its Developer Platform from the large-file restriction on its CDN. That exemption is written around content hosted on Cloudflare, and passing audio through a Worker from an outside origin is not clearly covered. Anyone running a relay should weigh both.
- The relay is built and tested on the current Cloudflare account. The whole `minuspod.app` zone moves to another account later, so the hostname and every feed URL stay the same.
- That move separates the project from other zones, but Culvert still shares a zone with the docs, demo and AdSieve.
- Anyone can deploy their own relay and point MinusPod at it.

### 5.11 The alarm

A Durable Object has one alarm slot. Three jobs share it: the usage flush, the daily D1 check and idle expiry, and a fourth, the tombstone purge, when `TOMBSTONE_RETENTION_DAYS` is set.

- Each job keeps a due time, stored with the object. The alarm is set to the earliest one, and only when that time changed, since each `setAlarm` is a row written. When it fires every job that is due runs, in the order flush, check, expire, purge, so an expiring instance writes its usage first.
- The flush is due one `FLUSH_INTERVAL_S` (default 3600) after the first traffic since the last flush, so an instance with no traffic has no flush due and writes nothing. It adds the counters to the instance's `usage` row for each day it covers, and the error counts to `relay_counters`, in one D1 batch. A failed write keeps the counters and tries again after a retry interval, and a counter added while the write ran stays for the next flush.
- The check is due `CHECK_INTERVAL_S` (default 86400) after the last one. It compares the D1 row with the object (section 3.4), refreshes the last-connected day while a socket is open, adopts bans and overrides, and closes the socket with 4002 or 4004 if the instance is now limited or expired.
- Expiry is due when the idle period ends. At that time a socket that is open restarts the period. Otherwise the registration expires (section 3.3).
- A job that throws is retried after `ALARM_RETRY_S`, and the others still run. The alarm handler never lets an exception out, because the platform retries an uncaught one only six times. A connect, a socket closing, a finished stream and an operator's refresh all update the due times.
- The stall watcher of section 4.5 does not use the alarm. Its timer lives in the request's context.

The alarm adds one Durable Object request a day for each registered instance, whether it is connected or not, until the instance expires. Alarm invocations count as requests, and a connected instance's check wakes it from hibernation once a day.

## 6. MinusPod changes

### 6.1 Settings and secrets

- `culvert_enabled`, default off.
- `culvert_server_url`, default `https://culvert.minuspod.app`, HTTPS only except localhost, validated like the AdSieve server URL.
- Route token, instance secret and slug key are stored through the encrypted secret path (`Database.get_secret`, `set_secret`), like `community_instance_id`. API tokens cannot read or set them.
- Secret encryption must be set up to enable Culvert, the same rule AdSieve has for contributing.
- The three values live in the settings table, so every database backup already contains them. A restore with the saved encryption key brings back the same remote URLs.

### 6.2 Relay client

- New module, new dependency `websockets`.
- Runs only in the background leader (`_try_become_background_leader`), so there is one socket per install whatever the Gunicorn worker count.
- One reader thread owns the socket and dispatches frames.
- A pool of 8 worker threads, matching the stream cap, handles requests. Each calls the Flask app in process and streams the response back as frames.
- Each call is flagged as a feed-listener request (`minuspod.feed_listener` in the WSGI environ), so `_gate_feed_listener` and `FEED_LISTENER_ENDPOINTS` enforce the same allowlist the feed-only port uses.
- The listener's IP is set directly on the in-process request, so no forwarded-header trust is involved.
- It needs no extra port and no bind configuration.
- The client writes its own access line through `redact_feed_credentials`, because an in-process call skips Gunicorn's access log.
- Starts and stops on a settings change without a restart.

### 6.3 Remote address alongside the local one

Culvert adds a second address next to the instance's own feed address.

- A request that arrives through Culvert is served a feed with remote URLs. A request that arrives directly is served the normal address, as today.
- Enabling or disabling Culvert changes no local subscription and no slug.
- `BASE_URL` is not involved.
- A podcast app subscription is one URL. Moving a show between local and remote means re-adding it in the app. The OPML export is the bulk path.

UI and API:

- The copy button becomes a dropdown: copy local feed, copy remote feed. Remote appears only when Culvert is on.
- Feed objects in the API return both addresses.
- OPML export, which is a UI feature, gets an option to write Culvert addresses or local ones. The option appears only when Culvert is on.
- The Recents feed is supported through Culvert. Its own path is fixed and names no show, so it is not hashed. The episodes inside it use hashed slugs like any other, and a key scoped to Recents works unchanged.

Sync targets:

- gPodder sync and Audiobookshelf sync each have their own setting for which address to push, local or remote. The default is local, and the remote choice appears only when Culvert is on.
- Changing the setting re-pushes on the next run. gPodder sync already reconciles against the table of what it pushed.
- When Culvert is turned off, a target set to remote keeps its addresses and Settings shows a warning. It does not fall back to local, because that would swap subscriptions on other devices twice for what may be a short pause.
- When the address is reset, targets set to remote push the new addresses on their next run.

How the remote feed is produced:

- `serve_rss` keeps one cached feed per show with the feed address baked in, and re-fetches from the publisher when the cached address differs from the current one. Treating Culvert as a second address would make local and remote requests invalidate each other's cache.
- So the cache is written once, with local links and real slugs, and Culvert never touches it.
- A request that arrives through Culvert has its links rewritten in the copy being sent: the local address becomes the Culvert address, and each slug becomes its hash. This is the same point where `_personalize_rss_for_subscriber` already swaps in a scoped subscriber's key.
- A serve-time address rewrite already exists in MinusPod: `_on_served_address` re-points cached feed links to the address a request came in on (since 2.104.31). The Culvert rewrite extends it with the Culvert address and the slug hash.
- The rewrite is deterministic, so conditional requests still get a 304.

Measured cost of the rewrite on a synthetic feed with four keyed links per episode, on a small test machine:

| Episodes | Feed size | Rewrite | Gzip, already paid today |
|---|---|---|---|
| 100 | 0.2 MB | 0.2 ms | 0.5 ms |
| 500 | 1.0 MB | 0.8 ms | 1.3 ms |
| 2,000 | 3.9 MB | 3.1 ms | 5.1 ms |

If the rewrite ever shows up as a cost on a real instance, the fallback is a second cached copy per show.

### 6.4 Enable, disable, reset

The UI label is "Culvert (feed relay)", so the function is clear to someone who has not seen the name. It is marked Beta at first release.

Enabling, from Settings or from first-run setup:

1. The user switches Culvert on.
2. One prompt explains that the address is public through the relay and that the relay operator can see traffic in transit. It also says the server must stay on, and that feed keys will be turned on if they are off.
3. On confirm, MinusPod generates the three values, connects, and shows the connection state.
4. Each feed then offers a remote address next to its local one.

Connection states shown in Settings and in the status API: connected, reconnecting, offline, limited, plus the last error.

- Disable closes the socket and keeps the three values. Remote URLs answer 503 while off and work again, unchanged, when Culvert is turned back on.
- Reset address is a separate action behind a warning. It creates new values and new remote URLs.
- Changing the relay server is a reset. The values are rotated, so nothing registered with one relay is ever presented to another. The user is warned first that every remote URL changes, and the old relay's registration expires on its own.
- While disabled, Settings shows how long until the relay expires the address.
- MinusPod never regenerates values silently. When the values are missing, unreadable or rejected, it shows a specific state and waits for the user. The states are address lost, secret rejected, address in use by another instance, and relay version not supported.
- Culvert is unavailable in demo mode.
- The MinusPod side is built on a feature branch and merged when the path works end to end.

### 6.5 Authenticated feeds

- Culvert requires the global Authenticated feeds setting.
- Authenticated feeds is on by default for new installs, so enabling Culvert later changes no local URL.
- An existing install with keys off has them turned on when Culvert is enabled. Local URLs change once. The enable prompt says so before the user confirms and points at the OPML export.
- Authenticated feeds cannot be turned off while Culvert is on.
- An upgrade does not change the setting on an existing install.
- A request that arrives through Culvert without a valid feed key is refused before any processing starts, whatever the public processing setting is. Compose turns public processing off. The macOS app turns it on, for ease of use on a home network, and that default is Mac only.

### 6.6 First-run setup

A "Feed access" step asks how the podcast app will reach MinusPod:

| Option | Meaning | Help link |
|---|---|---|
| Culvert relay | A public address with nothing to configure | `docs/culvert.md` |
| My own address | A reverse proxy or tunnel the user runs | `security-and-storage.md`, "Cloudflare tunnel" and "Feed-only port" |
| Local network only | Works with apps that fetch on the device. Apps that fetch from their own servers, such as Pocket Casts, will not work. | `security-and-storage.md`, "Local access" |

Choosing Culvert shows a short disclosure first: the relay operator can see traffic in transit, and the server must stay on. All three choices can be changed later in Settings, which carries the same help links.

### 6.7 macOS app

MinusPod's macOS app (MinusPod pull request 1232, released in 2.104.30) is a signed app with a menu bar launcher, for people who will not run Docker.

What the app already provides:

- It is not sandboxed, so the outbound connection needs no extra entitlement.
- It runs one Gunicorn worker, so there is one relay socket.
- Setup has the user save the encryption key, which Culvert needs for its secrets.
- "Open at Login" brings the instance back after a restart.
- A dependency added to `requirements.txt` is bundled and signed by the existing build.

The contract check is strict, so a Mac app that is too old for a relay's major version pauses Culvert. MinusPod's existing in-app update check is what tells that user to update, and the paused state names the reason.

What Culvert adds on the Mac:

- A sleeping Mac answers 503 on every remote feed, so the launcher keeps the Mac from idle-sleeping while Culvert is on. A menu item turns this off, and it is on by default. A closed laptop lid still sleeps, and the docs say so.
- On wake and on a network change, the launcher tells the server to reconnect at once.
- The app skips the feed address step today because it supplies the address itself. The "Feed access" step appears on the Mac with two choices, Culvert relay and Local network only. Culvert is the suggested one, because it is the only address that works on every phone and never changes. The app-supplied address stays the local address.
- The menu bar status line shows the Culvert state.
- The launcher's quit watchdog allows 15 seconds, so the client closes its socket as soon as shutdown starts.
- With "Allow Other Devices on My Network" off, the server listens on `127.0.0.1` only. Culvert still works, because relayed requests are handled in process. That gives a remote-only setup with no inbound port and no firewall prompt.

#### The local address on a Mac

The app supplies the local address as the Mac's `.local` name, or its IPv4 address when it has no name. Neither works for every device:

- The `.local` name survives an IP change, but it resolves by multicast. Apple devices resolve it. Some Android versions and apps do not, and some Wi-Fi networks block multicast between devices.
- The IP address resolves everywhere, but it changes with DHCP and with every new network.

Before 2.104.31 a feed fetched by IP still carried links on the `.local` name, so a phone could load the feed and then fail on every episode. MinusPod 2.104.31 fixed this with two changes that need no address choice from the user.

Mirroring:

- A served feed uses the address the request came in on. `served_base_url()` in `src/base_url.py` returns that address when it is the Mac's own IP, its `.local` name or localhost, and the canonical address otherwise. MinusPod never builds a link from an arbitrary request header.
- `_on_served_address()` in `src/main_app/routes.py` re-points the cached feed links at serve time. Chapters and OPML use `served_base_url()` too. The cache is never rewritten.

"Add to My Phone":

- A menu item shows a QR code and replaces "Copy Address for Other Devices", which made the user pick an address and type it.
- The code opens a `/pair/<token>` page served by MinusPod and reached by IP, which resolves on any device on the network. Pairing API routes back it.
- The page tests from the phone whether the Mac's name resolves there, and uses the name if it does, so links survive an IP change. Otherwise it uses the IP. It lists the feeds with subscribe buttons.

A phone that subscribed by IP still breaks when the IP changes. MinusPod notifies the user when the Mac's IP changes and a phone was added by IP, and the user scans again. The remote address does not change at all.

**VERIFY**: the bundled Python trusts the relay's certificate. The client builds its TLS context from `certifi` on every platform, and the Mac smoke test opens a TLS connection to prove it.

### 6.8 Docs

MinusPod gets a new `docs/culvert.md` and updates to `security-and-storage.md`, `feeds-and-usage.md`, `environment-variables.md`, `installation.md`, `feature-index.md` and `limitations.md`. Default-on feed keys get their own line in the release notes.

## 7. Data loss

| What is lost | What the user sees | What they do |
|---|---|---|
| D1 registry | Listeners of an affected instance get 404 until its next connect or the daily check, at most a day. The object writes its limit overrides back with the row, so only bans are lost and must be set again. | Nothing for the address; set the bans again |
| A Durable Object's storage | Nothing. The instance re-registers on its next connect. | Nothing |
| The instance's values, database backup available | Feeds fail while the server is down, then resume on the same URLs | Restore the backup with the saved encryption key |
| The instance's values, no backup | Every remote feed fails to refresh. Old URLs answer 503, then 410 after expiry. | Enable Culvert again, re-add feeds from the remote OPML |
| Encryption key lost, database intact | Same as no backup | Same |
| Database restored from before a reset | The relay rejects the connection | Enable again, re-add feeds |
| The same backup running on two machines | Feeds flap as each connect closes the other | Turn Culvert off on one |

The relay holds nothing a user needs back. The instance is the source of truth for an address, and the relay keeps only a hash to check against. Old URLs cannot be redirected to new ones, because without the secret nobody can prove they owned the old address.

## 8. Testing

- Relay tests cover auth, registration, rotation, tombstones, framing, flow control, limits, error mapping, the D1 lookup (404 and 410 without waking a Durable Object), and the D1 mirror and its self-heal. One test fails if a forbidden field is logged, and another if the Cache API is called.
- MinusPod tests run the relay client against an in-repo fake relay that replays the contract fixtures. They cover reconnect, multiplexing, the window, `cancel` leaving the queue alone, JIT 503 pass-through, range requests, HEAD and the slug hash round trip.
- MinusPod vendors `contract/fixtures` into its `tests/fixtures/culvert`, with the Culvert commit SHA (on main) recorded beside it, the same way it vendors AdSieve's fixtures. A contract change is re-vendored in step.
- End to end, MinusPod runs against a local relay, then against the deployed one.
- The load test uses one large episode, many small feed polls, 8 parallel streams and a slow listener.
- The app matrix is Pocket Casts first, then Overcast, Castro, Apple Podcasts and AntennaPod.

## 9. Build order

The phases and tasks are in [build-plan.md](build-plan.md).

Culvert work merges in stages, one pull request per phase, so the deployed Worker always equals main. A `deploy` job on main does every deploy.

The load test on the free plan comes early, right after the relay skeleton, because a sustained stream is a different load from AdSieve's short requests. It measures CPU per frame and wake latency, and it passes on three checks:

- A full episode relays without the Worker being stopped for CPU.
- The first request after idle is fast enough that podcast apps do not time out.
- A day of realistic use by one instance is a small share of the daily caps.

## 10. Known limitations

- The relay operator and Cloudflare can see relayed traffic in transit.
- Free plan caps apply to the whole account. Exhausting one takes the relay down for everyone until the daily reset.
- The instance must be online.
- Resetting the address, or changing the relay hostname, breaks every remote subscription.
- A subscription moved between local and remote must be re-added in the podcast app.
- Limits are best effort.

## 11. To verify by test

- Cost of the serve-time link rewrite on a real instance.
- Gzipped RSS passes through without the Worker re-encoding it.
- CPU per frame for a Python Durable Object relaying 256 KiB frames on the free plan.
- Wake latency from hibernation with standard-library imports only.
- Latency the D1 lookup adds to a listener request.
- Hibernation holds across idle periods at the chosen keepalive interval.
- On macOS, the bundled Python trusts the relay's certificate, and the socket stays up while the app sits in the background for hours.
- In-flight streams when the Worker is redeployed. Local workerd gives a close with no code; confirm on the deployed relay that a redeploy does the same and that the app's backoff reconnects.
- How long the edge keeps a silent WebSocket open, and that the app's 30 second control-frame ping keeps a hibernated object hibernated on the deployed relay (local workerd only shows the object is not woken).
- Whether the Durable Object stays in memory for the whole of a slow listener's response, so the stall watcher's timer fires. Local workerd fires it; the deployed runtime needs the same check.
- Pocket Casts accepts feed and audio URLs at the lengths in section 3.2.
- No other project or trademark already uses the name Culvert.

Checked on local workerd while building the operations layer:

- A Python Durable Object's `alarm` handler runs, `ctx.storage.setAlarm` takes milliseconds since the epoch, and an alarm set a few seconds ahead fires on time. Idle expiry, the daily check and the usage flush were driven this way with short intervals. A deployed object needs the same check, including alarm retry after a failure.
- A Worker can call a Durable Object it names by hash with `stub.fetch(Request)`, and `stub.fetch(url, init)` raises `TypeError` in Python. The refresh push uses a `Request`.
- FastAPI on the ASGI adapter works, but a route or dependency declared with plain `def` runs in a thread pool and fails with "can't start new thread". Every admin route and dependency is `async def`.
- The first admin request pays for importing FastAPI and pydantic, measured once at about 1.1 s of wall time on a local run. Later requests took 12 to 40 ms. No other path imports them.
- The `/cdn-cgi/handler/scheduled` path runs the `scheduled` handler under `pywrangler dev --test-scheduled`.

## 12. Alternatives considered

| Alternative | Why not |
|---|---|
| Per-instance certificates with a relay that forwards TLS unopened, as Plex Relay does | The operator could not see traffic, but it needs a server instead of Workers, paid bandwidth, a certificate per instance, and certificate handling in MinusPod. Workers cannot pass TLS through. |
| A Cloudflare Tunnel per user with Workers VPC | Needs a `cloudflared` sidecar, and the bindings are declared one per host and port, which does not fit users who come and go. |
| Documenting a user-run tunnel or Tailscale Funnel only | Still works and stays documented as "My own address". Culvert exists for users who will not set one up. |
| A subdomain per instance | Needs wildcard DNS and a paid certificate. A path token on one hostname needs neither. |
| Deriving the route token from the instance secret | One value to back up, but the secret could not be rotated without changing every URL. |
| Keying the slug hash with the route token or the instance secret | The token is public, so show names could be guessed and confirmed. The secret would tie URLs to secret rotation. A separate local key avoids both. |
| Forcing `no-store` on relayed responses | Stops conditional requests, so every poll would download the whole feed. |
| A loopback port for relayed requests | An always-bound extra port could collide on host networking and stop MinusPod from starting. |
| Culvert replacing the instance's feed address | Every existing subscription would break when it was switched on or off. |
| Requiring feed keys on the Culvert path only | Two rules to explain. The global setting, on by default for new installs, gives one rule. |
| A second cached feed per show for Culvert | Doubles feed storage and must be kept in sync. Kept as the fallback for the serve-time rewrite. |
| Waking a Durable Object for every well-formed token | A scanner could use up the account-wide 100,000 daily Durable Object requests and stop the relay for every instance. The Worker checks D1 first. |
| Keeping a feed copy on the relay for offline instances | Breaks the rule that the relay stores nothing. |
| TypeScript for the relay | Lighter per event, but Python keeps the relay maintainable alongside AdSieve. |
| A lenient contract version check | Harder to predict than the strict rule AdSieve already uses. |
| A preview flag on the MinusPod client | Not worth the extra switch. A feature branch does the same job. |
