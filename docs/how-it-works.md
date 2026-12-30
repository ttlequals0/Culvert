# How it works

[< Docs index](README.md) | [Project README](../README.md)

How a request reaches a MinusPod or Audicle [instance](glossary.md#instance), and how the relay registers, limits, bans, and expires instances. Reasons for the choices are in [design.md](design.md). Frame details are in [contract/protocol.md](../contract/protocol.md). Diagrams of the main flows are in [workflows.md](workflows.md).

## Contents

- [Request path](#request-path)
- [Relay location](#relay-location)
- [Identity](#identity)
- [Remote URLs](#remote-urls)
- [Registration](#registration)
- [Wake and sleep](#wake-and-sleep)
- [Streams and flow control](#streams-and-flow-control)
- [Limits](#limits)
- [Bans](#bans)
- [Expiry](#expiry)
- [The alarm](#the-alarm)
- [Add page](#add-page)
- [Stored data](#stored-data)

## Request path

```
Podcast app --HTTPS--> Worker (router) --> Durable Object (one per instance)
                                                  ^
                                                  | WebSocket, opened from the instance
                                                  |
                                           App relay client
                                                  |
                                                  v in-process call
                                           App feed routes
```

- The Worker checks the URL shape, hashes the [route token](glossary.md#route-token) and reads that hash's row in [D1](glossary.md#d1). No row returns 404 with `X-Culvert: unknown_token`; a [tombstone](glossary.md#tombstone) returns 410; a ban returns 429. Otherwise, it hands off to the [Durable Object](glossary.md#durable-object) named by the hash. These lookup refusals wake no Durable Object; stream and daily limits are checked inside the object.
- The Durable Object holds the instance's socket, multiplexes [listener](glossary.md#listener) requests over it, and enforces that instance's limits. It uses SQLite storage and the Hibernation WebSocket API.
- The [app](glossary.md#app) is the relay client of MinusPod or Audicle. It keeps the socket up, turns each relayed request into a call to the app's own feed routes, and streams the response back.
- D1 is the registry for the admin API and the Worker's lookup for listener requests. It holds a second copy of each secret hash and tombstone.
- The Worker checks the `/r/<token>/<path>` shape and rejects methods other than GET and HEAD before any lookup. MinusPod checks the remaining path against its feed-listener allowlist. `/v1/connect` skips the D1 lookup: an unseen token still reaches its Durable Object to register, guarded by the registration limit.
- With Always Use HTTPS on, the zone responds with 301 to a plain `http` request before it reaches the Worker. In production, the Worker is the backstop and responds with 308 to the `https` address before anything else. `ALLOW_HTTP` lets a local run of the production settings skip this.
- The relay forwards a fixed set of request headers and the listener's IP to the app, and returns only allowlisted origin headers ([protocol.md](../contract/protocol.md#req)). It never parses RSS and never interprets ranges. [Security](security.md#hardening) lists the headers it adds.
- Every response the relay builds includes `Cache-Control: no-store`. A relayed response retains the origin's value, and the relay never calls the Workers Cache API. The zone requires a Cache Rule that bypasses cache for the hostname ([installation](installation.md#3-set-up-the-zone)).

## Relay location

- A listener's request enters Cloudflare at the edge nearest the listener.
- Each instance's Durable Object is created in a data center near the first connection from the app, so it sits close to the user's server. Nothing in Culvert sets this. It is Cloudflare's default ([data location](https://developers.cloudflare.com/durable-objects/reference/data-location/)).
- The object does not move after it is created. Cloudflare has said relocation is planned.
- A first connection made via a VPN places the object near the VPN's exit (inferred, not tested).
- South America, Africa, and the Middle East do not host objects. An instance there receives an object in the nearest region that does.
- Culvert sets no location hint and no jurisdiction. An `eu` jurisdiction option is possible later if users ask for data residency.
- The latency cost of a distant object has not been measured.

## Identity

The app generates three values, each 64 lowercase hex characters:

| Value | Visibility | Use |
|---|---|---|
| [Route token](glossary.md#route-token) | Public. In every remote feed URL, and sent to the relay. | Routes a request to the instance |
| [Instance secret](glossary.md#instance-secret) | Private. Sent on socket connect and secret rotation. | Proves ownership of the route token |
| [Show-name key](glossary.md#show-name-key) | Private. Never leaves the app. | Keys the [slug hash](glossary.md#slug-hash) |

The relay stores `sha256(route_token)` and `sha256(instance_secret)`, never the raw values. It never stores the show-name key.

## Remote URLs

```
https://relay.example.com/r/<route_token>/<slug_hash>?key=<feed_key>
https://relay.example.com/r/<route_token>/episodes/<slug_hash>/<episode_id>.mp3?key=<feed_key>
```

- `slug_hash` is `HMAC-SHA256(show-name key, slug)` truncated to 16 hex characters. The key is the 64-character hex string as ASCII bytes, and the slug is UTF-8. The hash is computed on request and never stored.
- The relay treats everything after the route token as opaque.
- Lengths in characters using `https://culvert.minuspod.app`, a 64-character token, a 16-character slug hash, and a 12-character episode ID:

  | URL | Global key (64) | Scoped key (81) |
  |---|---|---|
  | Feed | 181 | 198 |
  | Audio | 207 | 224 |

## Registration

The relay issues nothing. The first authenticated connect for an unseen token states a secret, and the relay stores its hash ([trust on first use](glossary.md#trust-on-first-use)). Every later connect must present the same secret.

- One socket per instance. A new authenticated connect closes the previous socket with 4001.
- The secret can be [rotated](glossary.md#rotation) over an authenticated socket. Feed URLs do not change. At most `ROTATIONS_PER_SOCKET` rotations succeed per socket. A rotation with the secret already in use writes nothing.
- Rotation writes D1 first and the object's storage last, and `rotated` is sent only after both. If the storage write fails after D1 succeeded, the relay writes the old hash back to D1 and returns `rotate_failed`. If that write-back fails as well, D1 is ahead of the object, and the next connect-time check rewrites D1 from the object. A malformed secret is `rotate_failed` and writes nothing.
- Registration requires `IP_HASH_SECRET` outside development: without it, a first connect receives 503. An already registered instance still works, but the relay stops recording its network.
- The registration limit counts instances registered today from one network, by a salted hash written only at registration. The count and the insert are one SQL statement, so concurrent first connects from one network cannot all pass. An IPv6 address is truncated to its /48 before hashing, and an IPv4-mapped IPv6 address counts as IPv4.

### Two copies and who wins

At registration, rotation, and tombstoning, the object also writes the hash or tombstone to D1, one write per event.

- An object that wakes with empty storage checks D1 before accepting a first registration. If D1 has a record, the presented secret must match it.
- The object checks its D1 row on every connect and on the daily alarm and writes it back if missing, so a D1 restore heals itself. A missing row means 404 for that instance's listeners until it is back.
- Either store can restore the registration from the other while that copy remains. Which one takes precedence per field is listed in [security.md](security.md#stores-and-which-one-wins). The object adopts bans and overrides from D1 at each connect and daily check.
- A D1 failure during the connect-time check does not reject an instance whose object has its storage, and the check retries after `ALARM_RETRY_S`. A first registration, with empty storage, requires D1 and fails without it.
- An object whose storage and D1 row are both gone registers the next connect as new. A tombstone protects the address only while at least one copy remains.

## Wake and sleep

A connected, idle instance costs nothing while its Durable Object [hibernates](glossary.md#hibernation).

- Keepalive is the WebSocket control-frame ping from the app. The runtime answers it without waking the object, and the relay sends no pings. An ordinary frame does [wake](glossary.md#wake) the object ([status.md](status.md#checked-on-local-workerd-only)).
- The heartbeat finds a socket that is attached but dead, for example, on a machine that went to sleep. The `ready` frame tells the app to send the text `ping` every `HEARTBEAT_INTERVAL_S`. The runtime answers `pong` without waking the object and notes the time. A listener request that finds a socket silent for more than `HEARTBEAT_STALE_AFTER_S` closes it with 4005 and responds with 503 `offline` immediately, instead of waiting `RESPONSE_HEAD_TIMEOUT_S` for a 504. A frame of any type from the app counts as a sign of life just as a `ping` does, so an app busy sending a large response is not dropped when its `ping` arrives late. An app that never pings is not checked.
- A redeploy or an evicted object ends the socket without a close frame. The app sees an abnormal close without a code and reconnects with exponential backoff and jitter, as for 1001, which the relay cannot send.

## Streams and flow control

A [stream](glossary.md#stream) is one listener request. The Durable Object reads the 4-byte stream ID of each binary frame and hands the payload to the response stream. Audio bytes are never turned into Python objects.

- After `end`, buffered bytes retain the stream slot and stall watcher until they drain or the stream is cancelled. HEAD and status 204, 205, or 304 responses reject binary data.
- The app may have at most `WINDOW_BYTES` unacknowledged per stream. The relay enforces it: a frame past the [window](glossary.md#window) is dropped, the app receives `err` `window_exceeded`, and the response is aborted.
- The relay sends [`ack`](glossary.md#ack) as bytes drain to the listener: every `ACK_EVERY_BYTES`, and also whenever fewer than one [chunk](glossary.md#chunk) of window is left by its count. The object holds at most one window of undrained payload per stream.
- If a listener disconnects, the app receives a `cancel`. It stops that single stream and never touches MinusPod's processing queue.
- A watcher timer per body stream ends a stream and frees its slot with `cancel`, an aborted response, and a log error class:

  | Error class | Cause |
  |---|---|
  | `stalled` | Bytes waited and the listener [drained](glossary.md#drain) fewer than `MIN_DRAIN_BYTES` (or all that was left) in a `STALL_TIMEOUT_S` window |
  | `idle` | The app sent nothing for `STALL_TIMEOUT_S` with nothing waiting for the listener, including a bodyless response never ended |
  | `lifetime` | The stream is older than `STREAM_MAX_SECONDS`, however fast it drains |

  The timer runs in the request's context: the open response keeps the object in memory until the stream ends, and ending the stream cancels the timer. The alarm does not run it. For a body of unknown length or above 1 MiB, the Worker holds the listener's connection, and a stream that ends abnormally also closes the object's request. A listener that stops reading therefore does not keep the object in memory.
- A socket that sends a text frame over `TEXT_FRAME_BYTES`, or more than `WASTED_FRAMES_PER_HOUR` [wasted frames](glossary.md#wasted-frame) in an hour, is closed with 4003.

## Limits

Defaults are in [environment-variables.md](environment-variables.md).

- Concurrent streams per instance (`MAX_STREAMS`). A listener over it receives 429 with `Retry-After: 5`.
- Daily requests and bytes per instance, with per-instance overrides. Over a limit, a listener or a connect receives 429 `limited` with `Retry-After` set to the seconds to the next UTC midnight. A live socket closes with 4002: immediately when bytes exceed the limit (a stream can be cut), and once its last stream ends when requests exceed it.
- Registrations per network per day.
- The [kill switch](glossary.md#kill-switch): while the `KILL_SWITCH` var or the runtime flag is enabled, the Worker responds to every listener request and connect with 429 and wakes no object. It is checked before the token, so an unknown or tombstoned token receives 429 as well. A connect with missing or malformed headers is the exception when only the runtime flag is enabled: the Worker rejects it with 400 before it reads the flag. `Retry-After` is `KILL_SWITCH_RETRY_S`. Open sockets remain open, because a Worker cannot enumerate Durable Objects, and their requests are rejected at the Worker. The runtime flag is a row in `relay_settings` that the Worker reads in the same statement as the token lookup.
- Counters live in the object, reset at UTC midnight, and are saved once per finished stream. Limits are best effort ([limitations.md](limitations.md#scope)).

## Bans

A ban stops a single instance (by token hash) or a single network (by IP hash). It is written to D1 and mirrored into matching nonexpired instance rows before object notification. Network changes mirror every matching row; immediate notifications reach at most 500 objects. The object re-reads D1, closes its socket with 4002 if the instance is now limited, and keeps a ban flag of its own. If the push fails, the D1 change holds: the Worker returns 429 for a banned token from its row. The object adopts the change at its next connect or daily check. A [network ban](glossary.md#network-ban) reaches the instances whose last connect came from that network.

## Expiry

- A registration that has not connected for `IDLE_EXPIRY_DAYS` is deleted by the object's alarm.
- "Last connected" is the last moment a socket was open: a connect sets it, the socket closing sets it, and the daily alarm sets it while a socket is open. D1 retains only the last-connected day, for the admin routes.
- On expiry, the object writes the tombstone to D1 first and to its own storage last, and drops everything else. It also replaces the secret hash and clears the network hashes in D1. The token hash and tombstone remain. A tombstoned token cannot be registered again and returns 410, so nobody holding an old feed URL can claim the address.
- An address tombstoned by an operator while its socket is open closes the socket with 4004 at the next daily check.
- Usage rows older than `USAGE_RETENTION_DAYS` are deleted by the hourly trigger.
- With `TOMBSTONE_RETENTION_DAYS` set, the alarm deletes the tombstone, in D1 and in the object, that many days after expiry, and the address can be claimed again.
- The relay reports `idleExpiryDays` at `/v1/contract` and in `ready`.

## The alarm

A Durable Object has one [alarm](glossary.md#alarm) slot, shared by four jobs. It is set to the earliest due job, and only when that time changed, since each `setAlarm` writes a row.

| Job | Due | What it does |
|---|---|---|
| Flush | `FLUSH_INTERVAL_S` after the first traffic since the last flush. None with no traffic. | Adds the counters to the `usage` row of each day covered, and the error counts to `relay_counters`, in one D1 batch. A failed write retains the counters and retries after `ALARM_RETRY_S`. |
| Check | `CHECK_INTERVAL_S` after the last check | Compares the D1 row with the object and writes a missing row back. Refreshes the last-connected day while a socket is open, adopts bans and overrides, and closes the socket with 4002 or 4004 if the instance is now limited or expired. |
| Expire | `IDLE_EXPIRY_DAYS` after the last moment a socket was open | See [expiry](#expiry). A socket that is open restarts the period. |
| Purge | `TOMBSTONE_RETENTION_DAYS` after expiry, when set | Deletes the tombstone. |

Jobs run in the order flush, check, expire, purge, so an expiring instance writes its usage first. A job that throws is retried after `ALARM_RETRY_S`, and the others still run. The handler never lets an exception out because the platform retries an uncaught one only six times. A connect, a socket closing, a finished stream, and an operator's refresh all update the due times.

Estimated cost, not measured on a deployed relay: every alarm counts as a Durable Object request and wakes a hibernated object, so a registered instance costs one check per day until it expires, connected or not. A check reads two D1 rows and writes one only when the last-connected day or network changed. Each schedule change, counter save, and `setAlarm` is a row in the object's storage. The separate hourly Worker cron runs two `DELETE` statements, plus a few aggregate reads when a webhook URL is set.

## Add page

`GET /add` serves a single static HTML page that the QR code in MinusPod or Audicle opens on a phone. The QR code holds `https://relay.example.com/add#<feed address>`, and the browser does not send the fragment to the relay. Selecting a subscription button can send the feed address to the selected app or service. The page's script reads the address in the browser and checks that it is a feed on this same relay. It offers a Copy link button and a list of podcast apps. The relay reads nothing from an instance for this page, and it calls no D1 or Durable Object, so it works when D1 is down.

## Stored data

[privacy.md](privacy.md) lists what is stored and for how long, and [security.md](security.md#stores-and-which-one-wins) which store takes precedence. Each object also retains its counters, schedule, and last-connected time. D1 has five tables: `instances` (read on every listener request, with the kill switch row), `usage`, `bans`, `relay_counters`, and `relay_settings`. A listener request makes a single primary-key D1 read and no write. Each object flushes usage `FLUSH_INTERVAL_S` (3600 s by default) after the first traffic since its last flush, so the flush follows traffic and not the clock hour. Identity events write once each. The statuses a listener sees are in [protocol.md](../contract/protocol.md#listener-responses), and their causes in [troubleshooting.md](troubleshooting.md).
