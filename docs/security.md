# Security

[< Docs index](README.md) | [Project README](../README.md)

The trust model, what the relay and Cloudflare can see, and how secrets and stores are protected. What is stored and for how long is promised in [privacy.md](privacy.md).

## Contents

- [Trust model](#trust-model)
- [What can see traffic](#what-can-see-traffic)
- [Secrets and hashes](#secrets-and-hashes)
- [Add page](#add-page)
- [Stores and which one wins](#stores-and-which-one-wins)
- [Hardening](#hardening)
- [Rules the code keeps](#rules-the-code-keeps)

## Trust model

- Whoever holds the [route token](glossary.md#route-token) can fetch feeds, so a remote URL is for the person who runs the server. A [feed key](glossary.md#feed-key) is still required, and a request without a valid key is rejected by MinusPod before any processing starts.
- The relay serves only what a podcast app fetches, with GET and HEAD. It gives no access to the MinusPod or Audicle web UI or API.
- The first authenticated connect for a token wins ([registration](how-it-works.md#registration)). Only the holder of the [instance secret](glossary.md#instance-secret) can reconnect, and an expired address is [tombstoned](glossary.md#tombstone) so an old feed URL cannot be claimed.
- Limits are best effort: a new address is free to register, with the network hash as the backstop.

## What can see traffic

Culvert does not hide traffic from the relay operator. TLS terminates at Cloudflare, so the operator and Cloudflare can see relayed traffic in transit. That includes the feed, audio, the feed key in the address, and the [listener](glossary.md#listener)'s IP address and user agent. It is encrypted on both hops and not end to end.

The relay passes the listener's IP and user agent to your server (MinusPod or Audicle). MinusPod uses them for feed rate limits, Download History, and its user agent blocklist. Audicle writes the address to its own access log. The relay stores and logs neither. The show-name hash keeps show names out of URLs, URL logs, and vendor URL lists. The relay still passes the RSS, so it can see the show in transit.

## Secrets and hashes

- Only `sha256` hashes of the route token and instance secret are stored. A network is stored only as an HMAC under `IP_HASH_SECRET`, with an IPv6 address truncated to its /48 (the AdSieve rule). The AdSieve instance ID is not reused.
- The [show-name key](glossary.md#show-name-key) never leaves the app. The route token is not used as a key, because it is public and show names could be guessed and confirmed.
- MinusPod and Audicle both keep all three values encrypted in their own databases, so a database backup holds them. MinusPod keeps them in its settings table. Audicle uses AES-256-GCM with a key from `AUDICLE_MASTER_PASSPHRASE` or a key file generated on a fresh install, and Culvert cannot be enabled there without that key. Audicle's encryption is in its next release. Restoring with the saved key brings back the same URLs.
- Worker secrets are never part of settings, so a settings value cannot leak one. `ADMIN_TOKEN` and `IP_HASH_SECRET` fewer than 32 characters count as unset ([environment-variables.md](environment-variables.md#secrets)).
- The admin token and signatures are compared in constant time.
- The deploy token acts on one zone, but it can list the names of every zone on the account. Keep it in the `production` environment only.

## Add page

The script on `/add` handles the full feed address, including the feed key, in the browser. It accepts only an `https` address on the same relay host with a `/r/<token>/` path, and displays no buttons for anything else. After a valid read, it removes the fragment from the address bar and the history entry. A strict Content-Security-Policy lets only the page's own script and style run, and the page makes no network request. The Pocket Casts and AntennaPod buttons hand the address to those services' websites.

## Stores and which one wins

| Store | Wins for |
|---|---|
| [Durable Object](glossary.md#durable-object) storage, one per instance | The secret hash and the registration day |
| [D1](glossary.md#d1) `instances` | Bans and overrides set by an operator. The Worker reads it on every listener request. |
| D1 `bans` | Bans |
| D1 `relay_settings` | The runtime [kill switch](glossary.md#kill-switch) |
| D1 `usage`, `relay_counters` | Nothing. Reporting only. |

A tombstone in either store wins over its absence in the other because it only makes the relay stricter. What is lost with each store is described in [operations.md](operations.md#recovering-from-data-loss).

## Hardening

- Every listener response includes `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`. All instances share one origin, and none may serve markup or script there. An origin cannot send either.
- Plain `http` receives 301 from the zone with Always Use HTTPS enabled, and 308 from the Worker as the backstop. The relay's own responses include `Cache-Control: no-store`.
- `wrangler.toml` disables invocation logs and traces, which can store headers and client addresses. On the official relay, the deployed settings were confirmed via Cloudflare's API ([status](status.md#checked-on-the-deployed-relay)).
- The webhook sender does not follow redirects. Ban reasons cannot contain an address or a long hex value, and the ban route never echoes its input.
- No exception leaves the Worker or an object: it is logged by class name, and the response is 500.
- The listener modules, the socket handler, and the Durable Object import only the standard library. The entry module imports FastAPI at load, which puts it in the deploy-time snapshot, and the admin app runs only after an admin request is authorized.

## Rules the code keeps

What is never stored or logged is in [privacy.md](privacy.md#what-the-relay-never-stores). No D1 write happens on a listener request path. Registration, rotation, and admin requests may write D1. Tests fail if a forbidden field is logged, if the Workers Cache API is called, or if the listener path imports FastAPI.
