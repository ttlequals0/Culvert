# Operations

How to deploy the relay, run it and handle what goes wrong, for the official relay at `culvert.minuspod.app` and for any other relay. The reasons behind the behavior are in [design.md](design.md). The state of testing is in [status.md](status.md).

Culvert is not deployed yet. Nothing here has run against Cloudflare.

## Contents

- [Prerequisites](#prerequisites)
- [One-time setup](#one-time-setup)
- [Deploy](#deploy)
- [Worker vars](#worker-vars)
- [Limits and the kill switch](#limits-and-the-kill-switch)
- [Bans and takedowns](#bans-and-takedowns)
- [Health and metrics](#health-and-metrics)
- [Webhooks](#webhooks)
- [The alarm](#the-alarm)
- [Data stores and what losing each does](#data-stores-and-what-losing-each-does)
- [Retention](#retention)
- [Rotating secrets](#rotating-secrets)
- [Logs](#logs)
- [Local development](#local-development)
- [Self-hosting a relay for MinusPod](#self-hosting-a-relay-for-minuspod)
- [Troubleshooting](#troubleshooting)

## Prerequisites

| Need | Detail |
|---|---|
| Cloudflare account | Workers, Durable Objects with SQLite storage, D1 and cron triggers. The free plan is enough to start. |
| A zone | The hostname in `wrangler.toml` must be in a zone on the account. The official relay uses `culvert.minuspod.app`. `scripts/zone_setup.py` and the deploy job are written for a custom domain. They do not cover `workers.dev`. |
| API token | One token for the deploy job (Workers Scripts edit and D1 edit). One for `scripts/zone_setup.py` (Zone Read, Cache Rules Edit, Zone Settings Edit). They can be the same token. |
| GitHub repository | The deploy job runs from a clone on GitHub, on a push to `main`. |
| Local tools | [uv](https://docs.astral.sh/uv/) and Python 3.14. Wrangler comes from `uv run pywrangler`. Do not run `npm install`. |

Free-plan caps, as stated in [design.md](design.md) section 5.6. Check them against Cloudflare's current limits before relying on them.

| Cap | Free plan, per day, whole account |
|---|---|
| Durable Object requests | 100,000. Incoming WebSocket frames bill 20 to 1. |
| Durable Object duration | 13,000 GB-s, billed at a flat 128 MB. That is about 28 hours of active relaying. |
| Durable Object storage rows written | 100,000. Each `put`, delete and `setAlarm` is one row. |
| D1 rows written | 100,000 |
| D1 rows read | 5 million. Each listener request reads two: the instance row and the kill switch row. |
| Worker requests | 100,000. Listener requests, connects and admin calls all count. |
| Cron triggers | 5 per account. Culvert uses one. |

- The caps are shared with every other Worker on the account, such as AdSieve.
- Past a cap, operations fail until the daily reset. There is no bill.
- Moving to the paid plan needs no code or URL change. Raise the `CAP_*` vars to match, because they only drive the webhook notices.
- Worker response bodies have no size limit, so an episode of any size streams through.

## One-time setup

Do these in order. Nothing here is automatic.

1. Create the D1 database. Run every `pywrangler` command in this page with `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` set in the environment, loaded from a file outside the repository. Copy the ID the command prints.

   ```bash
   uv run pywrangler d1 create culvert
   ```

   Keep the ID out of git. `wrangler.toml` keeps the placeholder `00000000-0000-0000-0000-000000000000`, and the deploy job writes the real ID into its own checkout.

2. Create a GitHub environment named `production` under Settings > Environments, and restrict its deployment branches to `main`. Add the three secrets below to that environment, not to the repository, so a workflow run from another branch cannot read them. Add the variables under Settings > Secrets and variables > Actions. The `deploy` job runs in the `production` environment and reads these:

   | Name | Kind | Value |
   |---|---|---|
   | `CLOUDFLARE_API_TOKEN` | Secret | Token with Workers Scripts edit and D1 edit |
   | `CLOUDFLARE_ACCOUNT_ID` | Secret | `<account-id>` |
   | `D1_DATABASE_ID` | Secret | `<database-id>` from step 1 |
   | `CULVERT_URL` | Variable, optional | The relay's `https://` address with no path. Defaults to `https://culvert.minuspod.app`. |
   | `CULVERT_DEPLOY_ENABLED` | Variable | `true` turns the deploy job on. Leave it unset until step 4 is done. |

   - Set `CULVERT_URL` for any relay that is not the official one. The version check and the rollback poll that address.
   - The record step reads the live deployment with the deploy token, so the token must be able to read deployments.
   - Untested: whether the same token can create the custom domain that `routes` declares.

3. Set up the zone. Do this before the first deploy. Run a dry run first, then apply, then verify:

   ```bash
   uv run python scripts/zone_setup.py <zone> culvert.example.com --dry-run
   uv run python scripts/zone_setup.py <zone> culvert.example.com
   uv run python scripts/zone_setup.py <zone> culvert.example.com --check
   ```

   `<zone>` is the zone name or its 32-character ID. The token is read from `CLOUDFLARE_API_TOKEN` and the script never prints it.

   | Setting | What the script writes | Why |
   |---|---|---|
   | Cache Rule `Culvert: bypass cache` | Expression `(http.host eq "<hostname>")`, action `set_cache_settings`, `cache` false, enabled | The relay keeps no copy and never calls the Workers Cache API. The rule stops the zone from adding one. The origin's `Cache-Control` still passes through to the podcast app. |
   | Always Use HTTPS | Zone setting `always_use_https` set to `on` | Every remote URL is HTTPS. The redirect is a backstop for an address typed by hand with `http://`. The Worker also answers a plain `http` request with 308 to the `https` address when `ENVIRONMENT` is `production`. |

   - The script creates the cache ruleset if the zone has none. Otherwise it adds the rule, or patches the rule that has the same expression or the same description.
   - It never removes or reorders other rules.
   - It reads the zone again after writing and fails if the zone still differs.
   - `--dry-run` prints the changes and makes none. `--check` changes nothing and exits 1 when the zone differs. The two flags cannot be combined.
   - Exit codes: 0 when compliant or after a successful change. 1 on an API failure or a `--check` difference. 2 when the token is unset or the hostname is not a valid DNS name.
   - The script does not create the custom domain. The deploy does, through `routes` in `wrangler.toml`.

4. Turn the deploy on. Set `CULVERT_DEPLOY_ENABLED` to `true`, then merge to `main`. The first deploy has no earlier Worker, so the record step prints a warning and the job cannot roll back that deploy.

5. After the first deploy, set the Worker secrets. Setting them before a Worker exists is untested. Generate long values with a tool that does not echo them. Never put a secret in `wrangler.toml` or in a shell argument.

   ```bash
   uv run pywrangler secret put ADMIN_TOKEN
   uv run pywrangler secret put IP_HASH_SECRET
   uv run pywrangler secret put WEBHOOK_URL
   uv run pywrangler secret put WEBHOOK_SECRET
   ```

   Each command prompts for the value.

   | Secret | Rule | If it is missing or too short |
   |---|---|---|
   | `ADMIN_TOKEN` | At least 32 characters | The `/admin/v1/*` routes answer 404 as if they did not exist. Nothing else changes. |
   | `IP_HASH_SECRET` | At least 32 characters | Outside development, a first registration is refused with 503 and `Retry-After: 300`. Instances already registered keep working, but the relay stops recording their network, so network bans and the registration limit do not apply to them. |
   | `WEBHOOK_URL` | Starts with `https://` or `http://` | The relay sends no notices and writes no notice markers. |
   | `WEBHOOK_SECRET` | Any non-empty value | Notices are sent unsigned, with no `X-MinusPod-Signature` header. |

   - The 503 for a missing `IP_HASH_SECRET` also applies when the connecting address cannot be parsed.
   - In development (`ENVIRONMENT` is `development`) no hash is needed and the registration limit and network bans are skipped.

6. Check the relay. `/v1/health` answers with `status`, `environment`, `version` and `protocol`. The admin health route answers 200 with the token and 401 without it.

   ```bash
   curl -s https://culvert.example.com/v1/health
   curl -s https://culvert.example.com/v1/contract
   curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://culvert.example.com/admin/v1/health
   ```

## Deploy

A push to `main` deploys by itself once the checks pass. Nothing deploys from a branch, and the `deploy` job refuses to run on any ref except `refs/heads/main`.

The jobs in `.github/workflows/main.yml`, in order:

| Job | What it does |
|---|---|
| `checks` | `scripts/run_ci_checks.sh`: ruff, black, mypy, the admin contract check and pytest |
| `smoke` | `scripts/smoke_worker.py` against a local Worker. It also runs `uv run pywrangler sync --force` and uploads the resulting `pylock.toml` as the `worker-lock` artifact, kept 7 days. |
| `lock` | Needs `smoke`. Syncs on a fresh runner and compares with the tested lock through `scripts/compare_lock.py`. A difference lists each package added, removed or changed. |
| `deploy` | Needs all three. Runs only on a push to `main` with `CULVERT_DEPLOY_ENABLED` set to `true`. |

Steps of `deploy`:

1. Download the `worker-lock` artifact, sync, and compare with it again before touching production. A deploy re-run after the artifact expires fails at the download.
2. Record the live Worker version (`scripts/deploy_rollback.py record`). If the status cannot be read, the step fails and nothing in production has changed. On a first deploy, or when the live Worker is not healthy, it warns and the deploy proceeds with no rollback target.
3. Write `D1_DATABASE_ID` into `wrangler.toml` in the job's checkout. The step fails if the placeholder is still there.
4. Apply pending D1 migrations with `uv run pywrangler d1 migrations apply culvert --remote --force`.
5. Deploy with `uv run pywrangler deploy`. This also applies the Durable Object class migrations in `wrangler.toml`.
6. Check `/v1/health` with `scripts/check_deploy_health.py`. It polls up to 12 times, 10 seconds apart, and passes only when `status` is `ok` and `version` equals `__version__` in `backend/app/version.py`.
7. If step 6 fails after step 5 succeeded, roll the Worker back to the recorded version and poll until it reports the recorded app version. The job still ends as failed.

Cautions:

- Migrations run before the new code. Each must be additive, so the Worker already running works against the migrated schema. A destructive change takes two releases. See [migrations/README.md](../migrations/README.md).
- Migrations and Durable Object class migrations are not rolled back.
- The release process bumps `__version__` in `backend/app/version.py`, which is still `0.0.1`. The health check compares with that number, so a deploy without a bump cannot show that the new Worker is live.
- Settings load on every request. When `CHUNK_BYTES` or `ACK_EVERY_BYTES` exceeds `WINDOW_BYTES`, `Limits` raises and every request fails, `/v1/health` included. The health check catches it and triggers the rollback.
- The job cannot roll back in three cases. The Worker was not deployed in the run, this is the first deploy, or the live Worker did not answer a healthy `/v1/health` beforehand.
- The rollback is untested on Cloudflare.

To deploy or roll back by hand, put the real database ID in `wrangler.toml` only in a local copy and never commit it. With the Cloudflare credentials in the environment, run:

```bash
uv run pywrangler d1 migrations apply culvert --remote --force
uv run pywrangler deploy
uv run pywrangler deployments status --json
uv run pywrangler rollback <version-id> --yes -m "reason"
curl -s https://culvert.example.com/v1/health
```

## Worker vars

Set in `[vars]` in `wrangler.toml`. The names match `backend/app/config.py`, whose default applies when a var is unset.

- An integer var must be a positive whole number. A value that is zero, negative, not a number or a boolean is ignored and the default applies, with no error.
- `KILL_SWITCH` is true for `true`, `1`, `yes` or `on`, in any case. Anything else is false.
- Changing a var needs a deploy.
- `CHUNK_BYTES` and `ACK_EVERY_BYTES` must not exceed `WINDOW_BYTES`. A deploy that breaks this fails every request until it is rolled back.

| Var | Default | In `wrangler.toml` | Provisional | Meaning |
|---|---|---|---|---|
| `ENVIRONMENT` | `development` | `production` | No | `development` skips the IP hash, the network limit and network bans. Unset means development, so keep it set in production. |
| `MAX_STREAMS` | 8 | 8 | No | Concurrent streams per instance. Reported in `ready` and `/v1/contract`. |
| `CHUNK_BYTES` | 262144 | 262144 | No | Largest binary frame payload. Must not exceed `WINDOW_BYTES`. |
| `WINDOW_BYTES` | 4194304 | 4194304 | No | Unacknowledged bytes allowed per stream. |
| `ACK_EVERY_BYTES` | 1048576 | 1048576 | No | Drained bytes between `ack` frames. Must not exceed `WINDOW_BYTES`. |
| `RESPONSE_HEAD_TIMEOUT_S` | 30 | 30 | No | Seconds to wait for the app's `res` before answering 504. |
| `STALL_TIMEOUT_S` | 60 | 60 | No | Length in seconds of the window in which a listener must drain at least `MIN_DRAIN_BYTES` while bytes wait, or the stream is cancelled. A stream whose app sends nothing for this long, with nothing waiting for the listener, is cancelled as `idle`. |
| `MIN_DRAIN_BYTES` | 65536 | 65536 | No | Bytes a listener must drain per `STALL_TIMEOUT_S` window while bytes wait for it, or the remainder if less is left. Relay-internal, not reported to apps. |
| `STREAM_MAX_SECONDS` | 21600 | 21600 | No | Longest a stream may live, in seconds (6 hours). An older stream is cancelled like a stalled one. Relay-internal, not reported to apps. |
| `TEXT_FRAME_BYTES` | 65536 | 65536 | No | Largest text frame an app may send. A larger one is a `bad_frame` and closes the socket with 4003. |
| `WASTED_FRAMES_PER_HOUR` | 200 | 200 | No | Frames per hour on a socket that do no work: unknown types, unknown stream ids, frames answered with `err`. Past this the socket is closed with 4003. |
| `ROTATIONS_PER_SOCKET` | 5 | 5 | No | Successful `rotate` frames per socket. Further ones are answered `rotate_failed` and the socket stays open. |
| `IDLE_EXPIRY_DAYS` | 90 | 90 | No | Days without a connection before a registration expires. Reported to instances. |
| `USAGE_RETENTION_DAYS` | 30 | 30 | No | Days of `usage` rows and relay counters kept. |
| `TOMBSTONE_RETENTION_DAYS` | unset | unset | No | When set, a tombstone is deleted this many days after expiry and the address can be claimed again. Unset keeps tombstones. |
| `IDLE_EXPIRY_SECONDS` | unset | unset | No | Overrides the idle period in seconds. For local runs that need to see an expiry. Do not set it in production. |
| `DAILY_REQUESTS` | 2000 | 2000 | Yes | Listener requests per instance per UTC day. |
| `DAILY_BYTES` | 2147483648 | 2147483648 | Yes | Bytes per instance per UTC day (2 GiB). |
| `REGISTRATIONS_PER_IP_DAY` | 5 | 5 | Yes | New registrations per network per UTC day. |
| `KILL_SWITCH` | false | false | No | While true, every listener request and connect answers 429, whatever the runtime flag says. |
| `KILL_SWITCH_RETRY_S` | 900 | 900 | No | `Retry-After` in seconds on a 429 from the kill switch. |
| `FLUSH_INTERVAL_S` | 3600 | 3600 | No | Seconds after first traffic before an instance writes its usage to D1. |
| `CHECK_INTERVAL_S` | 86400 | 86400 | No | Seconds between an instance's D1 checks. |
| `ALARM_RETRY_S` | 600 | not set | No | Wait before a failed alarm job or a failed D1 comparison is tried again. |
| `CAP_DO_REQUESTS` | 100000 | 100000 | No | Daily Durable Object request cap the notices watch. |
| `CAP_DO_GB_S` | 13000 | 13000 | No | Daily Durable Object duration cap, in GB-s. |
| `CAP_D1_WRITES` | 100000 | 100000 | No | Daily D1 row-write cap. |
| `CAP_WORKER_REQUESTS` | 100000 | 100000 | No | Daily Worker request cap. |
| `CAP_WARN_PERCENT` | 80 | 80 | No | Percent of a cap that sends a warning. |
| `REGISTRATION_SPIKE_PER_DAY` | 50 | 50 | No | Registrations in one UTC day that send a spike notice. |

The three provisional values are placeholders until the load test settles design item 5b. `GET /admin/v1/limits` reports `provisional: true`.

## Limits and the kill switch

Each instance has these limits. A per-instance override replaces the Worker default for that instance.

| Limit | Default | Over the limit |
|---|---|---|
| Concurrent streams | `MAX_STREAMS` | A listener gets 429 `limited` with `Retry-After: 5`. |
| Requests per UTC day | `DAILY_REQUESTS` | A listener or connect gets 429 `limited` with `Retry-After` set to the seconds to the next UTC midnight. The live socket closes with 4002 once its last stream ends. |
| Bytes per UTC day | `DAILY_BYTES` | Same 429. The live socket closes with 4002 at once, so a running stream can be cut. |
| Registrations per network per UTC day | `REGISTRATIONS_PER_IP_DAY` | A first connect gets 429 `limited`. |

- Counters live in the instance's Durable Object and reset at UTC midnight. They are saved once per finished stream.
- An object evicted mid-stream loses that stream's counts, so an instance can pass a limit by a stream. A frame in flight can pass the byte limit by one chunk. Limits are best effort.
- The registration limit counts instances registered today from one network. IPv6 is cut to its /48 and an IPv4-mapped IPv6 address counts as IPv4.
- A row put back by the self-heal has no registration network and is not counted.

Set an override for one instance with the admin API. The call replaces all three overrides, and a null or missing field clears that override. `PUT` with `{}` clears all three.

```bash
curl -s -X PUT https://culvert.example.com/admin/v1/instances/<token-hash>/limits \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"streams": 4, "dailyRequests": 1000, "dailyBytes": null}'
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://culvert.example.com/admin/v1/instances/<token-hash>
```

`notified` in the answer is true when the instance's Durable Object heard the change. If it did not, the D1 change holds and the object adopts it at its next connect or daily check.

### Kill switch

Use it to stop all traffic through the relay, for example when a cap is about to be hit or an abuse needs time to sort out. To stop one instance or one network, ban it instead.

| Need | Use | Effect |
|---|---|---|
| Stop one instance or one network | A [ban](#bans-and-takedowns) through the admin API | Immediate. Closes that instance's socket with 4002 and answers 429 to its listeners and connects. |
| Stop everything | The kill switch | Answers 429 to every listener request and connect. Live sockets stay open. |

There are two switches, and either one turns the relay off:

| Switch | Set by | Needs a deploy |
|---|---|---|
| `KILL_SWITCH` var | `wrangler.toml` | Yes, to set and to clear |
| Runtime flag | `PUT /admin/v1/limits/kill-switch` | No |

Caution: while the switch is on, every listener and every connect gets 429, including instances that did nothing wrong. Lift it as soon as the cause is dealt with.

Steps to turn it on and off at runtime:

```bash
curl -s -X PUT https://culvert.example.com/admin/v1/limits/kill-switch \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"enabled": true}'
curl -s -X PUT https://culvert.example.com/admin/v1/limits/kill-switch \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"enabled": false}'
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://culvert.example.com/admin/v1/limits
```

- The answer and `GET /admin/v1/limits` report `killSwitchVar`, `killSwitchRuntime` and `killSwitch`, the effective value.
- The flag is one row in the D1 table `relay_settings`. The change applies to the next request, with no deploy.
- If the var is `true`, the effective value stays `true` after the flag is cleared. Clear the var with a deploy.

What it does:

- The Worker answers every listener request and every connect with 429, `X-Culvert: limited` and `Retry-After` set to `KILL_SWITCH_RETRY_S`, 900 seconds by default. It wakes no Durable Object.
- The runtime flag is read in the same D1 query as the token lookup, so a listener request still makes one D1 query and no write. A connect makes one small read for it.
- The switch is checked first. An unknown or expired token gets 429 as well, so nothing about whether a token exists leaks while the switch is on.
- Open sockets stay open, because the Worker cannot enumerate Durable Objects. Their relayed requests are refused at the Worker, which every listener request passes through.
- A client that honors `Retry-After` is back within that time after the switch is lifted. MinusPod's handling is untested.
- The seconds to the next UTC midnight apply to daily limits and bans, not to the kill switch.
- Instances see a refused connect with 429 and show the limited state. Listeners see 429 from their podcast app.
- `/v1/health`, `/v1/contract` and the admin routes keep answering.
- When D1 fails, the switch check lets a connect through, so a known instance can reconnect. A listener request gets 503.
- Setting the var needs a deploy, which ends every instance socket with no close frame. Instances reconnect with backoff.
- There is no live socket count, so the switch cannot report who was connected.

## Bans and takedowns

A ban stops one instance or one network. It is written to D1, then pushed to the instance's Durable Object, which closes its socket with 4002. Listeners get 429 `limited`, and a connect gets 429. The instance's own local feeds keep working.

Cautions:

- A reason is free text up to 200 characters. It cannot contain `://` or a run of 32 or more hex characters, so do not paste a URL or a hash into it. Refer to an issue as `takedown, issue 12`.
- Ban from a pasted feed address, not by copying the token. The route stores only the token hash. It never stores or logs the address, the path or the key.
- The takedown issue is public. The form tells reporters to remove `?key=` and everything after it before they paste an address.
- Bans have no expiry. They stay until lifted, and survive the instance's own expiry.
- A ban has no reset time. A banned instance or listener gets 429 with `Retry-After` set to the seconds to the next UTC midnight, so it retries once a day.

All routes take `Authorization: Bearer <ADMIN_TOKEN>`. The examples assume `ADMIN_TOKEN` is set in the shell.

### Ban from a reported address

Use this when a takedown request arrives. The form lives in `.github/ISSUE_TEMPLATE/takedown-request.yml` and asks for one address per line, starting with `https://culvert.minuspod.app/r/`.

1. Read the request. Confirm it names an address under `/r/<token>/`. Ignore anything after `?key=`.
2. Send the address as the reporter gave it.

   ```bash
   curl -s -X POST https://culvert.example.com/admin/v1/bans/from-url \
     -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
     -d '{"url": "https://culvert.example.com/r/<route-token>/<slug-hash>", "reason": "takedown, issue 12"}'
   ```

3. Check the answer. It holds `kind` (`token`), `hash` (the token hash), `banned` (true) and `notified` (the number of instances whose object answered, 1 when it was connected or registered).
4. Answers other than 200: 422 `no_token_in_url` when the text holds no `/r/` plus 64 hex characters, 422 `invalid_reason` for a bad reason, and 401 for a bad token.
5. Reply on the issue that the instance was stopped. Do not repeat the address.

If the token was never registered, the ban still holds. The instance gets 429 when it first connects.

### Ban or unban by hash

Use this when the token hash is already known, for example from the metrics routes.

```bash
curl -s -X POST https://culvert.example.com/admin/v1/bans/tokens/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "abuse"}'
curl -s -X DELETE https://culvert.example.com/admin/v1/bans/tokens/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN"
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://culvert.example.com/admin/v1/bans
```

- `reason` defaults to `takedown` when omitted.
- An unban answers 404 `not_found` when there was no such ban.
- The list shows the newest 200 bans with `kind`, `hash`, `reason` and `bannedDay`.

### Ban or unban a network

Use this for a source that keeps registering instances. A network hash is the salted hash of the address an instance connected from, an IPv6 address cut to its /48.

```bash
curl -s -X POST https://culvert.example.com/admin/v1/bans/networks/<network-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "bulk registration"}'
curl -s -X DELETE https://culvert.example.com/admin/v1/bans/networks/<network-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

- A network ban refuses new connects from that network. It also closes the sockets of up to 500 registered instances whose last connect came from it.
- Take the network hash from the answer of the instance route below, or from `GET /admin/v1/bans`. No other route returns one.
- A network ban needs `IP_HASH_SECRET`. Without a usable secret the relay has no network hash to match.
- Rotating `IP_HASH_SECRET` voids existing network bans. See [rotating secrets](#rotating-secrets).

### Ban the network of an instance

Use this when one instance is the problem and the whole network behind it should be stopped. The relay reads the network the instance last connected from, so the operator never handles the hash.

```bash
curl -s -X POST https://culvert.example.com/admin/v1/bans/networks/from-instance/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "bulk registration"}'
```

- The answer has the shape of any network ban: `kind` (`ip`), `hash` (the network hash), `banned` (true) and `notified`. Keep `hash` to lift the ban with `DELETE /admin/v1/bans/networks/<network-hash>`.
- `reason` defaults to `takedown`, and the same rules apply as for other bans.
- 404 `not_found` when the token hash is unknown or its address expired.
- 409 `no_network_recorded` when the instance has no network on record. That happens when it connected in development mode, or without a usable `IP_HASH_SECRET`. Nothing is banned.
- 422 `invalid_reason` for a bad reason, and 401 for a bad token.
- The ban covers every instance whose last connect came from that network, up to 500 sockets, the named one included.

### Per-instance overrides

See [limits and the kill switch](#limits-and-the-kill-switch). To look an instance up by token hash, use `GET /admin/v1/instances/<token-hash>`. It returns the days registered and last connected, `expired`, `banned`, the overrides, the effective limits and today's usage.

## Health and metrics

Public routes need no token:

| Route | Answers |
|---|---|
| `GET /v1/health` | `status`, `environment`, `version`, `protocol`. Used by the deploy check. |
| `GET /v1/contract` | The contract version, the server version, `maxStreams`, `windowBytes`, `chunkBytes` and `idleExpiryDays`. |

Admin routes:

| Route | Answers |
|---|---|
| `GET /admin/v1/health` | `instancesSeenToday`, `instancesWithTrafficToday`, `listenerRequestsToday`, `errorsToday` by class and `errorPercentToday` |
| `GET /admin/v1/metrics` | Today's totals against the caps, and the 20 busiest instances by bytes |
| `GET /admin/v1/limits` | The Worker defaults, the kill switch (var, runtime flag and effective value) and `provisional` |

How to read them:

- There is no live socket count. A Durable Object cannot be enumerated, and a write at every connect would spend the D1 write cap.
- `instancesSeenToday` counts non-expired instances whose last-connected day is today. A connect, or the daily check while connected, sets it, so a long-lived socket can show up to a check interval late.
- `instancesWithTrafficToday` counts instances with a `usage` row today.
- `errorsToday` counts only requests that reached a Durable Object, by class: `offline`, `limited`, `timeout`, `origin_error`, `stalled`, `idle`, `lifetime`, `socket_closed`, `window_exceeded` and others from the frame specification. A 404, 410 or a ban answered by the Worker is not counted.
- `listenerRequestsToday` is the flushed request count plus the `offline` and `limited` errors. `errorPercentToday` is each class as a percent of it.
- Everything comes from rows the objects flush to D1, so it lags by up to `FLUSH_INTERVAL_S`. `lagSeconds` reports it.
- Metrics are estimates, and `estimated` is true. The formulas:

  | Cap | Estimate |
  |---|---|
  | `worker_requests` | Relayed listener requests. Requests the Worker answered alone are left out. |
  | `durable_object_requests` | Requests plus bytes divided by `CHUNK_BYTES` times 20, for incoming frames |
  | `durable_object_duration` | Active seconds times 0.125 GB (128 MB) |
  | `d1_writes` | At least one per instance with traffic, plus one per instance seen today |

- Use the Cloudflare dashboard for the true figures.

## Webhooks

Optional. Set `WEBHOOK_URL` to turn them on. They run on the hourly cron at minute 7, so they never delay a relayed request.

| Event | When | Fields besides `event` and `timestamp` |
|---|---|---|
| `Relay Cap Warning` | A daily cap passes `CAP_WARN_PERCENT` | `cap`, `used`, `limit`, `percent` |
| `Relay Cap Reached` | A daily cap is reached | `cap`, `used`, `limit`, `percent` |
| `Relay Registration Spike` | Registrations today reach `REGISTRATION_SPIKE_PER_DAY` | `registrations_today`, `threshold` |
| `Relay Instances Over Limit` | The count of instances over their own daily limit rises | `instances` |
| `Notifications Suppressed` | An event name passed its hourly cap | `suppressed_event`, `per_hour` |

- `cap` is one of `durable_object_requests`, `durable_object_duration`, `d1_writes` or `worker_requests`.
- A payload holds counts and percentages only. It never holds a token, a token hash, a network hash or an address.
- `timestamp` is UTC, like `2026-12-19T10:07:00Z`. Field order is `event`, `timestamp`, then the fields.
- The request is a POST with `Content-Type: application/json`. With `WEBHOOK_SECRET` set it carries `X-MinusPod-Signature: sha256=<hex>`, the HMAC-SHA256 of the raw body under the secret.

Example body:

```json
{"event": "Relay Cap Warning", "timestamp": "2026-12-19T10:07:00Z", "cap": "worker_requests", "used": 82000, "limit": 100000, "percent": 82}
```

Verify the signature over the raw bytes, before parsing:

```python
import hashlib
import hmac


def valid(body: bytes, header: str, secret: str) -> bool:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", header)
```

Rate caps and delivery:

- Each cap level and each spike goes out once per UTC day. The over-limit notice goes out again only when its count rises.
- An event name goes out at most 5 times per UTC hour. The sixth sends one `Notifications Suppressed` notice and the rest are dropped.
- A receiver that fails (a network error or a status of 500 or above) is tried twice and then skipped. Any status below 500 counts as delivered.
- A skipped event is not retried, because its once-per-day marker is already written. If the receiver was down, the notice for that cap level is lost for the day.
- The totals are the estimates above, so a notice can lag by up to an hour.

## The alarm

Each Durable Object has one alarm slot shared by four jobs. The alarm is set to the earliest due job, and only when that time changed, because each `setAlarm` writes a row.

| Job | Due | What it does |
|---|---|---|
| Flush | `FLUSH_INTERVAL_S` after the first traffic since the last flush. An instance with no traffic has none due. | Adds the counters to the instance's `usage` row for each day covered, and the error counts to `relay_counters`, in one D1 batch. A failed write keeps the counters and retries after `ALARM_RETRY_S`. |
| Check | `CHECK_INTERVAL_S` after the last check | Compares the D1 row with the object and writes a missing row back. Refreshes the last-connected day while a socket is open and adopts bans and overrides. Closes the socket with 4002 or 4004 if the instance is now limited or expired. |
| Expire | `IDLE_EXPIRY_DAYS` after the last moment a socket was open | Writes the tombstone to D1 and then to the object. Drops everything else it holds and blanks the secret hash and network hashes in D1. A socket that is open restarts the period. |
| Purge | `TOMBSTONE_RETENTION_DAYS` after expiry, when set | Deletes the tombstone in D1 and in the object. |

Jobs run in the order flush, check, expire, purge. A job that throws is retried after `ALARM_RETRY_S` and the others still run. The alarm handler never lets an exception out.

Estimated cost, not measured on a deployed relay:

- Every alarm invocation counts as a Durable Object request and wakes a hibernated object.
- Check: one request per registered instance per day until it expires, connected or not. In D1, two reads (the `instances` row and the `bans` table), and one row written when the last-connected day or network changed.
- Flush: at most one per `FLUSH_INTERVAL_S` per instance with traffic. In D1, one batch with one `usage` row per day covered and one `relay_counters` row per error class per day.
- Storage rows: each schedule change, counter save and `setAlarm` is a row in the object's SQLite storage.
- Expire and purge: a handful of writes once, at the end of an address's life.
- The hourly Worker cron, separate from the alarms, runs two `DELETE` statements on every run. When a webhook URL is set it also runs a few aggregate reads over today's `usage` and `instances` rows.

## Data stores and what losing each does

| Store | Holds | Authority |
|---|---|---|
| Durable Object storage, one per instance | Token hash, secret hash, tombstone, ban flag, overrides, counters, schedule, last connect time | Wins for the secret hash and the registration day. A tombstone in either store wins over its absence. |
| D1 `instances` | Token hash, secret hash, registration day, last-connected day, two network hashes, overrides, ban mirror, tombstone and its day | Wins for bans and overrides set by an operator. The Worker reads it on every listener request. |
| D1 `usage` | Token hash, day, requests, bytes, active seconds, peak streams | Reporting only |
| D1 `relay_settings` | The runtime kill switch flag | Wins. The Worker reads it on every listener request and connect. |
| D1 `bans` | Token or network hash, reason, day | Wins for bans |
| D1 `relay_counters` | Relay-wide error counts per day and notice markers per hour or day. No instance in them. | Reporting only |

| What is lost | What listeners and instances see | What to do |
|---|---|---|
| D1 `instances` row or table | Listeners of an affected instance get 404 until its next connect or daily check, at most a day. The object then writes the row back, including its overrides. | Nothing. Re-run the migrations if the table itself is gone. |
| D1 `bans` | Bans no longer apply. The object clears its own ban flag when it reconciles. | Set the bans again. |
| D1 `usage` or `relay_counters` | Metrics and health counts restart from zero | Nothing |
| D1 `relay_settings` | The runtime kill switch turns off. The `KILL_SWITCH` var still applies. | Set the flag again if it was on. |
| A Durable Object's storage | Nothing. The instance registers again on its next connect, checked against D1. | Nothing |
| Both D1 row and object storage for an address | The next connect registers as new. Only a tombstone survives such a loss. | Nothing |

- Only hashes are stored in both places, so losing one never opens a takeover.
- D1 has point-in-time restore, 7 days on the free plan, as stated in the design. A daily export is optional because nothing in D1 is irreplaceable.
- A D1 failure during the connect-time check does not refuse an instance whose object has its storage. The check is retried after `ALARM_RETRY_S`.
- A first registration needs D1. Without it the connect answers 503 with `Retry-After: 30` and no `X-Culvert`.
- When D1 is down, every listener request answers 503 with `Retry-After: 30` and no `X-Culvert`, because the Worker cannot read the token row. No Durable Object wakes.
- Webhook dedupe markers are written before the send. A notice that failed to deliver is therefore not sent again that day.

## Retention

| What | Kept for | Var |
|---|---|---|
| `usage` rows and relay counters | `USAGE_RETENTION_DAYS` (30). The hourly cron deletes older rows. | `USAGE_RETENTION_DAYS` |
| An instance's registration | Until it has not connected for `IDLE_EXPIRY_DAYS` (90) | `IDLE_EXPIRY_DAYS` |
| A tombstone | Kept. When `TOMBSTONE_RETENTION_DAYS` is set, deleted that many days after expiry. | `TOMBSTONE_RETENTION_DAYS` |
| Bans | Until lifted | none |

An expired address keeps its token hash and tombstone. Its secret hash is replaced with zeros and its network hashes are cleared.

## Rotating secrets

| Secret | Effect of changing it |
|---|---|
| `ADMIN_TOKEN` | Admin calls with the old token answer 401. No other behavior changes. |
| `IP_HASH_SECRET` | Every network hash changes. See below. |
| `WEBHOOK_URL`, `WEBHOOK_SECRET` | The next hourly run uses the new values. Update the receiver first. |

To rotate `ADMIN_TOKEN`:

1. Run `uv run pywrangler secret put ADMIN_TOKEN` and enter a value of at least 32 characters.
2. Confirm the old token now answers 401 on `/admin/v1/health` and the new one answers 200.
3. Update wherever the token is stored. A value under 32 characters turns the routes off, with 404.

Rotating `IP_HASH_SECRET` is destructive. Do it only if the old value leaked.

- A network ban holds the old hash, and the relay now hashes the same address differently. Existing network bans stop matching, so a banned network can connect again.
- A network ban placed with a new hash reaches only instances whose last connect after the change came from that network.
- Registration counts for the day are keyed by the old hash, so the limit for the current day restarts for each network.
- Instance sockets and token bans are unaffected.
- After the change, list the bans with `GET /admin/v1/bans`, delete the stale network bans and place them again with the new hashes.

## Logs

- `wrangler.toml` turns app log lines on, and turns per-request invocation logs and traces off. Invocation logs store headers and client addresses.
- A line is JSON with five fixed fields:

  ```json
  {"ts":"2026-12-19T10:00Z","route":"listener","status":200,"bytes":1048576,"error":""}
  ```

  | Field | Value |
  |---|---|
  | `ts` | The UTC time rounded down to the hour |
  | `route` | `worker`, `listener`, `connect`, `admin`, `alarm`, `scheduled` or `socket` |
  | `status` | An HTTP status, or 200 or 500 for an alarm |
  | `bytes` | Bytes relayed, 0 where none apply |
  | `error` | The `X-Culvert` value, an error class, or an exception type name. Empty when none. A database error logs only the exception type name. |

- A line never holds a path, a query, a token, a token hash, a listener address, a user agent or a range. A test fails if a log call carries one.
- To confirm invocation logs are off, check that `wrangler.toml` still has `invocation_logs = false` and `enabled = false` under `[observability.traces]`. Then check the Worker's observability settings in the Cloudflare dashboard.
- Cloudflare keeps its own aggregate analytics for the zone, which the relay does not control.

## Local development

```bash
uv sync
scripts/run_ci_checks.sh
cp .dev.vars.example .dev.vars
uv run pywrangler d1 migrations apply culvert --local
uv run pywrangler dev --ip 127.0.0.1 --port 8787
```

- `.dev.vars` holds placeholder secrets and is not committed. It sets `ENVIRONMENT=development`, so no real `IP_HASH_SECRET` is needed. Leave `ADMIN_TOKEN` out to keep the admin routes off.
- `curl http://127.0.0.1:8787/v1/health` and `/v1/contract` should answer.
- To run the hourly job locally, start the server with `--test-scheduled` and request `/cdn-cgi/handler/scheduled?cron=7+*+*+*+*`.
- Nothing here contacts Cloudflare.

### Smoke test

`uv run python scripts/smoke_worker.py` is what the `smoke` CI job runs. It needs network access to fetch wrangler on first use and never contacts Cloudflare's API.

- It applies the migrations to a fresh local D1 database and starts `pywrangler dev`.
- It checks the routes, registration, a 16 MiB byte-identical relay, the stream cap, window enforcement, a slow listener, stalled listeners, cancel, reconnect, rotation, malformed frames and an offline tombstone.
- It restarts the Worker with low limits and short alarm intervals to check limits, bans through the admin API, expiry, self-heal and signed webhooks. It then restarts twice, for an unconfigured production relay and for the kill switch.
- `--size-mib` changes the body size. The run takes about three minutes.
- It prints the relay rate, the slow listener's peak unacknowledged bytes and the stall cancel time, and stops the dev server on exit.

Run it under a memory cap and a deadline:

```bash
systemd-run --user --scope -q -p MemoryMax=4G -p MemorySwapMax=0 timeout 900 uv run python scripts/smoke_worker.py
```

### Admin API contract

`contract/admin-openapi.json` is generated from the FastAPI app and never edited by hand. `uv run python scripts/generate_openapi.py` rewrites it, and `--check` fails when it is out of date. The routes live in `backend/app/api/admin/routes.py` and call `backend/app/services/admin.py`.

## Self-hosting a relay for MinusPod

Do this when the official relay is not wanted. Whoever runs a relay sets its own limits, rules and privacy practices.

Caution: changing the relay server in MinusPod is a reset. The instance gets a new address and every remote URL changes.

1. Fork the repository.
2. In `wrangler.toml`, change the `routes` pattern to the new hostname. Do not commit the database ID.
3. Complete [one-time setup](#one-time-setup) with the new hostname, and set the `CULVERT_URL` variable to it.
4. Deploy, and check `https://culvert.example.com/v1/health`.
5. In MinusPod, open Settings, find **Culvert (feed relay)** and put the relay address in the **Relay server** field. The address must be HTTPS, except for localhost.
6. Confirm the change when MinusPod asks. The old relay forgets the old address on its own.
7. Watch the connection state in Settings. It should reach Connected. `GET /admin/v1/health` should then show `instancesSeenToday` of 1 or more.

Also decide:

- Whether to keep the free-plan limits. Raise the `DAILY_*` and `CAP_*` vars after a move to a paid plan.
- Where reports go. The takedown form in this repository names the official relay. Replace it, and [acceptable-use.md](acceptable-use.md) and [privacy.md](privacy.md), with the relay's own.
- Cloudflare enforces its terms per account. A complaint about a relay can affect everything else on the account. See [design.md](design.md) section 5.10.

## Troubleshooting

### What a listener sees

`X-Culvert` is the response header the relay sets on its own answers. The origin's answers pass through without it.

| Status | `X-Culvert` | Cause | What to do |
|---|---|---|---|
| 404 | none | The path is not `/r/<64 hex>/<more>`, or the token has no D1 row: never registered, or the row was lost. | For a lost row, wait for the instance's next connect or daily check. |
| 405 | none | A method other than GET or HEAD. | None. The relay serves only those. |
| 410 | `expired` | The address is tombstoned after idle expiry or an operator action. It cannot be registered again. | The instance owner resets the address in MinusPod. |
| 429 | `limited` | The instance is banned, over a daily limit, already at its stream cap, or the kill switch is on. | Read `Retry-After`. 5 seconds means the stream cap. `KILL_SWITCH_RETRY_S` (900 by default) means the kill switch. Otherwise it is the time to the next UTC midnight. Check `GET /admin/v1/instances/<token-hash>`. |
| 502 | `origin_error` | The app sent an `err` before its `res`, sent a `res` with a status outside 200 to 599, or could not produce a response. | Check the MinusPod log and load. |
| 503 | `offline` | The instance is registered but has no socket, or its socket dropped or was replaced before `res`. `Retry-After: 300`. | Check that MinusPod is running and online. |
| 503 | none | The origin's own 503, for example an episode still processing, with the origin's `Retry-After`. | Wait. It is MinusPod, not the relay. |
| 503 | none | The Worker could not read the token row in D1. `Retry-After: 30`. The log line has route `listener`, status 503 and the exception type name in `error`. | Check Cloudflare's status for D1. Podcast apps retry after `Retry-After`. |
| 504 | `timeout` | No `res` within `RESPONSE_HEAD_TIMEOUT_S`. | Check MinusPod load. |

A socket that drops mid-stream aborts the response. The podcast app resumes with a `Range` request.

### What an instance sees on connect

| Status | `X-Culvert` | Cause |
|---|---|---|
| 400 | none | A header is missing, or the token or secret is not 64 lowercase hex characters, or the request is not a WebSocket upgrade. |
| 401 | `secret_rejected` | The secret does not match the registered hash. Often a restored database backup. |
| 410 | `expired` | The address is tombstoned. |
| 426 | `protocol` | The relay does not support the protocol number sent. |
| 429 | `limited` | Banned, over a daily limit, registration limit for its network, or the kill switch. `Retry-After` is the seconds to the next UTC midnight, or `KILL_SWITCH_RETRY_S` for the kill switch. |
| 503 | none | A first registration with no usable `IP_HASH_SECRET`, or an unparseable connecting address, outside development. `Retry-After: 300`. |
| 503 | none | A first registration while D1 fails. `Retry-After: 30`. The log line has route `connect`, status 503 and the exception type name in `error`. |

Close codes on a live socket: 4001 replaced by a newer connection, 4002 banned or over a limit, 4003 protocol error, 4004 the address expired while open. The same backup running on two machines shows as repeated 4001 closes.

### Operator symptoms

| Symptom | Likely cause | What to do |
|---|---|---|
| Admin routes answer 404 | `ADMIN_TOKEN` is unset or under 32 characters, or the path is not under `/admin/v1/` | Set the secret. |
| Admin routes answer 401 | Wrong or missing bearer token | Use the current token. |
| Admin answer 422 | `invalid_request`, `invalid_reason` or `no_token_in_url`. The body is not echoed. | Fix the JSON, the reason or the address. |
| First admin request is slow | FastAPI and pydantic import on the first authorized request | None. Later requests are fast. |
| New instances cannot register, 503 | `IP_HASH_SECRET` is missing or short | Set it. |
| New instances get 429 | The network is at `REGISTRATIONS_PER_IP_DAY`, or it is banned | Raise the var or lift the ban. |
| Metrics show zeros after traffic | Usage reaches D1 only on a flush | Wait up to `FLUSH_INTERVAL_S`. |
| No webhook arrives | No `WEBHOOK_URL`, the cap level was sent today, the hourly cap was hit, or the receiver was down | Check the secrets and the receiver. A skipped event is not retried. |
| Deploy fails at the lock check | The synced Worker packages differ from the tested ones | Read the listed packages and re-run the workflow. |
| Deploy fails at the health check | The new Worker is unhealthy or reports another version | The job rolls back. Check `__version__` and the settings. |
| Deploy re-run fails at the artifact download | The `worker-lock` artifact expired after 7 days | Push a new commit to `main`. |
| Everything answers 429 | The kill switch is on | Clear the runtime flag with `PUT /admin/v1/limits/kill-switch`. If `killSwitchVar` is true, set `KILL_SWITCH = false` and deploy. Clients return within `KILL_SWITCH_RETRY_S`. |
| Listeners get 503 with `Retry-After: 30` and logs show an exception type in `error` | D1 is failing | Check Cloudflare's status for D1. Nothing needs a deploy. |
| Every request fails, `/v1/health` included | `CHUNK_BYTES` or `ACK_EVERY_BYTES` exceeds `WINDOW_BYTES` | Fix the var and deploy, or roll back. |
| An instance's network cannot be found for a ban | The instance has no recorded network (409 `no_network_recorded`) | Ban the instance by token hash. |

[Back to the README](../README.md)
