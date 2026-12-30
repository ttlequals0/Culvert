# Limitations

[< Docs index](README.md) | [Project README](../README.md)

## Contents

- [Scope](#scope)
- [Free-plan caps](#free-plan-caps)
- [Known gaps](#known-gaps)

## Scope

- The relay operator and Cloudflare can see relayed traffic in transit ([security.md](security.md#what-can-see-traffic)).
- The instance must be online. An offline instance returns 503 because the relay retains no feed copy. An app that does not send the heartbeat `ping` is not noticed when its machine sleeps: its listeners wait `RESPONSE_HEAD_TIMEOUT_S` and receive 504.
- Resetting the address, or changing the relay hostname, breaks every remote subscription.
- A subscription moved between local and remote must be re-added in the podcast app.
- Limits are best effort. An object evicted mid-stream loses that stream's counts, and a frame in flight can exceed the byte limit by one chunk.
- The relay serves only feeds, audio, artwork, transcripts, and chapters, with GET and HEAD. It has no accounts and no sign-up.

## Free-plan caps

As understood from Cloudflare's published limits. Verify them against the current limits before relying on them. They apply to the whole account, so exhausting one takes the relay down for everyone until the daily reset, and they are shared with every other Worker on the account, such as AdSieve. There is no bill.

| Cap | Free plan, per day |
|---|---|
| [Durable Object](glossary.md#durable-object) requests | 100,000. Incoming WebSocket frames bill 20 to 1. Each alarm counts as one. |
| Durable Object duration | 13,000 GB-s, billed at a flat 128 MB. About 28 hours of active relaying across all instances. |
| Durable Object storage rows written | 100,000. Each `put`, delete, and `setAlarm` is one row. |
| [D1](glossary.md#d1) rows written | 100,000 |
| D1 rows read | 5 million. Each [listener](glossary.md#listener) request reads two: the instance row and the [kill switch](glossary.md#kill-switch) row. |
| Worker requests | 100,000. Listener requests, connects and admin calls all count. |
| Cron triggers | 5 per account. Culvert uses one. |

- A connected, idle instance costs nothing when [hibernated](glossary.md#hibernation).
- A response with a body above 1 MiB, or of unknown length, costs two Durable Object requests instead of one.
- Workers do not limit response body size, but Culvert's daily byte limit and stream lifetime still apply. The 100 MB limit applies to request bodies only. A WebSocket message may be up to 32 MiB, and frames here are 256 KiB.
- Moving to a paid plan requires no code or URL change ([configuration.md](configuration.md#moving-to-a-paid-plan)).
- Cloudflare enforces its terms per account, and its large-file exemption is written around content hosted on Cloudflare, so passing audio through a Worker from an outside origin is not clearly covered ([design.md](design.md#access-and-hosting)).

## Known gaps

- A relay object remains where it was created ([how it works](how-it-works.md#relay-location)). A server moved to another continent retains its old placement, and the only way to move it is a reset, which changes every remote URL.
- There is no live socket count. The admin health route returns instances seen today.
- The kill switch does not close open sockets. Their requests are rejected at the Worker, and the sockets close when the instance disconnects.
- Clearing the `KILL_SWITCH` var requires a deploy. Clearing the runtime flag does not.
- Webhook delivery makes at most two attempts, with no subsequent retry, so a receiver that was down may lose that day's notice.
- Metrics and health counts lag by up to `FLUSH_INTERVAL_S` and are estimates. A 404, 410, or ban returned by the Worker is not counted.
- A ban has no reset time, yet its 429 includes the seconds to the next UTC midnight, so a banned instance retries once a day.
- A D1 error returns 503 with `Retry-After: 30`. MinusPod retries connect failures with backoff and honors a 503 retry delay. Listener-app behavior is not verified.
- Losing the D1 `bans` table lifts every ban.
- A redeploy and an evicted object end sockets without a close frame, so apps must reconnect on an abnormal close.
- Pocket Casts publishes no URL length limit and has a known problem with long private feed URLs. The example remote URLs are fewer than 255 characters; longer relay hostnames or episode IDs increase their length ([how it works](how-it-works.md#remote-urls)).
