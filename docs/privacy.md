# Privacy and retention

What the relay keeps about people with no account, for how long, and what it can see. The reasons are in [design.md](design.md).

Culvert is not deployed yet. This page describes how the service is designed to behave, and it is checked against the code as the code is written.

## In short

1. The relay stores no content and caches nothing.
2. Its logs carry no server or listener identifiers.
3. It keeps request and byte totals for each server, under a hash, to enforce limits. They are dropped after 30 days.
4. Relayed traffic is visible in transit to the relay operator and to Cloudflare. It is encrypted on both hops, but it is not encrypted end to end.

## What the relay can see

TLS ends at Cloudflare, so the Worker handles each request and response in the clear as it passes through. That includes the feed, the audio, the feed key in the address, and the listener's IP address and user agent.

The relay passes the listener's IP address and user agent on to your MinusPod server, which uses them for rate limits, Download History and its user agent blocklist. The relay itself stores and logs neither.

Show names are not in remote addresses. Each show's slug is replaced by a hash made with a key that never leaves your server. The relay still passes the feed itself, so this keeps show names out of addresses and anything that records addresses, not out of the traffic.

## What the relay stores

For each server, in its own Durable Object:

- a hash of the address's token and a hash of the server's secret
- whether the address is banned or expired
- counters for the current window

In a D1 database, for the admin routes:

| Table | What it holds |
|---|---|
| `usage` | token hash, day, request count, bytes relayed, active seconds, peak concurrent streams |
| `instances` | token hash, secret hash, registration day, last-connected day, a salted hash of the address the server last connected from, any limit overrides, whether the address has expired |
| `bans` | a token hash or an IP hash, a reason, a date |

The IP hash is salted, and an IPv6 address is cut to its /48 before hashing.

## What the relay never stores

The address token, the server's secret, the slug key, paths, slug hashes, query strings, feed keys, listener IP addresses, user agents, show or episode identifiers, and any audio or feed content.

## Logs

The Worker turns Cloudflare's per-request invocation logs and traces off. Its own log lines hold an hour-rounded timestamp, the kind of route, the status, the byte count and an error class. They never hold a path, a query string, a token, a token hash, a listener IP address, a user agent or a range.

Cloudflare keeps its own aggregate analytics for the zone, which the project does not control.

## Retention

| What | Kept for |
|---|---|
| Daily usage totals | 30 days |
| A server's registration | Until the server has not connected for 90 days |
| An expired address | A hash stays, so the address cannot be claimed by someone else |
| Bans | Until lifted |

Someone running their own relay can change the periods.

## Your own server

The values that make up your address are created by your MinusPod server and stored there, encrypted. The relay holds only hashes to check them against. Turning Culvert off stops your server from connecting, and the relay's record of it expires on its own.

## Complaints

See [Acceptable use](acceptable-use.md).

[Back to the README](../README.md)
