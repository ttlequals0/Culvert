# Troubleshooting

[< Docs index](README.md) | [Project README](../README.md)

By symptom. `X-Culvert` is the response header the relay sets on its own responses. The origin's responses pass through without it. The statuses are specified in [protocol.md](../contract/protocol.md).

## Contents

- [What a listener sees](#what-a-listener-sees)
- [What an instance sees on connect](#what-an-instance-sees-on-connect)
- [Close codes and stream cancels](#close-codes-and-stream-cancels)
- [Operator symptoms](#operator-symptoms)

## What a listener sees

| Status | `X-Culvert` | Cause | What to do |
|---|---|---|---|
| 400 | none | The serialized request exceeds 65536 bytes. | Shorten the path, query, or forwarded headers. |
| 404 | `unknown_token` | The token has no [D1](glossary.md#d1) row: never registered, or the row was lost. | For a lost row, wait for the instance's next connect or daily check. |
| 404 | none | The path is not `/r/<64 hex>/<more>`, or the origin answered 404 and the relay passed it through. | Check the address. |
| 405 | none | A method other than GET or HEAD. | None. |
| 410 | `expired` | The address is tombstoned after idle expiry or an operator action. | The owner resets the address in MinusPod. |
| 429 | `limited` | The instance is banned, over a daily limit, at its stream cap, or the [kill switch](glossary.md#kill-switch) is enabled. | Read `Retry-After`: 5 seconds is the stream cap, `KILL_SWITCH_RETRY_S` (900 by default) is the kill switch; otherwise, it is the time to the next UTC midnight. Check `GET /admin/v1/instances/<token-hash>`. |
| 502 | `origin_error` | The app sent an `err` before its `res`, a `res` with a status outside 200 to 599, or could not produce a response. | Check the MinusPod log and load. |
| 503 | `offline` | The instance is registered but has no socket, its socket dropped or was replaced before `res`, or its socket was silent for more than `HEARTBEAT_STALE_AFTER_S`. `Retry-After: 300`. | Check that MinusPod is running and online. |
| 503 | none | The origin's own 503, for example an episode still processing, with the origin's `Retry-After`. | Wait. It is MinusPod, not the relay. |
| 503 | none | The Worker could not read the token row in D1. `Retry-After: 30`. The log line has route `listener` and the exception type name in `error`. | Check Cloudflare's status for D1. |
| 504 | `timeout` | No `res` within `RESPONSE_HEAD_TIMEOUT_S`. An app that does not send the heartbeat `ping` can also cause it: the relay cannot tell that its socket is dead. | Check MinusPod load, and that the app is a version that sends the heartbeat. |
| 301 | none | A plain `http` request, returned by the zone's Always Use HTTPS before the Worker. The Worker's own 308 is the backstop when the setting is disabled. | Use the `https` address. |
| 308 | none | A plain `http` request that reached the Worker in production. | Use the `https` address. |
| 500 | none | An unexpected failure, logged by exception class name. | Check the Worker logs. |

A socket that drops mid-stream aborts the response, and the podcast app resumes with `Range`.

## What an instance sees on connect

Statuses are in [protocol.md](../contract/protocol.md#connect). Causes:

- 400: a header is missing, the token or secret is not 64 lowercase hex characters, or the request is not a WebSocket upgrade.
- 401 `secret_rejected`: the secret does not match the registered hash, often after a restored database backup.
- 410 `expired`: the address is tombstoned. 426 `protocol`: the relay does not support the protocol number sent.
- 429 `limited`: banned, over a daily limit, the registration limit for its network, or the kill switch. `Retry-After` is the seconds to the next UTC midnight, or `KILL_SWITCH_RETRY_S` for the kill switch.
- 503: a first registration with no usable `IP_HASH_SECRET` or an unparseable connecting address outside development (`Retry-After: 300`), or when D1 fails (`Retry-After: 30`, log route `connect` with the exception type name).

## Close codes and stream cancels

| Code or class | Meaning | Cause and action |
|---|---|---|
| 4001 | Replaced by a newer connection | Repeated 4001 means the same backup runs on two machines. Disable Culvert on one. |
| 4002 | Banned or over a limit | See the 429 row above. |
| 4003 | Protocol error | The app sent a bad frame, a text frame over `TEXT_FRAME_BYTES`, or more than `WASTED_FRAMES_PER_HOUR` [wasted frames](glossary.md#wasted-frame). |
| 4004 | The address expired while open | An operator tombstoned it. A connect now receives 410. |
| 4005 | The app stopped sending the heartbeat `ping` | The machine slept or lost its network. The app reconnects automatically. |
| 1011 | The relay failed while accepting the connection | The app reconnects with backoff. |
| `stalled` | Stream canceled | The [listener](glossary.md#listener) drained below `MIN_DRAIN_BYTES` in a `STALL_TIMEOUT_S` window while bytes waited. |
| `idle` | Stream canceled | The app sent nothing for `STALL_TIMEOUT_S` with nothing waiting, including a bodyless response it never ended with `end`. |
| `lifetime` | Stream canceled | The stream is older than `STREAM_MAX_SECONDS`. |

`stalled`, `idle`, and `lifetime` appear as error classes in the logs and in `errorsToday`. Code meanings are in [protocol.md](../contract/protocol.md#close-codes).

## Operator symptoms

| Symptom | Likely cause | What to do |
|---|---|---|
| Admin routes return 404 | `ADMIN_TOKEN` is unset or fewer than 32 characters, or the path is not under `/admin/v1/` | Set the secret. |
| Admin routes return 401 | Incorrect or missing bearer token | Use the current token. |
| Admin response 422 | `invalid_request`, `invalid_reason`, or `no_token_in_url`. The body is not echoed. | Fix the JSON, reason, or address. |
| New instances cannot register, 503 | `IP_HASH_SECRET` is missing or short | Set it. |
| New instances receive 429 | The network is at `REGISTRATIONS_PER_IP_DAY`, or banned | Increase the var or lift the ban. |
| Metrics display zeros after traffic | Usage reaches D1 only on a flush | Wait up to `FLUSH_INTERVAL_S`. |
| No webhook arrives | No `WEBHOOK_URL`, the cap level was sent today, the hourly cap was hit, or the receiver was down | Check the secrets and the receiver. A skipped event is not retried. |
| The relay hostname does not resolve right after the first deploy | A machine that looked the name up earlier may hold a cached "no such host" response for a few minutes | Wait, or try from another machine or resolver. |
| Deploy fails at the lock check | The synced Worker packages differ from the tested ones | Read the listed packages and re-run the workflow. |
| Deploy fails at the health check | The new Worker is unhealthy or returns another version | The job rolls back. Check `__version__` and the settings. |
| Deploy re-run fails at the artifact download | The `worker-lock` artifact expired after 7 days | Push a new commit to `main`. |
| Everything returns 429 | The kill switch is enabled | Clear the flag with `PUT /admin/v1/limits/kill-switch`. If `killSwitchVar` is true, set `KILL_SWITCH = false` and deploy. |
| Listeners receive 503 with `Retry-After: 30` and logs show an exception type | D1 is failing | Check Cloudflare's status for D1. No deploy needed. |
| Every request fails, `/v1/health` included | `CHUNK_BYTES` or `ACK_EVERY_BYTES` exceeds `WINDOW_BYTES` | Fix the var and deploy, or roll back. |
| No network for a ban (409 `no_network_recorded`) | The instance has no recorded network | Ban it by token hash. |
