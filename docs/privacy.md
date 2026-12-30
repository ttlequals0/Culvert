# Privacy and retention

[< Docs index](README.md) | [Project README](../README.md)

This page says what the relay can see, what it retains and for how long. The technical side is described in [security.md](security.md). The relay is deployed. This is how it is designed to behave. What is checked on the deployed runtime is described in [status.md](status.md).

## In short

1. The relay stores no content and caches nothing.
2. Its own logs contain no server or [listener](glossary.md#listener) identifiers. Cloudflare separately retains a sample of request details for the relay's address, which the operator can view.
3. It retains request and byte totals for each server, under a hash, to enforce limits. They are dropped after 30 days.
4. Relayed traffic is visible in transit to the relay operator and to Cloudflare. It is encrypted on both hops, but it is not encrypted end to end.

## What the relay can see

TLS ends at Cloudflare, so the Worker handles each request and response in the clear as it passes through. That includes the feed, the audio, the [feed key](glossary.md#feed-key) in the address, and the listener's IP address and user agent.

The relay passes the listener's IP address and user agent on to your server (MinusPod or Audicle). MinusPod uses them for rate limits, Download History, and its user agent blocklist. Audicle writes the address to its own access log. The relay itself stores and logs neither.

Show names are not in remote addresses: each slug is replaced by a hash made with a [show-name key](glossary.md#show-name-key) that never leaves your server. The relay still passes the feed itself, so it can see show names in the traffic.

## What the relay stores

For each server, in its own [Durable Object](glossary.md#durable-object):

- a hash of the address's token and a hash of the server's secret
- whether the address is banned or expired
- a salted hash of the address the server last connected from, and any limit overrides
- when the server was last connected, and counters for the current window

In a [D1](glossary.md#d1) database, for the admin routes and to verify that an address is registered:

| Table | What it holds |
|---|---|
| `usage` | token hash, day, request count, bytes relayed, active seconds, peak concurrent streams |
| `instances` | token hash, secret hash, registration day, last-connected day, a salted hash of the address the server registered from, a salted hash of the address it last connected from, any limit overrides, whether the address is banned, whether it has expired and the day it did |
| `bans` | a token hash or an IP hash, a reason, a date |

The IP hash is salted, and an IPv6 address is truncated to its /48 before hashing. A [tombstone](glossary.md#tombstone) is the record of an expired address.

D1 also holds a small table of totals for the whole relay. Examples are how many requests failed with each type of error on a day and how many operator notices were sent in an hour. None of it refers to a server.

## What the relay never stores

- the address token, the server's secret, and the slug key
- paths, slug hashes, query strings, and feed keys
- listener IP addresses and user agents
- show or episode identifiers
- audio or feed content

## The add page

The page at `/add` is the same for everyone and is not tied to a server. The feed address is placed in the URL fragment, which the browser never sends to the relay. The page's script removes the fragment from the history entry once it has read it. The Pocket Casts and AntennaPod buttons hand the address, which contains the feed key, to those services' websites, under their own privacy terms.

## Logs

The Worker configuration disables Cloudflare's per-request invocation logs and traces, and a test pins that setting in `wrangler.toml`. Its own log lines contain an hour-rounded timestamp, the type of route, the status, the byte count, and an error class. They never contain a path, a query string, a token, a token hash, a listener IP address, a user agent, or a range.

Cloudflare stores the method and URL of a request alongside each line that is logged while that request is handled, and no setting removes the path. To keep a listener's path out of that record, the Worker calls the instance's Durable Object at a fixed internal address and passes the path in a header, which Cloudflare does not store. For a large response, the Worker sends a second request that asks how the stream ended. That request goes to another fixed internal address and contains only a random identifier created for that response. The `redact_query_string` setting removes the query string. A request that the Worker rejects before it reaches the object is still stored with its path, for example a request for an unknown or banned address. The operator can view that record until the log expires. In the records checked on the official relay, Cloudflare had replaced the address token in the path with a placeholder.

Cloudflare retains its own analytics for the zone, which the project does not control. On the free plan, that includes a sample of requests from up to the last 31 days. A sampled request can show the listener's IP address, the user agent, and the path, which contains the address token and a slug hash. Cloudflare's documentation does not say whether the query string, which contains the feed key, is included, so treat it as visible there.

## Retention

| What | Retained for |
|---|---|
| Daily usage totals | 30 days |
| A server's registration | Until the server has not connected for 90 days |
| An expired address | A hash and a tombstone remain, so nobody else can claim the address. Its secret hash and network hashes are dropped. An operator can set a limit on how long tombstones are retained. |
| Bans | Until lifted |
| Cloudflare's sampled request details | Up to 31 days on the free plan, set by Cloudflare |

Someone running their own relay can change the periods ([environment-variables.md](environment-variables.md)).

## Your own server

The values that make up your address are created by your server (MinusPod or Audicle) and stored there, encrypted. Audicle's encrypted storage is in its next release. The relay holds only hashes to check them against. Disabling Culvert stops your server from connecting, and the relay's record of it expires automatically.

## Complaints

See [Acceptable use](acceptable-use.md).
