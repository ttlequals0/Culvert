# Status

[< Docs index](README.md) | [Project README](../README.md)

What is built, how far it has been checked, what is measured and what is open. Server version 0.0.1, contract 0.1.0, admin contract 0.1.0.

Nothing is deployed. Nothing has run against Cloudflare. Every check below ran on the test suite or on a local `pywrangler dev` Worker (local workerd). The deployment waits on the maintainer's Cloudflare setup ([installation.md](installation.md)): the [D1](glossary.md#d1) database, the `production` environment and its secrets, the zone settings, the deploy switch and the Worker secrets. Task order is in [build-plan.md](build-plan.md).

## Contents

- [Built](#built)
- [Checked on local workerd only](#checked-on-local-workerd-only)
- [Not verified on the deployed runtime](#not-verified-on-the-deployed-runtime)
- [Measurements](#measurements)
- [Provisional limit defaults](#provisional-limit-defaults)
- [Before the first deploy](#before-the-first-deploy)
- [Before the load test](#before-the-load-test)

## Built

| Area | What exists | Where |
|---|---|---|
| Contract | Frame specification, HTTP routes, fixtures, version 0.1.0 | `contract/` |
| Worker and routing | Path and method checks, `/v1/health`, `/v1/contract`, the 308 to https in production, and the D1 lookup with no [Durable Object](glossary.md#durable-object) woken: 404 for no row, 410 for a [tombstone](glossary.md#tombstone), 429 for a ban or the [kill switch](glossary.md#kill-switch), 503 when D1 fails | `backend/entry.py`, `backend/app/api/` |
| Durable Object | [Hibernation](glossary.md#hibernation) WebSocket, first-wins registration, secret check, one socket per instance, replace with 4001, close 1011 when accepting fails | `backend/app/core/relay_object.py`, `registry.py` |
| Streaming | GET and HEAD, ranges and conditional requests, multiplexing, stream cap, flow-control window with enforcement, `ack`, `cancel`, stall, idle and lifetime ends, failure mapping with `X-Culvert` | `backend/app/core/` |
| Socket limits | Text frame cap, wasted-frame cap and [rotation](glossary.md#rotation) cap per socket, all closing or answering as specified | `backend/app/core/relay_object.py` |
| Secret rotation | `rotate` writes D1 first and the object last, `rotate_failed` on a failure | `backend/app/core/registry.py` |
| Limits | Daily requests and bytes per instance with overrides, registration limit per network, kill switch (var and runtime flag), [close code](glossary.md#close-codes) 4002 | `backend/app/services/limits.py` |
| Expiry and repair | Idle expiry with a tombstone (4004), optional tombstone purge, D1 and object repair each other on connect and daily | `backend/app/core/registry.py`, `scheduler.py` |
| Usage | Hourly flush to D1 only when there was traffic, error counts by class | `backend/app/core/counters.py`, `usage.py` |
| Admin API | Limits, bans by token hash, network hash, feed address or the network an instance last connected from, instance view, health, metrics | `backend/app/api/admin/`, `backend/app/services/admin.py` |
| Webhooks | Four events and a suppression notice, signed, capped per hour, on an hourly cron | `backend/app/services/notifications.py`, `maintenance.py` |
| Logs | Fixed five-field lines, invocation logs and traces off in config, guard tests | `backend/app/utils/log.py`, `wrangler.toml` |
| Deploy tooling | `deploy` job in the `production` environment, version record, health check, rollback script, lock comparison, zone setup | `.github/workflows/main.yml`, `scripts/` |
| Takedown form | Public issue form that matches the ban-from-address route | `.github/ISSUE_TEMPLATE/takedown-request.yml` |

Not on `main`:

- `scripts/load_instance.py` (C-2.1) and the load test (phase 2). <!-- depends on feat/plan-gaps -->
- A manual `workflow_dispatch` trigger for the deploy job. Today it deploys only on a push to `main` while `CULVERT_DEPLOY_ENABLED` is `true`. <!-- depends on feat/plan-gaps -->
- Any MinusPod client work. It lives in the MinusPod repository, and its macOS pieces (M-7.8 to M-7.12) are written and have never been compiled or run.
- A daily D1 export, which is optional.

The MinusPod fixtures are pinned to Culvert commit `0dfef0b` and are byte-identical to `main`.

## Checked on local workerd only

- A GET and HEAD, ranges, conditional requests and a 16 MiB body relayed byte for byte through a stand-in instance. The 100 MB check of C-1.4 has not been run.
- The stream cap, window enforcement, a slow [listener](glossary.md#listener), stalled listeners, `cancel`, reconnect during a stream, rotation, malformed frames and a takeover.
- Keepalive: after 15 seconds idle, control-frame pings were answered in about 1 ms and neither the constructor nor `webSocketMessage` ran. An ordinary frame after the same idle time did wake the object.
- A Worker stopped mid-stream gave the client close code 1006 and no close frame.
- A Python Durable Object's `alarm` handler runs, `setAlarm` takes milliseconds since the epoch, and an alarm set seconds ahead fires on time. Idle expiry, the daily check and the usage flush ran this way with short intervals.
- A Worker can call a Durable Object by name with `stub.fetch(Request)`. `stub.fetch(url, init)` raises `TypeError` in Python.
- A route or dependency declared with plain `def` on the FastAPI ASGI adapter fails with "can't start new thread", so every admin route and dependency is `async def`.
- Limits, bans through the admin API, expiry, self-heal, the signed webhook, an unconfigured production relay and the kill switch.
- The 503 for a D1 error ran in the smoke test, with the `instances` table renamed away, and in the tests with a failing database fake. The ban of an instance's network ran in the smoke test (the 4002 close, the refused connect, the lift and the 404 for an unknown instance). The 409 for an instance with no network ran in the tests only.
- The stall watcher's timer fires while a slow listener's response is open.
- The hourly handler runs under `pywrangler dev --test-scheduled`.

## Not verified on the deployed runtime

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
- Which token permissions create the custom domain that `routes` declares. The list is open and must be confirmed before the token is created. <!-- depends on feat/plan-gaps -->
- On macOS, that the bundled Python trusts the relay's certificate.
- Pocket Casts accepts feed and audio URLs at the lengths in [how it works](how-it-works.md#remote-urls).
- No other project or trademark already uses the name Culvert.

## Measurements

Every figure is local. None is a Worker CPU figure.

| Measurement | Value | Conditions |
|---|---|---|
| First admin request | About 1.1 s wall time, measured once | Local dev server. Cost of importing FastAPI and pydantic. |
| Later admin requests | 12 to 40 ms | Same local run |
| Smoke test duration | About 3 minutes | `scripts/smoke_worker.py`, all phases, 16 MiB body. Machine not recorded. |
| Smoke relay rate | No figure recorded | The script prints MiB per second on each run. It measures the local stand-in, not Cloudflare. |
| Serve-time link rewrite, 100 episodes (0.2 MB) | 0.2 ms, against 0.5 ms of gzip already paid | Synthetic feed, four keyed links per episode, small test machine. MinusPod's cost, not the relay's. |
| Serve-time link rewrite, 500 episodes (1.0 MB) | 0.8 ms, against 1.3 ms of gzip | Same |
| Serve-time link rewrite, 2,000 episodes (3.9 MB) | 3.1 ms, against 5.1 ms of gzip | Same |

Not measured: CPU per frame, wake latency, D1 lookup latency, one large episode through the deployed relay, eight parallel streams and one day of realistic use against the caps. The load test produces them.

## Provisional limit defaults

`DAILY_REQUESTS` (2000), `DAILY_BYTES` (2 GiB) and `REGISTRATIONS_PER_IP_DAY` (5) are conservative placeholders. The open item stays open until the load test sets them (B-9.3). See [configuration.md](configuration.md#provisional-limits).

## Before the first deploy

1. Create the D1 database, the `production` environment restricted to `main` with its secrets, and the repository variables ([installation.md](installation.md)).
2. Run `scripts/zone_setup.py` with `--dry-run`, then for real, then with `--check`.
3. Confirm the deploy token can read deployments and create the custom domain. <!-- depends on feat/plan-gaps -->
4. Set `CULVERT_DEPLOY_ENABLED` to `true`, deploy, then set the Worker secrets.
5. Check `/v1/health`, `/v1/contract` and the admin routes on the deployed hostname.
6. Confirm in the dashboard that invocation logs and traces are off.

Known gaps in the built relay are in [limitations.md](limitations.md#known-gaps). The version in `backend/app/version.py` is `0.0.1`, and the deploy health check compares with it.

## Before the load test

- Write `scripts/load_instance.py`, a stand-in instance that serves fixtures and a large file through the deployed relay. <!-- depends on feat/plan-gaps -->
- Decide what the run may spend. A load test uses the account's daily free caps, which other Workers share. State the expected consumption before running it.
- Measure CPU per frame, wake delay after idle, D1 lookup latency, one large episode, eight streams and a slow listener.
- Pass criteria are in [design.md](design.md#decisions). If one is not met, choose a fallback before phase 4 work builds on it.
