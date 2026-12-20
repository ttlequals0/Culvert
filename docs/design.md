# Culvert design

[< Docs index](README.md) | [Project README](../README.md)

Decisions and the reasons for them. How the relay behaves is in [how-it-works.md](how-it-works.md), and the wire format is in [contract/protocol.md](../contract/protocol.md). Checked against MinusPod 2.104.31 and AdSieve 0.7.1. The official relay hostname is `culvert.minuspod.app`.

Items marked **OPEN** are undecided. Items marked **VERIFY** are facts not yet confirmed by test.

## Contents

- [Goal and scope](#goal-and-scope)
- [Decisions](#decisions)
- [MinusPod changes](#minuspod-changes)
- [Access and hosting](#access-and-hosting)
- [Alternatives considered](#alternatives-considered)
- [Open items](#open-items)

## Goal and scope

Podcast apps that fetch feeds from their vendor's servers (Pocket Casts, Overcast, Castro) need a public feed URL. For a self-hosted MinusPod that means a tunnel, a reverse proxy or a port-forward, the main setup hurdle after Docker Compose. Culvert gives an instance with no inbound access a public feed address from one setting. Culvert is a simplicity feature: where two designs are otherwise equal, the one with less user friction wins.

It serves only what a podcast app fetches, GET and HEAD only. It gives no access to the MinusPod UI or API, serves nothing while the instance is offline, has no accounts, sign-up or payment, and does not hide traffic from the relay operator.

## Decisions

| Topic | Decision | Reason |
|---|---|---|
| Platform | Cloudflare Workers and [Durable Objects](glossary.md#durable-object), free plan to start, written in Python | Python keeps the relay maintainable alongside AdSieve. TypeScript is lighter per event, but the load test decides whether a fallback is needed. |
| Identity | Three separate values: [route token](glossary.md#route-token), [instance secret](glossary.md#instance-secret), [show-name key](glossary.md#show-name-key). The AdSieve ID is not reused. | Separate values let the secret rotate without changing URLs, and keep pattern submissions unlinkable from listening traffic. |
| [Trust on first use](glossary.md#trust-on-first-use) | The relay issues nothing. The first connect states a secret. | No sign-up, no accounts. |
| [Slug hash](glossary.md#slug-hash) key | A separate local key, not the token or the secret | The token is public, so show names could be guessed and confirmed. The secret would tie URLs to [rotation](glossary.md#rotation). |
| Route token | Independent of the secret | Deriving it from the secret would make rotation change every URL. |
| Hostname | One hostname, a path token | A subdomain per instance needs wildcard DNS and a paid certificate. |
| [D1](glossary.md#d1) as a second copy | Hashes and [tombstones](glossary.md#tombstone) mirrored, authority fixed per field | Either store can be lost without a takeover window. |
| Worker before object | The Worker reads D1 first | Waking an object for every well-formed token would let a scanner use up the account-wide 100,000 daily Durable Object requests. |
| Caching | The origin's `Cache-Control` passes through, and the relay never calls the Cache API | Forcing `no-store` would stop conditional requests, so every poll would pull the whole feed. A zone Cache Rule bypasses cache for the hostname. |
| Flow control | The protocol carries its own window and acks | Workers WebSockets give no backpressure signal. |
| Python rules | Audio bytes never become Python objects, and the [listener](glossary.md#listener) path and object import only the standard library | Every wake from [hibernation](glossary.md#hibernation) pays for top-level imports, and CPU is the free plan's tight budget. |
| Admin routes | FastAPI, imported only on an authorized admin request | Validation and a generated OpenAPI document as in AdSieve, at no cost to the listener path. |
| Limits | Per instance from the first release, best effort | A free-plan cap fails for the whole account at once. |
| Notifications | Counts and percentages only, hourly, signed like MinusPod's webhooks | The operator is told before a cap stops the relay for everyone, and a payload that names no instance is enough to act on. Naming an instance is what the admin routes are for. |
| Logs | Five fixed fields | Nothing identifies a server or listener outside the stores. |
| Strict [contract version](glossary.md#contract-version) | Same major, relay minor equal or newer | Easier to predict than a lenient rule, and the one AdSieve uses. |

Reference point for the Python choice: AdSieve's FastAPI Worker measures 10 to 159 ms of CPU per request against the free plan's 10 ms figure (AdSieve changelog, 0.7.1), and the free plan already tolerates it. Culvert's cost per frame is unknown until the load test.

Before the load test, the plan is to measure CPU per frame and wake latency. It passes when a full episode relays without the Worker being stopped for CPU, the first request after idle is fast enough that podcast apps do not time out, and a day of realistic use by one instance is a small share of the daily caps.

## MinusPod changes

The app side lives in the MinusPod repository, on a feature branch that merges at the end ([build-plan.md](build-plan.md)).

### Settings and client

- `culvert_enabled` (default off) and `culvert_server_url` (default the official relay, HTTPS only except localhost). The route token, instance secret and slug key are stored through the encrypted secret path, so API tokens cannot read them, and secret encryption must be set up to enable Culvert. They live in the settings table, so every backup holds them.
- The client is a new module with the `websockets` dependency. It runs only in the background leader, so there is one socket per install whatever the Gunicorn worker count. One reader thread owns the socket, and a pool of 8 worker threads (the stream cap) calls the Flask app in process and streams the response back as frames.
- Each call is flagged as a feed-listener request (`minuspod.feed_listener` in the WSGI environ), so the same allowlist as the feed-only port applies. The listener's IP is set directly on the in-process request, so no forwarded-header trust is involved. No extra port or bind configuration is needed. The client writes its own access line through `redact_feed_credentials`, and starts and stops on a settings change without a restart.

### Remote address alongside the local one

- A request through Culvert is served a feed with remote URLs, and a direct request is served as today. Enabling or disabling Culvert changes no local subscription and no slug, and `BASE_URL` is not involved. Moving a show between local and remote means re-adding it in the app, and the OPML export is the bulk path.
- The copy button becomes a dropdown, feed objects return both addresses, and OPML export can write either. The Recents feed has a fixed path that names no show, so it is not hashed, and the episodes inside use hashed slugs.
- gPodder and Audiobookshelf sync each choose which address to push, default local. Turning Culvert off leaves a remote target's addresses and shows a warning, because falling back to local would swap subscriptions on other devices twice for what may be a short pause.
- `serve_rss` caches one feed per show with the local address baked in. Culvert never touches that cache. A request through Culvert has its links rewritten in the copy being sent (the local address becomes the Culvert address and each slug becomes its hash), extending `_on_served_address` where `_personalize_rss_for_subscriber` already swaps a scoped key. Treating Culvert as a second address would make local and remote requests invalidate each other's cache. The rewrite is deterministic, so conditional requests still get a 304. If it ever costs too much, the fallback is a second cached copy per show. Measurements are in [status.md](status.md#measurements).

### Enable, disable, reset

- The label is "Culvert (feed relay)", marked Beta. Enabling shows one prompt: the address is public through the relay, the operator can see traffic in transit, the server must stay on, and feed keys turn on if off. On confirm MinusPod generates the three values and connects. States: connected, reconnecting, offline, limited, plus the last error.
- Disable closes the socket and keeps the values, so remote URLs answer 503 while off and work again unchanged. Reset address creates new values and URLs, behind a warning. Changing the relay server is a reset, so nothing registered with one relay is ever presented to another.
- MinusPod never regenerates values silently. It shows a specific state and waits: address lost, secret rejected, address in use by another instance, relay version not supported. Culvert is unavailable in demo mode.

### Authenticated feeds

Culvert requires the global Authenticated feeds setting. It is on by default for new installs and unchanged by an upgrade, turned on when Culvert is enabled on an install with keys off (local URLs change once, and the prompt says so), and cannot be turned off while Culvert is on. A request through Culvert without a valid key is refused before any processing, whatever the public processing setting is.

### First-run setup

A "Feed access" step offers Culvert relay, My own address (a reverse proxy or tunnel) and Local network only (apps that fetch on the device). Choosing Culvert shows a short disclosure first. All can be changed later in Settings.

### macOS app

MinusPod's macOS app (released in 2.104.30) is not sandboxed, runs one Gunicorn worker, has the user save the encryption key and opens at login, and a dependency in `requirements.txt` is bundled and signed. What Culvert adds:

- The launcher keeps the Mac from idle-sleeping while Culvert is on (a menu item turns it off), because a sleeping Mac answers 503. A closed lid still sleeps.
- It tells the server to reconnect on wake and on a network change, shows the Culvert state in the menu bar, and the client closes its socket as soon as shutdown starts, inside the launcher's 15 second quit watchdog.
- The Mac setup offers Culvert (suggested) and Local network only. With "Allow Other Devices on My Network" off the server listens on `127.0.0.1` only and Culvert still works, because relayed requests are handled in process.
- An app too old for a relay's major version pauses Culvert, and MinusPod's update check tells the user.
- **VERIFY**: the bundled Python trusts the relay's certificate. The client builds its TLS context from `certifi`, and the Mac smoke test opens a TLS connection to prove it.

The Mac's local address is its `.local` name, or its IPv4 address when it has no name. `.local` survives an IP change but resolves by multicast, which some Android versions and Wi-Fi networks block, and an IP resolves everywhere but changes with DHCP. MinusPod 2.104.31 mirrors the request's own address (`served_base_url()`, `_on_served_address()`) and adds "Add to My Phone", a QR code opening a `/pair/<token>` page that picks the name if it resolves on the phone and the IP otherwise. A phone subscribed by IP still breaks when the IP changes, so MinusPod notifies the user. The remote address does not change at all.

### Docs

MinusPod gets `docs/culvert.md` and updates to its security, feeds, environment variable, installation, feature index and limitations pages. Default-on feed keys get their own release-notes line.

## Access and hosting

- The official relay is open to anyone with no sign-up, and limits are tightened only if usage requires it. Anyone can deploy their own relay and point MinusPod at it.
- The relay is a conduit: it stores no content, and relayed traffic passes through the operator's Cloudflare account.
- Cloudflare enforces its terms per account, so a complaint against a relay can affect everything else on the account. Its terms exempt its Developer Platform from the large-file restriction on its CDN, but that exemption is written around content hosted on Cloudflare, and passing audio through a Worker from an outside origin is not clearly covered. Anyone running a relay should weigh both.
- The relay is built on the current Cloudflare account. The whole `minuspod.app` zone moves to another account later, so the hostname and every feed URL stay the same. Culvert still shares a zone with the docs, demo and AdSieve.
- Complaints follow AdSieve's takedown flow ([acceptable-use.md](acceptable-use.md)). The relay stores no content and sees only hashed slugs, so banning the instance is its only action.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Per-instance certificates with a relay that forwards TLS unopened, as Plex Relay does | The operator could not see traffic, but it needs a server instead of Workers, paid bandwidth, a certificate per instance and certificate handling in MinusPod. Workers cannot pass TLS through. |
| A Cloudflare Tunnel per user with Workers VPC | Needs a `cloudflared` sidecar, and the bindings are declared one per host and port, which does not fit users who come and go. |
| Documenting a user-run tunnel or Tailscale Funnel only | Still works and stays documented as "My own address". Culvert exists for users who will not set one up. |
| A loopback port for relayed requests | An always-bound extra port could collide on host networking and stop MinusPod from starting. |
| Culvert replacing the instance's feed address | Every existing subscription would break when it was switched on or off. |
| Requiring feed keys on the Culvert path only | Two rules to explain. The global setting, on by default for new installs, gives one. |
| A second cached feed per show for Culvert | Doubles feed storage and must be kept in sync. Kept as the fallback for the serve-time rewrite. |
| Keeping a feed copy on the relay for offline instances | Breaks the rule that the relay stores nothing. |
| A preview flag on the MinusPod client | Not worth the extra switch. A feature branch does the same job. |

## Open items

- **OPEN**: default values for the daily thresholds and the registration limit. The shipped values (2000 requests and 2 GiB per instance per day, 5 registrations per network per day) are provisional and are set after the load test.
- **VERIFY** on the deployed relay: [status.md](status.md#not-verified-on-the-deployed-runtime) lists each.
