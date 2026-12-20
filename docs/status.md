# Status

[< Docs index](README.md) | [Project README](../README.md)

What is built, how far it has been checked, what is measured and what is open. Server version 0.0.5, contract 0.3.0, admin contract 0.1.0.

The official relay is deployed at version 0.0.2 and has served a real feed from one MinusPod instance, fetched with gzip, brotli and no encoding. Most checks below ran on the test suite or on a local `pywrangler dev` Worker (local workerd). Not yet done on the deployed relay: the load measurements (C-2.2, C-2.3), a production smoke test, a rollback, and a podcast app subscribing and playing through the relay end to end. Task order is in [build-plan.md](build-plan.md).

## Contents

- [Built](#built)
- [Checked on local workerd only](#checked-on-local-workerd-only)
- [Not verified on the deployed runtime](#not-verified-on-the-deployed-runtime)
- [Measurements](#measurements)
- [Provisional limit defaults](#provisional-limit-defaults)
- [First deploy](#first-deploy)
- [Before the load test](#before-the-load-test)

## Built

The relay is built through the operations layer. Each item is in code and covered by tests, in `backend/`, `contract/`, `scripts/` and `.github/`:

- The contract: frame specification, HTTP routes, fixtures, version 0.3.0.
- The Worker: path and method checks, `/v1/health`, `/v1/contract`, the 308 to https in production (the zone answers 301 first while Always Use HTTPS is on), and the D1 lookup that wakes no Durable Object for a 404, 410, 429 (ban or kill switch) or 503 (D1 failure).
- The Durable Object: Hibernation WebSocket, first-wins registration, secret check, one socket per instance (4001), close 1011 when accepting fails, rotation (D1 first), idle expiry with a tombstone (4004), optional purge, and D1 and object repair on connect and daily.
- Streaming: GET and HEAD, ranges and conditional requests, multiplexing, the stream cap, window enforcement, `ack`, `cancel`, the stall, idle and lifetime ends, the text frame, wasted frame and rotation caps, and failure mapping with `X-Culvert`.
- Limits: daily requests and bytes with per-instance overrides, the registration limit, the kill switch (var and runtime flag), close code 4002.
- Operations: the usage flush, the admin API (limits, bans by token hash, network hash, feed address or an instance's network, instance view, health, metrics), four signed webhook events and a suppression notice, and fixed five-field logs with guard tests.
- Deploy tooling: the `deploy` job in the `production` environment (on a push to `main` or by hand), version record, health check, rollback script, lock comparison, zone setup, the load script and the takedown form.
- A test pins the privacy settings in `wrangler.toml`: invocation logs and traces off, no logpush and no tail consumers.

Not built:

- The load test (phase 2). Its script, `scripts/load_instance.py`, is written.
- Any MinusPod client work. It lives in the MinusPod repository, and its macOS pieces (M-7.8 to M-7.12) are written and have never been compiled or run.
- A daily D1 export, which is optional.

The MinusPod fixtures are pinned to Culvert commit `0dfef0b` and are byte-identical to `main`.

## Checked on local workerd only

- GET, HEAD, ranges, conditional requests and a 16 MiB body relayed byte for byte through a stand-in instance. The 100 MiB byte-identical relay check of C-1.4 passed locally in 6.04 s.
- The stream cap, window enforcement, slow and stalled listeners, `cancel`, reconnect during a stream, rotation, malformed frames, a takeover, limits, bans, expiry, self-heal, the signed webhook, an unconfigured production relay and the kill switch.
- Keepalive: after 15 seconds idle, control-frame pings were answered in about 1 ms and neither the constructor nor `webSocketMessage` ran, while an ordinary frame woke the object. A Worker stopped mid-stream gave the client close code 1006 and no close frame.
- Alarms: a Python Durable Object's `alarm` handler runs, `setAlarm` takes milliseconds since the epoch, and an alarm set seconds ahead fires on time. The hourly handler runs under `pywrangler dev --test-scheduled`. The stall watcher's timer fires while a slow listener's response is open.
- Runtime quirks: `stub.fetch(url, init)` raises `TypeError` in Python, so the refresh push uses `stub.fetch(Request)`, and a plain `def` route on the FastAPI ASGI adapter fails with "can't start new thread", so every admin route is `async def`.
- The 503 for a D1 error ran in the smoke test (with `instances` renamed away) and in the tests. The network ban of an instance ran in the smoke test, and its 409 in the tests only.

## Not verified on the deployed runtime

- Cost of the serve-time link rewrite on a real MinusPod instance.
- CPU per frame for a Python Durable Object relaying 256 KiB frames on the free plan.
- Wake latency from hibernation with standard-library imports only.
- Latency the D1 lookup adds to a listener request.
- Hibernation holds across idle periods at the chosen keepalive interval.
- That the text `ping` auto-response timestamp survives hibernation and an object eviction on the deployed runtime. Only local workerd has been checked.
- How long the edge keeps a silent WebSocket open, and that the app's 30 second ping keeps a hibernated object hibernated.
- In-flight streams at a redeploy: that the deployed relay ends them with no close code and that the app reconnects.
- Whether the Durable Object stays in memory for the whole of a slow listener's response, so the stall timer fires.
- Alarm retry after a failure on a deployed object.
- That invocation logs and traces are off on the deployed Worker. Only the configuration says so, and nobody has confirmed it in the dashboard.
- That the deploy job's rollback works. It has never run.
- On macOS, that the bundled Python trusts the relay's certificate.
- Pocket Casts accepts feed and audio URLs at the lengths in [how it works](how-it-works.md#remote-urls).
- No other project or trademark already uses the name Culvert.

## Measurements

Every figure is local. None is a Worker CPU figure.

| Measurement | Value | Conditions |
|---|---|---|
| Import of the admin app (FastAPI, pydantic) | About 190 to 240 ms of CPU and 366 modules under CPython 3.14, three runs. 1.1 s wall time on the local Pyodide dev server, measured once. | Now paid at deploy time in the snapshot, not by the first admin request. Not a Worker CPU figure. |
| Later admin requests | 12 to 40 ms | Same local run |
| Smoke test duration | About 3 minutes | `scripts/smoke_worker.py`, all phases, 16 MiB body. Machine not recorded. |
| Smoke relay rate | No figure recorded | The script prints MiB per second on each run. It measures the local stand-in, not Cloudflare. |
| Serve-time link rewrite, 100 episodes (0.2 MB) | 0.2 ms, against 0.5 ms of gzip already paid | Synthetic feed, four keyed links per episode, small test machine. MinusPod's cost, not the relay's. |
| Serve-time link rewrite, 500 episodes (1.0 MB) | 0.8 ms, against 1.3 ms of gzip | Same |
| Serve-time link rewrite, 2,000 episodes (3.9 MB) | 3.1 ms, against 5.1 ms of gzip | Same |

Not measured: CPU per frame, wake latency, D1 lookup latency, one large episode through the deployed relay, eight parallel streams and one day of realistic use against the caps. The load test produces them.

## Provisional limit defaults

`DAILY_REQUESTS` (2000), `DAILY_BYTES` (2 GiB) and `REGISTRATIONS_PER_IP_DAY` (5) are conservative placeholders. The open item stays open until the load test sets them (B-9.3). See [configuration.md](configuration.md#provisional-limits).

## First deploy

Checked on the deployed relay:

- The deploy token in [installation.md](installation.md#api-tokens) is enough for a first deploy: migrations, a Worker that did not exist yet, the custom domain and its DNS record, and the record step.
- `scripts/zone_setup.py` ran as documented (dry run, apply and `--check` exit 0) and created the cache ruleset with its single rule. Always Use HTTPS was already on and the script reported no change.
- With Always Use HTTPS on, a plain `http` request is answered 301 by the zone. The Worker's 308 is the backstop.
- Worker secrets set after the first deploy work. After `ADMIN_TOKEN` was set the admin health route went from 404 to 200 with the token and 401 without or with a wrong one. Setting them before a Worker exists is still untested.
- The first deploy warned of no rollback target. The second deploy (0.0.2) had one and did not need it.

Still open: confirm in the dashboard that invocation logs and traces are off, and the items under [not verified](#not-verified-on-the-deployed-runtime).

Known gaps in the built relay are in [limitations.md](limitations.md#known-gaps). The version in `backend/app/version.py` is `0.0.5`, and the deploy health check compares with it.

## Before the load test

`scripts/load_instance.py` registers stand-in instances on a relay, drives listener requests at them and reports latency (p50, p95, p99 and max for time to first byte and total time, status counts and close codes). After an idle gap it sends a wake request and reports that latency apart. Flags and defaults:

| Flag | Default | Meaning |
|---|---|---|
| `base_url` | none | Relay base URL, such as `http://127.0.0.1:8787` |
| `--instances` | 1 | Stand-ins to register |
| `--listeners` | 2 | Concurrent listeners per instance |
| `--size-mib` | 1 | Audio body size in MiB, 0 for feed polls only |
| `--duration` | 10 | Load seconds |
| `--rate` | 2.0 | Requests per second, all listeners |
| `--idle-seconds` | 20 | Idle time before the wake request, 0 to skip it |
| `--i-own-this-relay` | off | Allow a non-local relay |
| `--self-test` | off | Run against a local dev Worker |

The script refuses a host other than `127.0.0.1`, `localhost` or `::1` without `--i-own-this-relay`. A remote run is capped at 5 instances, the relay's default registrations per network per day. There is no unregister path, so test registrations stay until idle expiry or an operator ban. The smoke job runs the script's `--self-test`.

- Decide what the run may spend. A load test uses the account's daily free caps, which other Workers share. State the expected consumption before running it.
- Measure CPU per frame, wake delay after idle, D1 lookup latency, one large episode, eight streams and a slow listener.
- Pass criteria are in [design.md](design.md#decisions). If one is not met, choose a fallback before phase 4 work builds on it.
