# Operations

[< Docs index](README.md) | [Project README](../README.md)

Day-two work on a running relay. All admin examples assume `ADMIN_TOKEN` is set in the shell and every route takes `Authorization: Bearer <ADMIN_TOKEN>`. Nothing here has run against Cloudflare yet ([status.md](status.md)).

## Contents

- [Health and metrics](#health-and-metrics)
- [Per-instance limits](#per-instance-limits)
- [Kill switch](#kill-switch)
- [Bans and takedowns](#bans-and-takedowns)
- [Webhooks](#webhooks)
- [Rotating secrets](#rotating-secrets)
- [Logs](#logs)
- [Recovering from data loss](#recovering-from-data-loss)

## Health and metrics

| Route | Answers |
|---|---|
| `GET /v1/health` | `status`, `environment`, `version`, `protocol`. No token. Used by the deploy check. |
| `GET /v1/contract` | The [contract version](glossary.md#contract-version), server version, `maxStreams`, `windowBytes`, `chunkBytes` and `idleExpiryDays`. No token. |
| `GET /admin/v1/health` | `instancesSeenToday`, `instancesWithTrafficToday`, `listenerRequestsToday`, `errorsToday` by class and `errorPercentToday` |
| `GET /admin/v1/metrics` | Today's totals against the caps, and the 20 busiest instances by bytes |
| `GET /admin/v1/limits` | The Worker defaults, the [kill switch](glossary.md#kill-switch) (var, runtime flag, effective value) and `provisional` |

Reading them:

- There is no live socket count: an object cannot be enumerated, and a write at every connect would spend the [D1](glossary.md#d1) write cap.
- `instancesSeenToday` counts non-expired instances whose last-connected day is today, set by a connect or the daily check while connected, so a long-lived socket can show up to a check interval late. `instancesWithTrafficToday` counts instances with a `usage` row today.
- `errorsToday` counts only requests that reached a [Durable Object](glossary.md#durable-object), by class: `offline`, `limited`, `timeout`, `origin_error`, `stalled`, `idle`, `lifetime`, `socket_closed`, `window_exceeded` and the other codes in [protocol.md](../contract/protocol.md#error-codes). A 404, 410 or ban answered by the Worker is not counted.
- `listenerRequestsToday` is the flushed request count plus the `offline` and `limited` errors. `errorPercentToday` is each class as a percent of it.
- Everything comes from rows the objects flush to D1, so it lags by up to `FLUSH_INTERVAL_S`. `lagSeconds` reports it.
- Metrics are estimates (`estimated` is true). Use the Cloudflare dashboard for true figures:

  | Cap | Estimate |
  |---|---|
  | `worker_requests` | Relayed [listener](glossary.md#listener) requests. Requests the Worker answered alone are left out. |
  | `durable_object_requests` | Requests plus bytes divided by `CHUNK_BYTES`, times 20, for incoming frames |
  | `durable_object_duration` | Active seconds times 0.125 GB (128 MB) |
  | `d1_writes` | At least one per instance with traffic, plus one per instance seen today |

## Per-instance limits

Defaults and what happens over a limit are in [how it works](how-it-works.md#limits). Set an override for one instance. The call replaces all three overrides, a null or missing field clears that one, and `{}` clears all:

```bash
curl -s -X PUT https://relay.example.com/admin/v1/instances/<token-hash>/limits \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"streams": 4, "dailyRequests": 1000, "dailyBytes": null}'
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://relay.example.com/admin/v1/instances/<token-hash>
```

`notified` in the answer is true when the instance's object heard the change. If not, the D1 change holds and the object adopts it at its next connect or daily check. The instance route returns the days registered and last connected, `expired`, `banned`, the overrides, the effective limits and today's usage.

## Kill switch

Use it to stop all traffic, for example when a cap is about to be hit. To stop one instance or network, [ban](#bans-and-takedowns) it instead: a ban is immediate and closes that instance's socket with 4002.

Caution: while the switch is on, every listener and every connect gets 429, including instances that did nothing wrong. Lift it as soon as the cause is dealt with.

Two switches exist, and either turns the relay off:

| Switch | Set by | Needs a deploy |
|---|---|---|
| `KILL_SWITCH` var | `wrangler.toml` | Yes, to set and to clear |
| Runtime flag | `PUT /admin/v1/limits/kill-switch` | No |

```bash
curl -s -X PUT https://relay.example.com/admin/v1/limits/kill-switch \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"enabled": true}'
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://relay.example.com/admin/v1/limits
```

Send `{"enabled": false}` to lift it.

- The answer and `GET /admin/v1/limits` report `killSwitchVar`, `killSwitchRuntime` and `killSwitch`, the effective value. If the var is `true`, the effective value stays `true` after the flag is cleared. Clear the var with a deploy.
- A client that honors `Retry-After` is back within `KILL_SWITCH_RETRY_S` of the lift. MinusPod's handling is untested.
- Instances see a refused connect as 429 and show the limited state. `/v1/health`, `/v1/contract` and the admin routes keep answering.
- When D1 fails, the switch check lets a connect through so a known instance can reconnect. A listener request gets 503.
- Setting the var needs a deploy, which ends every instance socket.
- There is no live socket count, so the switch cannot report who was connected.

## Bans and takedowns

A ban stops one instance or network. Listeners and connects get 429 `limited`, and the instance's own local feeds keep working. How it propagates is in [how it works](how-it-works.md#bans).

Cautions:

- A reason is free text up to 200 characters. It cannot contain `://` or a run of 32 or more hex characters, so never paste a URL or hash into it. Write `takedown, issue 12`.
- Ban from a pasted feed address, not by copying the token. The route stores only the token hash and never stores or logs the address, path or key.
- The takedown issue is public. The form tells reporters to remove `?key=` and everything after it.
- Bans have no expiry and survive the instance's own expiry. A banned instance or listener gets `Retry-After` set to the seconds to the next UTC midnight, so it retries once a day.

### Ban from a reported address

The form is `.github/ISSUE_TEMPLATE/takedown-request.yml`. It asks for one address per line, starting with the relay's `/r/` URL.

1. Confirm the request names an address under `/r/<token>/`. Ignore anything after `?key=`.
2. Send the address as given:

   ```bash
   curl -s -X POST https://relay.example.com/admin/v1/bans/from-url \
     -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
     -d '{"url": "https://relay.example.com/r/<route-token>/<slug-hash>", "reason": "takedown, issue 12"}'
   ```

3. Check the answer: `kind` (`token`), `hash`, `banned` (true) and `notified` (instances whose object answered, 1 when connected or registered). Errors: 422 `no_token_in_url` when the text holds no `/r/` plus 64 hex characters, 422 `invalid_reason`, 401 for a bad token.
4. Reply on the issue that the instance was stopped. Do not repeat the address.

A token that was never registered is still banned, and gets 429 when it first connects.

### By hash

```bash
curl -s -X POST https://relay.example.com/admin/v1/bans/tokens/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "abuse"}'
curl -s -X DELETE https://relay.example.com/admin/v1/bans/tokens/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN"
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://relay.example.com/admin/v1/bans
```

- `reason` defaults to `takedown`. Unbanning with no such ban answers 404 `not_found`.
- The list shows the newest 200 bans with `kind`, `hash`, `reason` and `bannedDay`.

### A network

Use this for a source that keeps registering instances. A network hash is the salted hash of the address an instance connected from, an IPv6 address cut to its /48.

```bash
curl -s -X POST https://relay.example.com/admin/v1/bans/networks/<network-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "bulk registration"}'
curl -s -X DELETE https://relay.example.com/admin/v1/bans/networks/<network-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

- It refuses new connects from that network and closes the sockets of up to 500 registered instances whose last connect came from it.
- No route returns a network hash except `GET /admin/v1/bans` and the answer of the route below.
- It needs `IP_HASH_SECRET`. Rotating that secret voids existing network bans ([below](#rotating-secrets)).

### The network of an instance

Use this when one instance is the problem. The relay reads the network it last connected from, so you never handle the hash.

```bash
curl -s -X POST https://relay.example.com/admin/v1/bans/networks/from-instance/<token-hash> \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "bulk registration"}'
```

- The answer is a [network ban](glossary.md#network-ban): `kind` (`ip`), `hash`, `banned`, `notified`. Keep `hash` to lift it with `DELETE /admin/v1/bans/networks/<network-hash>`.
- 404 `not_found` for an unknown or expired token hash. 409 `no_network_recorded` when the instance has none on record (it connected in development, or without a usable `IP_HASH_SECRET`), and nothing is banned. 422 `invalid_reason`, 401 for a bad token.
- The ban covers every instance whose last connect came from that network, up to 500 sockets.

## Webhooks

Optional. Set `WEBHOOK_URL` to turn them on. They run on the hourly cron at minute 7, so they never delay a relayed request.

| Event | When | Fields besides `event` and `timestamp` |
|---|---|---|
| `Relay Cap Warning` | A daily cap passes `CAP_WARN_PERCENT` | `cap`, `used`, `limit`, `percent` |
| `Relay Cap Reached` | A daily cap is reached | `cap`, `used`, `limit`, `percent` |
| `Relay Registration Spike` | Registrations today reach `REGISTRATION_SPIKE_PER_DAY` | `registrations_today`, `threshold` |
| `Relay Instances Over Limit` | The count of instances over their own daily limit rises | `instances` |
| `Notifications Suppressed` | An event name passed its hourly cap | `suppressed_event`, `per_hour` |

- `cap` is `durable_object_requests`, `durable_object_duration`, `d1_writes` or `worker_requests`.
- A payload holds counts and percentages only, never a token, token hash, network hash or address.
- `timestamp` is UTC, like `2026-12-19T10:07:00Z`. Field order is `event`, `timestamp`, then the fields.
- The request is a POST with `Content-Type: application/json`. With `WEBHOOK_SECRET` set it carries `X-MinusPod-Signature: sha256=<hex>`, the HMAC-SHA256 of the raw body under the secret, the same scheme MinusPod and AdSieve use. The sender does not follow redirects, treats a 3xx as failed and gives up after 10 seconds.

```json
{"event": "Relay Cap Warning", "timestamp": "2026-12-19T10:07:00Z", "cap": "worker_requests", "used": 82000, "limit": 100000, "percent": 82}
```

Verify over the raw bytes, before parsing:

```python
import hashlib
import hmac


def valid(body: bytes, header: str, secret: str) -> bool:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", header)
```

Delivery:

- Each cap level and each spike goes out once per UTC day. The over-limit notice goes out again only when its count rises.
- An event name goes out at most 5 times per UTC hour. The sixth sends one `Notifications Suppressed` notice and the rest are dropped.
- A receiver that fails (network error or status 500 or above) is tried twice and then skipped. Any status below 500 counts as delivered.
- The once-per-day marker is written before the send, so a skipped notice is not retried: if the receiver was down, that cap level's notice is lost for the day.
- Totals are the estimates above, so a notice can lag by up to an hour.

## Rotating secrets

| Secret | Effect of changing it |
|---|---|
| `ADMIN_TOKEN` | Admin calls with the old token answer 401. Nothing else changes. |
| `IP_HASH_SECRET` | Every network hash changes. See below. |
| `WEBHOOK_URL`, `WEBHOOK_SECRET` | The next hourly run uses the new values. Update the receiver first. |

To rotate `ADMIN_TOKEN`:

1. Run `uv run pywrangler secret put ADMIN_TOKEN` and enter at least 32 characters. A shorter value turns the routes off with 404.
2. Confirm the old token answers 401 on `/admin/v1/health` and the new one 200.
3. Update wherever the token is stored.

Caution: rotating `IP_HASH_SECRET` is destructive. Do it only if the old value leaked.

- Existing network bans hold the old hash and stop matching, so a banned network can connect again.
- A network ban placed with a new hash reaches only instances whose last connect since the change came from that network.
- Registration counts for the day are keyed by the old hash, so the current day's limit restarts for each network.
- Sockets and token bans are unaffected.
- Afterwards list the bans, delete the stale network bans and place them again.

## Logs

`wrangler.toml` turns app log lines on and per-request invocation logs and traces off. A line is JSON with five fixed fields:

```json
{"ts":"2026-12-19T10:00Z","route":"listener","status":200,"bytes":1048576,"error":""}
```

| Field | Value |
|---|---|
| `ts` | The UTC time rounded down to the hour |
| `route` | `worker`, `listener`, `connect`, `admin`, `alarm`, `scheduled`, `socket` or `object` |
| `status` | An HTTP status, or 200 or 500 for an alarm |
| `bytes` | Bytes relayed, 0 where none apply |
| `error` | The `X-Culvert` value, an error class or an exception type name. Empty when none. A database error logs only the exception type name. |

A line never holds a path, query, token, token hash, listener address, user agent or range, and a test fails if a log call carries one. Cloudflare keeps its own aggregate analytics for the zone, which the relay does not control. What is and is not logged is promised in [privacy.md](privacy.md#logs).

## Recovering from data loss

| What is lost | What listeners and instances see | What to do |
|---|---|---|
| D1 `instances` row or table | Listeners of an affected instance get 404 until its next connect or daily check, at most a day. The object then writes the row back, with its overrides. | Nothing. Re-run the migrations if the table itself is gone. |
| D1 `bans` | Bans no longer apply. Each object clears its ban flag when it reconciles. | Set the bans again. |
| D1 `usage` or `relay_counters` | Metrics and health counts restart from zero | Nothing |
| D1 `relay_settings` | The runtime kill switch turns off. The var still applies. | Set the flag again if it was on. |
| A Durable Object's storage | Nothing. The instance registers again on its next connect, checked against D1. | Nothing |
| D1 row and object storage for one address | The next connect registers as new. Only a [tombstone](glossary.md#tombstone) survives. | Nothing |
| The instance's values, backup available | Feeds fail while the server is down, then resume on the same URLs | Restore the backup with the saved encryption key |
| The instance's values, no backup, or encryption key lost | Every remote feed fails. Old URLs answer 503, then 410 after expiry. | Enable Culvert again and re-add feeds from the remote OPML |
| Database restored from before a reset | The relay rejects the connection | Enable again and re-add feeds |
| The same backup on two machines | Feeds flap as each connect closes the other (repeated 4001) | Turn Culvert off on one |

The relay holds nothing a user needs back. Old URLs cannot be redirected to new ones, because without the secret nobody can prove they owned the old address. D1 has point-in-time restore, 7 days on the free plan, and a daily export is optional because nothing in D1 is irreplaceable.
