# Culvert build plan

[< Docs index](README.md) | [Project README](../README.md)

The order of work for both repositories: Culvert (the relay) and MinusPod (the app). The decisions are recorded in [design.md](design.md), and the current state is described in [status.md](status.md).

Task IDs: `C-` is work in the Culvert repo, `M-` is work in the MinusPod repo.

This plan records the original phases. The `deploy` job runs only on `main` when enabled; a failed or disabled deploy can leave production behind. MinusPod includes Culvert in Beta on local `main` (2.105.1). This integration review uses the 2.105.2 checkout.

## Task status

The official relay is deployed (Worker 0.0.5 in production as of 2026-12-21), and two real MinusPod instances have served feeds and audio through it. `C-` rows are checked against this repository. `M-` rows describe the MinusPod integration. Source verification does not establish deployed or device test results.

| Tasks | State |
|---|---|
| C-0.1 to C-0.4 | Done |
| C-1.1 to C-1.3, C-1.5, C-1.7 to C-1.9 | Done in code and tests. The deploy job has run on `main` for 0.0.1 to 0.0.5 plus one docs-only run, all successful. Its rollback has never run. |
| C-1.4 | Done locally: a 100 MiB file arrived byte for byte in 6.04 s. On the deployed relay, a 100 MiB body was relayed with status 200 ([status.md](status.md)); its bytes were not compared. |
| C-1.6 | Done: the zone script ran against the relay's zone, and the deploy created the custom domain. A production smoke test is open. |
| C-2.1 | Done: `scripts/load_instance.py` ([status.md](status.md#load-test)) |
| C-2.2 | Partly measured on 2026-12-21 against the deployed relay. Not measured: a slow listener. |
| C-2.3 | Partly done: the results are written in [status.md](status.md#load-test). The one-day figures against the free caps are recorded, and only Durable Object duration after the timer fix is open. |
| C-4.1 to C-4.6 | Done |
| C-6.1 to C-6.12 | Done |
| C-8.1 to C-8.4 | Written. The privacy claims are re-checked against the code before beta. |
| M-0.1, M-0.2 | MinusPod vendors contract 0.1.0 fixtures from Culvert commit `764863d243b843c3331026626284f4c55fbb29ae`. They differ from the current 0.3.0 fixtures. The client intentionally accepts newer minor versions; optional heartbeat behavior has separate tests. |
| M-7.8 to M-7.12 | Compile in MinusPod's macOS CI workflow and have been run by the maintainer. The integration is on MinusPod `main`; these checks were not rerun for this review. |
| M-5.7, M-7.13, M-7.14 | Shipped in MinusPod 2.104.31 |
| B-9.4 | Done: Culvert is included in MinusPod `main`, marked Beta. |
| B-9.1 to B-9.3, B-9.5 | Open or partial. Recorded app checks and remaining runtime checks are listed in [status.md](status.md#open-items). Default thresholds require a maintainer decision. The [source audit](audit-2026-12-21.md) is complete; runtime verification remains open. |

## Order and dependencies

```
0 Contract ──┬──> 1 Relay skeleton ──> 2 Load test ──┐
             │                                       ├──> 4 Protocol completion ──┬──> 6 Relay operations ──┐
             └──> 3 App client ─────────────────────┘                             │                          ├──> 8 Docs ──> 9 Beta
                                                                                   └──> 5 Remote address ──> 7 App UI ──┘
```

- Phases 1 and 3 can run in parallel once phase 0 is done.
- Phases 5 and 6 can run in parallel.
- Phase 2 is a measurement. It changes the plan only if it fails.

## Phase 0: contract

Both sides build against the same fixtures.

| ID | Task | Where | Done when |
|---|---|---|---|
| C-0.1 | Frame specification: types, fields, error codes, limits | `contract/protocol.md` | Every frame in the frame list has a field table and an example |
| C-0.2 | HTTP contract for `/v1/connect`, `/r/...`, `/v1/contract`, `/v1/health` | `contract/openapi.json` | Every status and `X-Culvert` header in the listener responses table is present |
| C-0.3 | Fixtures: exchanges written by hand from the frame specification for connect, one GET, HEAD, range, 304, origin 503, cancel, rotate, each failure | `contract/fixtures/` | Each fixture is a JSON transcript plus any binary frames |
| C-0.4 | Contract version `0.1.0` and its rule | `contract/README.md` | Version is stated once and tested |
| M-0.1 | Vendor `contract/fixtures` into `tests/fixtures/culvert` with the Culvert commit SHA (on main) recorded alongside it, as AdSieve's are; fake relay that replays them | `tests/fixtures/culvert`, `tests/helper_fake_culvert.py` | A test connects to the fake and completes the connect fixture; a contract change is re-vendored in step |
| M-0.2 | Pinned contract version and strict check | `src/culvert_client.py`, `src/utils/contract_version.py` | Same major and equal-or-newer minor passes; anything else pauses with a reason |

## Phase 1: relay skeleton

One episode from a test instance to a podcast app.

| ID | Task | Where | Done when |
|---|---|---|---|
| C-1.1 | Worker config: Durable Object binding and migration, D1 binding, custom domain, privacy settings copied from AdSieve | `wrangler.toml` | Invocation logs and traces are off |
| C-1.2 | Entry point and router: path shape check, token hash, hand-off | `backend/entry.py`, `backend/app/api/` | A malformed path returns 404 without waking a Durable Object |
| C-1.3 | Durable Object: accept socket with the hibernation API, first-wins registration, secret check, one socket per instance | `backend/app/core/relay_object.py` | Wrong secret returns 401; a second connect closes the first |
| C-1.4 | One GET stream: `req`, `res`, binary frames, `end`, status and header pass-through | same | A 100 MB file arrives identical, byte for byte |
| C-1.5 | `/v1/health` and `/v1/contract` | `backend/app/api/` | Both respond with the version from `version.py` |
| C-1.6 | Deploy to `culvert.minuspod.app` via the C-1.9 job; the deploy creates the custom domain from `routes` in `wrangler.toml`. A script adds the Cache Rule and enables "Always Use HTTPS" | `scripts/zone_setup.py`, `wrangler.toml` | Hostname serves `/v1/health`, and a plain `http://` request is redirected |
| C-1.7 | Smoke test against a local Worker, in CI | `scripts/smoke_worker.py` | CI runs it on every pull request |
| C-1.8 | D1 `instances` table: migration, the write at registration, and the Worker lookup of the token hash on each listener request | `migrations/`, `backend/entry.py`, `backend/app/core/relay_object.py` | An unknown token returns 404 and a tombstoned token 410, without waking a Durable Object |
| C-1.9 | `deploy` job on a push to main or a manual run on main, after the checks and the Worker smoke test: deploy, check the deployed version, roll back on failure, as in AdSieve. Cloudflare token and account ID are repository secrets. | `.github/workflows/main.yml` | A merge to main deploys; a failed version check rolls back; nothing deploys from a branch |

Audio bytes remain outside Python. The listener logic uses only the standard library; the entry module also imports the Workers runtime and admin app.

## Phase 2: load test

| ID | Task | Where | Done when |
|---|---|---|---|
| C-2.1 | Stand-in instance: a script that connects and serves a file | `scripts/load_instance.py` | Serves fixtures and a large file through the deployed relay |
| C-2.2 | Measure wake delay after idle, one large episode, eight streams, and a slow listener | deployed relay | Numbers recorded |
| C-2.3 | Write up results and one day of realistic use against the free caps | `docs/status.md` | The pass criteria in [design.md](design.md#decisions) are each marked met or not |

If a criterion is not met, stop and choose a fallback before phase 4.

## Phase 3: app client

This phase is implemented in MinusPod.

| ID | Task | Where | Done when |
|---|---|---|---|
| M-3.1 | Settings `culvert_enabled`, `culvert_server_url`; three secrets; generation | `src/config.py`, `src/database/settings.py`, `src/culvert_identity.py` | Values are 64 hex, stored encrypted, unreadable by API tokens |
| M-3.2 | Add `websockets` | `requirements.in`, `requirements.txt` | Lockfile regenerated with hashes |
| M-3.3 | Client: connect, authenticate, contract check, reconnect with backoff and jitter, keepalive | `src/culvert_client.py` | Passes the connect and reconnect fixtures |
| M-3.4 | Slug hash: HMAC with the slug key, 16 hex, and the lookup from hash back to slug | `src/culvert_slug.py` | Round trip is stable across restarts |
| M-3.5 | In-process dispatch: translate the remote path to the local path, call the Flask app flagged as a feed-listener request, set the listener IP and user agent. Fixed paths, such as the Recents feed, pass through unhashed. | `src/culvert_dispatch.py` | A non-allowlisted path receives the same empty 404 as the feed-only port; the Recents feed and its episodes load |
| M-3.6 | Stream the response back as frames | same | GET fixture passes, identical byte for byte |
| M-3.7 | Run only in the background leader; start and stop on a settings change | `src/main_app/__init__.py` | Two Gunicorn workers produce one socket |
| M-3.8 | Access log line through `redact_feed_credentials` | `src/culvert_dispatch.py` | Keys never appear in the line |
| M-3.9 | TLS context built from `certifi` | `src/culvert_client.py` | Connects from the bundled macOS Python and from the Docker image |
| M-3.10 | Close the socket as soon as shutdown starts | `src/culvert_client.py` | The relay reports the instance offline well within the Mac launcher's 15-second quit watchdog |
| M-3.11 | A request through Culvert without a valid feed key is refused before processing, whatever the public processing setting | `src/main_app/feed_auth.py` | Tested with public processing on and off |

## Phase 4: protocol completion

| ID | Task | Where | Done when |
|---|---|---|---|
| C-4.1 | Multiplex by request ID; cap concurrent streams | relay object | Eight streams run; a ninth stream receives 429 |
| C-4.2 | Flow control: `ack` as bytes drain | relay object | Memory remains flat with a slow listener |
| C-4.3 | `cancel` when a listener disconnects | relay object | The instance stops sending within one window |
| C-4.4 | Failure mapping: 404, 410, 429, 503, 504 with `X-Culvert` | router and relay object | Each failure fixture passes |
| C-4.5 | HEAD, range, and conditional headers pass through | relay object | 206 and 304 fixtures pass |
| C-4.6 | Secret rotation over an authenticated socket | relay object | Old secret is rejected after rotation |
| M-4.1 | Worker pool of 8; credit window; `cancel` stops only one stream | `src/culvert_client.py` | A cancel never touches the processing queue |
| M-4.2 | Rotate secret | `src/culvert_identity.py` | Remote URLs are unchanged after rotation |
| M-4.3 | Connection states: connected, reconnecting, offline, limited, address lost, secret rejected, in use elsewhere, version not supported | `src/culvert_status.py` | Each state is reachable in a test; values are never regenerated silently |
| M-4.4 | Changing the relay server resets the address: new values, after a warning | `src/culvert_identity.py`, settings route | Values registered with one relay are never sent to another |

## Phase 5: remote address in the app

| ID | Task | Where | Done when |
|---|---|---|---|
| M-5.1 | Serve-time rewrite of feed links for requests that arrive through Culvert | `src/main_app/routes.py`, extending `_on_served_address` and alongside `_personalize_rss_for_subscriber` | Local responses match today's byte for byte; the cache is never rewritten |
| M-5.2 | Remote links in other documents; downloaded OPML can contain remote feed URLs but is not served through Culvert | chapters, OPML export | Verified per route |
| M-5.3 | Authenticated feeds: turned on at enable, cannot be turned off while Culvert is on, default on for new installs, unchanged on upgrade | `src/api/settings/core.py`, `src/database/settings.py` | Each of the four rules has a test |
| M-5.4 | API: both addresses on feed objects; Culvert settings, status, reset | `src/api/`, `openapi.yaml` | OpenAPI check passes |
| M-5.5 | OPML export: an option to write Culvert addresses or local addresses | the OPML export behind the UI | The option exists only when Culvert is on |
| M-5.6 | gPodder sync and Audiobookshelf sync: a setting on each for which address to push, default local | `src/gpodder_sync.py`, `src/audiobookshelf_sync.py`, their settings routes | Changing it re-pushes on the next run; turning Culvert off leaves a remote target's addresses in place |

## Phase 6: relay operations

| ID | Task | Where | Done when |
|---|---|---|---|
| C-6.1 | D1 schema: `usage` and `bans` tables, and the remaining `instances` columns (C-1.8 created the table) | `migrations/` | Migration applies cleanly |
| C-6.2 | Hourly usage flush, only when there was traffic | relay object alarm | No write per request |
| C-6.3 | Mirror secret hash and tombstone to D1; check D1 on empty storage; check the D1 row and rewrite it if missing on every connect and on a daily alarm | relay object | Losing either store does not open a takeover; a deleted row is back within a day |
| C-6.4 | Idle expiry and tombstone; three retention vars | relay object alarm | Expired token returns 410 and cannot be registered |
| C-6.5 | Per-instance daily limits, registration rate limit, kill switch | `backend/app/services/limits.py` | Thresholds come from Worker vars |
| C-6.6 | Admin API on FastAPI, imported by the entry module so the snapshot includes it | `backend/app/api/admin/` | A test proves the listener modules never import FastAPI |
| C-6.7 | Log schema | `backend/app/utils/` | A test fails if a forbidden field is logged |
| C-6.8 | Guard against the Cache API | tests | A test fails if it is called |
| C-6.9 | Operator webhooks: 80 percent of a daily cap, cap reached, registration spike, instance over its limit | `backend/app/services/notifications.py`, hourly trigger | Signed like MinusPod's and AdSieve's; silent when no URL is set; never delays a relayed request |
| C-6.10 | Ban from a reported feed URL | `backend/app/api/admin/` | Only the token hash is stored |
| C-6.11 | IP hash: salted, IPv6 cut to /48 | `backend/app/utils/` | Same rule as AdSieve |
| C-6.12 | Takedown request form | `.github/ISSUE_TEMPLATE/takedown-request.yml` | Tells the reporter to remove the key before pasting a URL, and matches the admin route from C-6.10 |

## Phase 7: app UI

| ID | Task | Where | Done when |
|---|---|---|---|
| M-7.1 | Settings section "Culvert (feed relay)", marked Beta: toggle, enable prompt, state, server URL, reset behind a warning, expiry countdown while disabled | `frontend/src/pages/settings/` | Each state from M-4.3 has a visible message |
| M-7.2 | Copy dropdown: local feed, remote feed | `frontend/src/components/FeedAddress.tsx` | Remote appears only when Culvert is on |
| M-7.3 | First-run "Feed access" step with three options and help links | `frontend/src/pages/FirstRunSetup.tsx`, `SetupSteps.tsx` | Each option can be changed later in Settings |
| M-7.4 | OPML export option for Culvert or local addresses | Settings, Data management | Shown only when Culvert is on |
| M-7.5 | Culvert unavailable in demo mode | `frontend/src/demo/` | Demo shows it disabled |
| M-7.6 | Address toggle in the gPodder and Audiobookshelf settings, with a warning when the target pushes remote addresses and Culvert is off | their settings sections | Remote choice appears only when Culvert is on |

macOS app, in `packaging/macos/launcher/` unless noted:

| ID | Task | Where | Done when |
|---|---|---|---|
| M-7.7 | "Feed access" step in the Mac setup, with Culvert relay and Local network only | `frontend/src/components/SetupAccess.tsx`, `FirstRunSetup.tsx` | The app-supplied address remains the local address |
| M-7.8 | Keep the Mac from idle-sleeping while Culvert is on; menu item to turn it off, on by default | `AppDelegate.swift` | The assertion is released when Culvert is off or the item is unchecked |
| M-7.9 | Tell the server to reconnect on wake and on a network change | `AppDelegate.swift`, `ServerController.swift` | Remote feeds respond within seconds of wake |
| M-7.10 | Culvert state on the menu bar status line | `AppDelegate.swift`, the health endpoint | Shows connected, reconnecting, or offline |
| M-7.11 | Smoke test: import `websockets` and open a TLS connection from the bundle | `packaging/macos/smoke_test.sh` | Fails if the certificate is not trusted |
| M-7.12 | Test with "Allow Other Devices on My Network" off | manual, then documented | A remote feed plays with the server bound to `127.0.0.1` |
| M-7.15 | Culvert shown as the suggested choice in the Mac "Feed access" step | `frontend/src/components/SetupAccess.tsx` | Local network only remains one click away |

## Phase 8: docs

| ID | Task | Where |
|---|---|---|
| C-8.1 | Privacy statement with the four points, every claim checked against the code before beta | [`docs/privacy.md`](privacy.md) |
| C-8.2 | Installation and deployment: the deploy job, `scripts/zone_setup.py` (Cache Rule, "Always Use HTTPS"; the custom domain comes from `routes` in `wrangler.toml`), vars, secrets, admin token | [`docs/installation.md`](installation.md), [`docs/DEPLOYMENT.md`](DEPLOYMENT.md), [`docs/environment-variables.md`](environment-variables.md) |
| C-8.3 | Development, admin API, operations, status | [`docs/CONTRIBUTING.md`](CONTRIBUTING.md), [`docs/api.md`](api.md), [`docs/operations.md`](operations.md), [`docs/status.md`](status.md) |
| C-8.4 | Acceptable-use statement and how a complaint is handled | [`docs/acceptable-use.md`](acceptable-use.md) |
| M-8.1 | New page | `docs/culvert.md` |
| M-8.2 | Updates | `security-and-storage.md`, `feeds-and-usage.md`, `environment-variables.md`, `installation.md`, `feature-index.md`, `limitations.md` |
| M-8.3 | Release notes: default-on feed keys as its own line | `CHANGELOG.md` |

## Phase 9: beta

| ID | Task | Done when |
|---|---|---|
| B-9.1 | End to end on a real instance through the deployed relay | Feed, audio, artwork, transcript, chapters all work remotely |
| B-9.2 | App matrix, Pocket Casts first, then Overcast, Castro, Apple Podcasts, AntennaPod | Each subscribes, refreshes, and plays |
| B-9.3 | Set default thresholds from the load test | The provisional thresholds in design.md are settled |
| B-9.4 | Merge the MinusPod feature branch | Released, marked Beta |
| B-9.5 | Full security audit of both repositories, Culvert and MinusPod, with Cloudflare's `security-audit` skill | Every finding is fixed, or accepted with a reason |

## Already shipped

| ID | Task | Shipped in MinusPod 2.104.31 |
|---|---|---|
| M-5.7 | Mac local address: a served feed uses the address the request came in on, limited to the Mac's own name, IP addresses, and localhost | `served_base_url()` in `src/base_url.py`, `_on_served_address()` in `src/main_app/routes.py` |
| M-7.13 | "Add to My Phone": a menu item with a QR code, the `/pair/<token>` page that tests whether the Mac's name resolves and lists the feeds, and the pairing API routes | menu item, `/pair/<token>`, pairing routes |
| M-7.14 | Notice when the Mac's IP address changes and a phone was added by IP | launcher notification |

## Open

- A typed code for "Add to My Phone" (not built). The window would show a short address, `http://<ip>:<port>/pair`, and a 6-digit code under the QR code, for a phone that cannot scan. The page prompts for the code and then opens the same feed list. A code lasts 10 minutes and works once, and five incorrect attempts cancel it. The phone still has to type the Mac's address, because nothing discovers it.
- Default values for the daily thresholds and the registration rate limit (B-9.3). The load runs show headroom but do not set them, and a decision by the maintainer is needed.
- The deploy rollback, a slow listener, and Durable Object duration for one day after the timer fix ([status.md](status.md#open-items)).
- The remaining podcast apps (B-9.2), the security audit of both repositories (B-9.5).
