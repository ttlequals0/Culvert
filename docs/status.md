# Status

[< Docs index](README.md) | [Project README](../README.md)

What is built, how far it has been checked, what is measured, and what is open. Server version 0.0.7 in this repository, contract 0.4.0, admin contract 0.1.0. The checks on the deployed relay below ran against 0.0.5. Facts below are as of 2026-12-21 (UTC).

Two real MinusPod instances have connected and served feeds and audio through it, and Apple Podcasts and a Pocket Casts feed server have fetched through it. Load measurements ran against it on 2026-12-21. Many checks below ran on the test suite or on a local `pywrangler dev` Worker (local workerd). What is still open is listed under [open items](#open-items). Task order is listed in [build-plan.md](build-plan.md).

## Contents

- [Built](#built)
- [Checked on local workerd only](#checked-on-local-workerd-only)
- [Not verified on the deployed runtime](#not-verified-on-the-deployed-runtime)
- [Measurements](#measurements)
- [Provisional limit defaults](#provisional-limit-defaults)
- [Checked on the deployed relay](#checked-on-the-deployed-relay)
- [First deploy](#first-deploy)
- [Load test](#load-test)
- [Open items](#open-items)

## Built

The relay is built through the operations layer. Each item is in code and covered by tests, in `backend/`, `contract/`, `scripts/`, and `.github/`:

- The contract: frame specification, HTTP routes, fixtures, version 0.4.0.
- The Worker: path and method checks, `/v1/health`, `/v1/contract`, the 308 to https in production (the zone responds with 301 first while Always Use HTTPS is on), and the D1 lookup that wakes no Durable Object for a 404, 410, 429 (ban or kill switch), or 503 (D1 failure).
- The Durable Object: Hibernation WebSocket, first-wins registration, secret check, one socket per instance (4001), close 1011 when accepting fails, rotation (D1 first), idle expiry with a tombstone (4004), optional purge, and D1 and object repair on connect and daily.
- Streaming: GET and HEAD, ranges and conditional requests, multiplexing, the stream cap, window enforcement, `ack`, `cancel`, the stall, idle, and lifetime ends, the text frame, wasted frame, and rotation caps, and failure mapping with `X-Culvert`.
- Limits: daily requests and bytes with per-instance overrides, the registration limit, the kill switch (var and runtime flag), close code 4002.
- Operations: the usage flush, the admin API (limits, bans by token hash, network hash, feed address, or an instance's network, instance view, health, metrics), four signed webhook events and a suppression notice, and fixed five-field logs with guard tests.
- Deploy tooling: the `deploy` job in the `production` environment (on a push to `main` or by hand), version record, health check, rollback script, lock comparison, zone setup, the load script, and the takedown form.
- A test pins the privacy settings in `wrangler.toml`: invocation logs and traces off, no logpush, and no tail consumers.

MinusPod includes Culvert in Beta on local `main` (2.105.1); this integration review uses the 2.105.2 checkout. The existing build-plan record reports macOS compilation and maintainer runs; this review adds no device verification.

Not built: a daily D1 export, which is optional.

MinusPod vendors contract 0.1.0 fixtures from Culvert commit `764863d243b843c3331026626284f4c55fbb29ae`. They differ from the current 0.4.0 fixtures. The client intentionally accepts newer minor versions; optional heartbeat behavior has separate tests.

## Checked on local workerd only

- GET, HEAD, ranges, conditional requests, and a 16 MiB body relayed byte for byte through a stand-in instance. The 100 MiB byte-identical relay check of C-1.4 passed locally in 6.04 s.
- The stream cap, window enforcement, slow and stalled listeners, `cancel`, reconnect during a stream, rotation, malformed frames, a takeover, limits, bans, expiry, self-heal, the signed webhook, an unconfigured production relay, and the kill switch.
- Keepalive: after 15 seconds idle, control-frame pings were answered in about 1 ms, and neither the constructor nor `webSocketMessage` ran, while an ordinary frame woke the object. A Worker stopped mid-stream gave the client close code 1006 and no close frame.
- Alarms: a Python Durable Object's `alarm` handler runs, `setAlarm` uses milliseconds since the epoch, and an alarm set seconds ahead fires on time. The hourly handler runs under `pywrangler dev --test-scheduled`. The stall watcher's timer fires while a slow listener's response is open.
- A listener that stops reading a large body no longer keeps the object in memory after the stall timer fires. This was checked locally under `pywrangler dev`: with the client holding its socket open, the object's constructor ran again on a request made 12 seconds after the stall. Before the change, it did not run until the client closed. This has not been measured on a deployed relay.
- Runtime quirks: `stub.fetch(url, init)` raises `TypeError` in Python, so the refresh push uses `stub.fetch(Request)`, and a plain `def` route on the FastAPI ASGI adapter fails with "can't start new thread", so every admin route is `async def`.
- The 503 for a D1 error ran in the smoke test (with `instances` renamed away) and in the tests. The network ban of an instance ran in the smoke test, and its 409 only in the tests.

## Not verified on the deployed runtime

- Cost of the serve-time link rewrite on a real MinusPod instance.
- Wake latency from hibernation with standard-library imports only.
- Latency that the D1 lookup adds to a listener request, as the Worker sees it. The database's own query time is listed under [checked on the deployed relay](#checked-on-the-deployed-relay).
- Hibernation holds across idle periods at the chosen keepalive interval.
- A slow listener.
- The remaining podcast apps (Overcast, Castro, AntennaPod) and Android links on a device.
- That the text `ping` auto-response timestamp survives an object eviction. Hibernation is covered under [checked on the deployed relay](#checked-on-the-deployed-relay); eviction has not been checked.
- How long the edge keeps a silent WebSocket open, and that the app's control-frame ping keeps a hibernated object hibernated.
- In-flight streams at a redeploy: that the deployed relay ends them without a close code and that the app reconnects.
- Whether the object leaves memory on the deployed relay when a stalled listener keeps its connection open, and what Cloudflare bills for the connection that the Worker holds.
- Alarm retry after a failure on a deployed object.
- That the deploy job's rollback works. It has never run.
- On macOS, that the bundled Python trusts the relay's certificate.
- Pocket Casts accepts feed and audio URLs at the lengths in [how it works](how-it-works.md#remote-urls).
- No other project or trademark already uses the name Culvert.

## Measurements

The first group of rows is local. The deploy and load rows ran against the deployed relay. None is a Worker CPU figure.

| Measurement | Value | Conditions |
|---|---|---|
| Import of the admin app (FastAPI, pydantic) | About 190 to 240 ms of CPU and 366 modules under CPython 3.14, three runs. 1.1 s wall time on the local Pyodide dev server, measured once. | Now paid at deploy time in the snapshot, not by the first admin request. Not a Worker CPU figure. |
| Later admin requests | 12 to 40 ms | Same local run |
| Smoke test duration | About 3 minutes | `scripts/smoke_worker.py`, all phases, 16 MiB body. Machine not recorded. |
| Smoke relay rate | No figure recorded | The script prints MiB per second on each run. It measures the local stand-in, not Cloudflare. |
| Serve-time link rewrite, 100 episodes (0.2 MB) | 0.2 ms, against 0.5 ms of gzip already paid | Synthetic feed, four keyed links per episode, small test machine. MinusPod's cost, not the relay's. |
| Serve-time link rewrite, 500 episodes (1.0 MB) | 0.8 ms, against 1.3 ms of gzip | Same |
| Serve-time link rewrite, 2,000 episodes (3.9 MB) | 3.1 ms, against 5.1 ms of gzip | Same |
| Worker Startup Time | 3,628 ms | Deploy 0.0.5, as reported by the deploy. No earlier baseline was recorded. |
| Upload size | 9,716.59 KiB, 2,430.81 KiB gzip | Deploy 0.0.5 |
| Feed polls through the relay | 121 requests, all 200. Time to first byte p50 120 ms, p95 446 ms, p99 785 ms, max 814 ms | Deployed relay 0.0.5, `scripts/load_instance.py`, one stand-in instance, 60 s at 2 requests/s, 2 listeners |
| Wake request after 60 s idle | 1 request, 200, 106 ms | Same, one request |
| Large body | 2 requests in 20 s, all 200, including one 100 MiB audio body (104,857,611 bytes total). Time to first byte p50 116 ms, max 122 ms. Total latency p50 2,978 ms, max 5,834 ms. 5.0 MiB/s averaged over the run. | Same. The Worker was not stopped for CPU. |
| Eight listeners, 10 MiB bodies | 40 requests (209,715,420 bytes), all 200. Time to first byte p50 158 ms, p95 322 ms, p99 759 ms, max 871 ms. Total latency p50 636 ms, p95 866 ms, max 1,829 ms. 8.7 MiB/s. | Same, 2 requests/s for 20 s |

The load runs were from one client machine on 2026-12-21. No run showed an `X-Culvert` error marker or a WebSocket close code. Not measured: a slow listener (the script has no option for it).

## Provisional limit defaults

`DAILY_REQUESTS` (10000), `DAILY_BYTES` (5 GiB), and `REGISTRATIONS_PER_IP_DAY` (5) are provisional. The daily limits were raised from 2000 requests and 2 GiB after the first days of real use. The open item remains open (B-9.3): the load runs show headroom but do not set thresholds, and a decision by the maintainer is still needed. See [configuration.md](configuration.md#provisional-limits).

For scale, one production day (2026-12-20, two instances, mostly testing) used 71 listener requests, 246,840,254 bytes, 505 active seconds, Durable Object requests of 116 of 100,000, and 4 D1 writes. From those active seconds, the relay estimated Durable Object duration at 63.1 GB-s of 13,000 (0.5%). Cloudflare's own duration figure for that day was 315.8 GB-s because at that time the object remained in memory after each request. That day also had 12 timeouts and 2 offline responses, mostly from testing against a sleeping instance before the heartbeat existed.

On 2026-12-27, Cloudflare counted 3,349 Worker requests (3.3% of 100,000), 14,517 Durable Object requests (14.5% of 100,000), 168 D1 rows written (0.2% of 100,000), and Durable Object duration of 9,860 GB-s (76% of 13,000). The duration figure is from before the timer fix, when the object remained in memory after each request. On 2026-12-29, the first full day after the fix, Cloudflare's analytics counted 3,735 Worker requests and 47,700 s of active Durable Object time, which is 5,963 GB-s at 128 MB (46% of 13,000). The same analytics counted 77,030 s (9,629 GB-s) on 2026-12-27. Duration on 2026-12-29 did not follow request volume. Thirteen hours each had 2,500 s or more of active time and together account for 44,677 s. Nine other hours, with 8,679 Durable Object requests, account for 536 s. The long hours stopped after the 0.0.9 deployment. On 2026-12-31, the first full day after that deployment, the analytics counted 4,446 Worker requests, 21,610 Durable Object requests, and 1,743 s of active time, which is 218 GB-s (1.7% of 13,000). No hour had more than 344 s of active time.

## Checked on the deployed relay

- Two real MinusPod instances connected and served feeds and audio through the relay.
- Apple Podcasts followed a feed, refreshed it, and downloaded a full episode (34,823,700 bytes) through the relay. A Pocket Casts feed server fetched a feed through it. Range requests (206) and HEAD work.
- `GET /add` is live. It was exercised in a browser with a real feed address: the rows are right for each platform, Copy link works, the fragment is removed, and the page makes no outside requests.
- Heartbeat: with a pinging instance frozen (process stopped, socket left open), a listener request 15 s in still waited 30.4 s for a 504. At 80 s, the relay responded with 503 offline in 0.46 s and 0.10 s. On resume, the instance logged close code 4005 and reconnected within 1 s. The auto-response timestamp works on the deployed runtime.
- Older apps that never ping kept working across the 0.0.4 and 0.0.5 deploys: two instances reconnected and served.
- Admin cold start: after the 0.0.5 deploy, the first five admin calls succeeded, in 0.10 to 0.75 s. Before 0.0.5 the first admin call on a cold isolate often failed with error 1101. It has not been rechecked after a long idle period.
- A webhook receiver is configured on the official relay (`WEBHOOK_URL` set, no `WEBHOOK_SECRET`). No notice has fired from the relay itself.
- Cloudflare's settings for the deployed Worker, read through the API on 2026-12-28, show `invocation_logs` false, traces disabled, no Logpush, and no tail consumers.
- D1 query time on the deployed database was 0.22 ms at the median and 0.35 ms at the 90th percentile, steady from 2026-12-22 to 2026-12-27, from Cloudflare's D1 analytics. This is the database's query time and does not include the round trip from the Worker.
- The deploy job has run on `main` for 0.0.1, 0.0.2, 0.0.3, 0.0.4, and 0.0.5, plus one docs-only run, all successful. Its rollback has never run.

## First deploy

Checked on the deployed relay:

- The deploy token in [installation.md](installation.md#api-tokens) is enough for a first deploy: migrations, a Worker that did not exist yet, the custom domain and its DNS record, and the record step.
- `scripts/zone_setup.py` ran as documented (dry run, apply, and `--check` exit 0) and created the cache ruleset with its single rule. Always Use HTTPS was already on and the script reported no change.
- With Always Use HTTPS on, a plain `http` request receives 301 from the zone. The Worker's 308 is the backstop.
- Worker secrets set after the first deploy work. After `ADMIN_TOKEN` was set, the admin health route went from 404 to 200 with the token and 401 without or with an incorrect one. Setting them before a Worker exists is still untested.
- The first deploy warned of no rollback target. The second deploy (0.0.2) had one and did not need it. No deploy since has needed it.

Still open: the items under [not verified](#not-verified-on-the-deployed-runtime).

Known gaps in the built relay are in [limitations.md](limitations.md#known-gaps). The version in `backend/app/version.py` is `0.0.6`, and the deploy health check compares with it.

## Load test

`scripts/load_instance.py` registers stand-in instances on a relay, drives listener requests at them, and reports latency (p50, p95, p99, and max for time to first byte and total time, status counts and close codes). After an idle gap it sends a wake request and reports that latency apart. Flags and defaults:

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

The script rejects a host other than `127.0.0.1`, `localhost`, or `::1` without `--i-own-this-relay`. A remote run is capped at 5 instances, the relay's default registrations per network per day. There is no unregister path, so test registrations remain until idle expiry or an operator ban. The smoke job runs the script's `--self-test`.

- A run against the deployed relay uses the account's daily free caps, which other Workers share. State the expected consumption before running it.
- Three test registrations were created by the 2026-12-21 runs and remain until idle expiry.
- Pass criteria are listed in [design.md](design.md#decisions). Against them, the data so far is: a 100 MiB body relayed without the Worker being stopped for CPU, and one wake request after 60 s idle took 106 ms. Durable Object duration on 2026-12-31, the first full day after the 0.0.9 deployment, was 218 GB-s, with no hour above 344 s of active time. The other counts for 2026-12-27 are under [provisional limit defaults](#provisional-limit-defaults).

## Open items

- The deploy rollback has never run.
- The 13 hours with 2,500 s or more of active time on 2026-12-29 match a listener that stopped reading a large body and kept its connection open. Those hours stopped after the 0.0.9 deployment, but the cause was not confirmed on the deployed relay.
- The listener route returned HTTP 500 with 0 bytes and no error class 68 times on 2026-12-29, 11 times on 2026-12-30, and 3 times on 2026-12-31. None has occurred since 05:53 UTC on 2026-12-31. The cause has not been identified.
- The remaining podcast apps (B-9.2): Overcast, Castro, and AntennaPod have not been tried, and Android links have not been tried on a device.
- Default thresholds (B-9.3), which require a decision by the maintainer.
- Runtime verification for the cross-repository audit (B-9.5). The [source review](audit-2026-12-21.md) is complete; its validation limits and remaining checks are recorded separately from deployed observations above.
- The deployed Worker reports 1 to 7 `exceededResources` outcomes and 0 to 2 uncaught exceptions per day in Cloudflare's analytics, and the cause is not known because the stored logs have not been read.
- How long the edge keeps a silent WebSocket open.
