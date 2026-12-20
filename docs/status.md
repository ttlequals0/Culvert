# Status

What is built, how far it has been checked, what is measured and what is still open. Server version 0.0.1, contract 0.1.0, admin contract 0.1.0.

Culvert is not deployed. Nothing here has run against Cloudflare. Every check below ran on the test suite or on a local `pywrangler dev` Worker (local workerd). Decisions and reasons are in [design.md](design.md), the order of work is in [build-plan.md](build-plan.md), and running the relay is in [operations.md](operations.md).

## Built

| Area | What exists | Where |
|---|---|---|
| Contract | Frame specification, HTTP routes, fixtures, version 0.1.0 | `contract/` |
| Worker and routing | Path and method checks, `/v1/health`, `/v1/contract`, and the D1 lookup with no Durable Object woken: 404 for no row, 410 for a tombstone, 429 for a ban, 503 when D1 fails | `backend/entry.py`, `backend/app/api/` |
| Durable Object | Hibernation WebSocket, first-wins registration, secret check, one socket per instance, replace with 4001 | `backend/app/core/relay_object.py`, `registry.py` |
| Streaming | GET and HEAD, ranges and conditional requests, multiplexing, stream cap, flow-control window with enforcement, `ack`, `cancel`, stall timeout, failure mapping with `X-Culvert` | `backend/app/core/` |
| Secret rotation | `rotate` writes D1 first and the object last, `rotate_failed` on a failure | `backend/app/core/registry.py` |
| Limits | Daily requests and bytes per instance with per-instance overrides, registration limit per network, kill switch (var and runtime flag) with its own `Retry-After`, close code 4002 | `backend/app/services/limits.py` |
| Expiry and repair | Idle expiry with a tombstone (4004), optional tombstone purge, D1 and object repair each other on connect and daily | `backend/app/core/registry.py`, `scheduler.py` |
| Usage | Hourly flush to D1 only when there was traffic, error counts by class | `backend/app/core/counters.py`, `usage.py` |
| Admin API | Limits, bans by token hash, network hash, feed address or the network an instance last connected from, instance view, health, metrics. Generated `contract/admin-openapi.json` | `backend/app/api/admin/`, `backend/app/services/admin.py` |
| Webhooks | Four events and a suppression notice, signed, capped per hour, on an hourly cron | `backend/app/services/notifications.py`, `maintenance.py` |
| Logs | Fixed five-field lines, invocation logs and traces off in config, guard tests | `backend/app/utils/log.py`, `wrangler.toml` |
| Deploy tooling | `deploy` job, version record, health check, rollback script, lock comparison, zone setup | `.github/workflows/main.yml`, `scripts/` |
| Takedown form | Public issue form that matches the ban-from-address route | `.github/ISSUE_TEMPLATE/takedown-request.yml` |

Not built:

- `scripts/load_instance.py` (C-2.1) and the load test (phase 2).
- Any MinusPod client work. It lives in the MinusPod repository.
- A daily D1 export. The design calls it optional.

## Checked on local workerd only

- A GET and HEAD, ranges, conditional requests and a 16 MiB body relayed byte for byte through a stand-in instance.
- The stream cap, window enforcement, a slow listener, stalled listeners, `cancel`, reconnect during a stream, rotation, malformed frames and a takeover.
- Keepalive: after 15 seconds idle, control-frame pings were answered in about 1 ms and neither the constructor nor `webSocketMessage` ran. An ordinary frame after the same idle time did wake the object.
- A Worker stopped mid-stream gave the client close code 1006 and no close frame.
- A Python Durable Object's `alarm` handler runs, `setAlarm` takes milliseconds since the epoch, and an alarm set seconds ahead fires on time. Idle expiry, the daily check and the usage flush ran this way with short intervals.
- A Worker can call a Durable Object by name with `stub.fetch(Request)`. `stub.fetch(url, init)` raises `TypeError` in Python.
- Limits, bans through the admin API, expiry, self-heal, the signed webhook, an unconfigured production relay and the kill switch.
- The 503 for a D1 error ran in the smoke test, with the `instances` table renamed away, and in the tests with a database fake that fails. The ban of an instance's network ran in the smoke test, which checks the 4002 close, the refused connect, the lift and the 404 for an unknown instance. The 409 for an instance with no network ran in the tests only.
- The stall watcher's timer fires while a slow listener's response is open.
- The hourly handler runs under `pywrangler dev --test-scheduled`.

## Not verified on the deployed runtime

From [design.md](design.md) section 11.

- Cost of the serve-time link rewrite on a real MinusPod instance.
- Gzipped RSS passes through without the Worker re-encoding it.
- CPU per frame for a Python Durable Object relaying 256 KiB frames on the free plan.
- Wake latency from hibernation with standard-library imports only.
- Latency the D1 lookup adds to a listener request.
- Hibernation holds across idle periods at the chosen keepalive interval.
- How long the edge keeps a silent WebSocket open, and that the app's 30 second ping keeps a hibernated object hibernated.
- In-flight streams at a redeploy: that the deployed relay ends them with no close code and that the app reconnects.
- Whether the Durable Object stays in memory for the whole of a slow listener's response, so the stall timer fires.
- Alarm retry after a failure on a deployed object.
- That invocation logs and traces are off on the deployed Worker. Only the configuration says so.
- That the deploy job's rollback works.
- Which token permissions create the custom domain that `routes` declares.
- On macOS, that the bundled Python trusts the relay's certificate.
- Pocket Casts accepts feed and audio URLs at the lengths in design section 3.2.
- No other project or trademark already uses the name Culvert.

## Measurements

Every figure below is local. None is a Worker CPU figure.

| Measurement | Value | Conditions |
|---|---|---|
| First admin request | About 1.1 s wall time, measured once | Local dev server. Cost of importing FastAPI and pydantic. |
| Later admin requests | 12 to 40 ms | Same local run |
| Smoke test duration | About 3 minutes | `scripts/smoke_worker.py`, all phases, default 16 MiB body. Machine not recorded. |
| Smoke relay rate | No figure recorded | The script prints MiB per second for the 16 MiB body on each run. It measures the local stand-in, not Cloudflare. |
| Serve-time link rewrite, 100 episodes (0.2 MB) | 0.2 ms | Synthetic feed, four keyed links per episode, small test machine. This is MinusPod's cost, not the relay's. |
| Serve-time link rewrite, 500 episodes (1.0 MB) | 0.8 ms | Same |
| Serve-time link rewrite, 2,000 episodes (3.9 MB) | 3.1 ms | Same |

Not measured: CPU per frame, wake latency, D1 lookup latency, one large episode through the deployed relay, eight parallel streams and one day of realistic use against the caps. The load test produces them.

## Provisional limit defaults

These are conservative placeholders. Design item 5b stays open until the load test sets them.

| Var | Default |
|---|---|
| `DAILY_REQUESTS` | 2000 per instance per UTC day |
| `DAILY_BYTES` | 2147483648 (2 GiB) per instance per UTC day |
| `REGISTRATIONS_PER_IP_DAY` | 5 per network per UTC day |

`GET /admin/v1/limits` reports `provisional: true`. The stream, window, chunk and timeout defaults are specified and are not provisional.

## Known gaps

- There is no live socket count. A Durable Object cannot be enumerated, and a write at every connect would spend the D1 write cap. The admin health route reports instances seen today instead.
- The kill switch does not close open sockets. Their requests are refused at the Worker, and the sockets close when the instance disconnects.
- The `KILL_SWITCH` var needs a deploy to clear. The runtime flag does not.
- A webhook event that fails delivery is not retried. The once-per-day marker is written before the send, so a receiver that was down loses that cap level's notice for the day.
- Limits are best effort. An object evicted mid-stream loses that stream's counts, and a frame in flight can pass the byte limit by one chunk. A new address is free to register, so the network hash is the backstop.
- Metrics and health counts lag by up to the flush interval and are estimates. A 404, 410 or a ban answered by the Worker is not counted.
- A ban has no reset time, yet its 429 carries the seconds to the next UTC midnight. A banned instance retries once a day.
- A D1 error answers 503 with `Retry-After: 30` and logs the exception type name. How an app or MinusPod reacts to it is untested.
- `Limits` raises on a `CHUNK_BYTES` or `ACK_EVERY_BYTES` above `WINDOW_BYTES`. That fails every request, and only the deploy health check catches it.
- `backend/app/version.py` is `0.0.1`, and the deploy health check compares with it. The release process bumps it.
- Losing the D1 `bans` table lifts every ban. Each object clears its ban flag at its next check, and the bans must be set again.
- A redeploy and an evicted object end sockets with no close frame. Apps must reconnect on an abnormal close.

## Before the first deploy

1. Create the D1 database, create the `production` environment restricted to `main` with the three deploy secrets, and set the repository variables. See [operations.md](operations.md#one-time-setup).
2. Run `scripts/zone_setup.py` with `--dry-run`, then for real, then with `--check`.
3. Confirm the deploy token can read deployments and create the custom domain.
4. Set `CULVERT_DEPLOY_ENABLED` to `true`, deploy, then set the Worker secrets.
5. Check `/v1/health`, `/v1/contract` and the admin routes on the deployed hostname.
6. Confirm in the dashboard that invocation logs and traces are off.

## Before the load test

- Write `scripts/load_instance.py`, a stand-in instance that serves fixtures and a large file through the deployed relay.
- Decide what the run may spend. A load test uses the account's daily free caps, which other Workers share. State the expected consumption before running it.
- Measure CPU per frame, wake delay after idle, D1 lookup latency, one large episode, eight streams and a slow listener.
- Pass criteria from design section 9:
  - A full episode relays without the Worker being stopped for CPU.
  - The first request after idle is fast enough that podcast apps do not time out.
  - A day of realistic use by one instance is a small share of the daily caps.
- If a criterion is not met, choose a fallback before phase 4 work builds on it.

[Back to the README](../README.md)
