# Culvert design

[< Docs index](README.md) | [Project README](../README.md)

Decisions and the reasons for them. How the relay behaves is described in [how-it-works.md](how-it-works.md), and the wire format is described in [contract/protocol.md](../contract/protocol.md). MinusPod integration was checked against the 2.105.2 checkout; AdSieve 0.7.1 was the original design reference. The official relay hostname is `culvert.minuspod.app`.

Items marked **OPEN** are undecided. Items marked **VERIFY** are facts not yet confirmed by test.

## Contents

- [Goal and scope](#goal-and-scope)
- [Decisions](#decisions)
- [MinusPod changes](#minuspod-changes)
- [Access and hosting](#access-and-hosting)
- [Alternatives considered](#alternatives-considered)
- [Open items](#open-items)

## Goal and scope

Podcast apps that fetch feeds from their vendor's servers (Pocket Casts, Overcast, Castro) require a public feed URL. For a self-hosted MinusPod, that means a tunnel, a reverse proxy, or a port forward, the main setup hurdle after Docker Compose. Culvert gives an instance without inbound access a public feed address from one setting. Culvert is a simplicity feature: where two designs are otherwise equal, the one with less user friction takes precedence.

It serves only what a podcast app fetches, over GET and HEAD. It gives no access to the MinusPod UI or API, serves nothing while the instance is offline, has no accounts, sign-up, or payment, and does not hide traffic from the relay operator.

## Decisions

| Topic | Decision | Reason |
|---|---|---|
| Platform | Cloudflare Workers and [Durable Objects](glossary.md#durable-object), free plan to start, written in Python | Python keeps the relay maintainable alongside AdSieve. TypeScript is lighter per event, but the load test determines whether a fallback is needed. |
| Identity | Three separate values: [route token](glossary.md#route-token), [instance secret](glossary.md#instance-secret), [show-name key](glossary.md#show-name-key). The AdSieve ID is not reused. | Separate values let the secret rotate without changing URLs and avoid sharing an identifier with AdSieve. |
| [Trust on first use](glossary.md#trust-on-first-use) | The relay issues nothing. The first connect states a secret. | No sign-up, no accounts. |
| [Slug hash](glossary.md#slug-hash) key | A separate local key, not the token or the secret | The token is public, so show names could be guessed and confirmed. The secret would tie URLs to [rotation](glossary.md#rotation). |
| Route token | Independent of the secret | Deriving it from the secret would make rotation change every URL. |
| Hostname | One hostname, a path token | A subdomain per instance requires wildcard DNS and a paid certificate. |
| [D1](glossary.md#d1) as a second copy | Hashes and [tombstones](glossary.md#tombstone) mirrored, authority fixed per field | Either store can be lost without a takeover window. |
| Worker before object | The Worker reads D1 first | Waking an object for every well-formed token would let a scanner use up the account-wide 100,000 daily Durable Object requests. |
| Caching | The origin's `Cache-Control` passes through, and the relay never calls the Cache API | Keeping the origin's cache policy lets podcast apps retain feeds and use conditional requests. A zone Cache Rule bypasses cache for the hostname. |
| Flow control | The protocol includes its own window and acks | Workers WebSockets give no backpressure signal. |
| Python rules | Audio bytes never become Python objects, and the [listener](glossary.md#listener) and object logic use only the standard library | Keep relay processing lightweight. The entry module also loads the runtime and admin app into the deployment snapshot. |
| Admin routes | FastAPI, imported at the top of the entry module, so the deploy-time snapshot contains it | Validation and a generated OpenAPI document as in AdSieve. A lazy import was charged to the first admin request's CPU and failed on the free plan. |
| Limits | Per instance from the first release, best effort | A free-plan cap fails for the entire account at once. |
| Notifications | Counts and percentages only, hourly, signed like MinusPod's webhooks | The operator is told before a cap stops the relay for everyone, and a payload that names no instance is enough to act on. |
| Logs | Five fixed fields | Nothing identifies a server or listener outside the stores. |
| Relay location | No location hint and no jurisdiction. The object is created near the first connection ([how it works](how-it-works.md#relay-location)). An `eu` jurisdiction is possible if users ask for data residency. | Cloudflare's default puts the object near the user's server, with nothing to maintain. |
| Strict [contract version](glossary.md#contract-version) | Same major, relay minor equal or newer | Easier to predict than a lenient rule, and the one AdSieve uses. |

### Slow listeners and large bodies

Decision: The Worker holds a slow listener's connection for large and unknown-length bodies.

Why: The Durable Object cannot hibernate when a request to it is open. A listener that stops reading keeps the object's response body open, and the object cannot close the body from its side. A Worker has no duration billing, so the Worker holds the listener's connection, and the object's request ends as soon as the relay's accounting says the stream is over.

How: A response is watched if it has a body and either no numeric `Content-Length` or one above `WATCH_MIN_BYTES` (1 MiB). For a watched response, the object adds an internal header that contains an opaque random identity. The Worker removes that header and pipes the object's body into a second stream. If the length is known, that stream is a fixed-length stream, so `Content-Length` is preserved. The Worker also sends one more request to the object at a fixed internal address with the identity in a header. The object answers that request when the stream ends. An empty answer means a normal end. Any other answer is the error class (`stalled`, `idle`, `lifetime`, `socket_closed`, or `listener_gone`), and the Worker aborts the pipe with that class as the reason. The object answers immediately for an identity that it does not know. For a stream that has already ended, it returns the recorded ending: the error class of a failed ending, which it retains for the 256 most recent failed streams, or an empty answer. The identity is not derived from the path, the token, or any listener value, and it is never logged.

Cost: A watched stream costs one extra Durable Object request. HEAD, 304, bodiless, and small-sized responses are unchanged. The object sends the `Content-Encoding` of a compressed body to the Worker in an internal header so that the runtime does not decode the body. The Worker restores the header on the response to the listener.

Reference point for the Python choice: AdSieve's FastAPI Worker measures 10 to 159 ms of CPU per request against the free plan's 10 ms figure (AdSieve changelog, 0.7.1), and the free plan already tolerates it. Culvert's cost per frame is unknown until the load test.

Before the load test, the plan is to measure wake latency. It passes when a full episode relays without the Worker being stopped for CPU, the first request after idle is fast enough that podcast apps do not time out, and a day of realistic use by one instance is a small share of the daily caps.

## MinusPod changes

The app side is included in MinusPod `main`, marked Beta ([build-plan.md](build-plan.md)). The decisions that shape the relay:

- Settings `culvert_enabled` (default off) and `culvert_server_url` (default the official relay, HTTPS only except localhost). The three identity values sit in the encrypted secret path, so API tokens cannot read them, and secret encryption must be set up first. Every backup contains them.
- The client runs only in the background leader, so there is one socket per install. One reader thread owns the socket and 8 worker threads (the stream cap) call the Flask app in process, flagged as feed-listener requests, so the feed-only port's allowlist applies. The listener's IP is set directly on the in-process request, so no forwarded-header trust is involved, and no extra port is needed.
- A request that arrives via Culvert receives feed documents whose links use the remote address. A direct request receives local links, as before. Existing subscriptions retain their address unless enabling Culvert also enables Authenticated feeds. Moving a show between local and remote means re-adding it (OPML is the bulk path). gPodder and Audiobookshelf sync each choose which address to push, default local, and turning Culvert off leaves a remote target's addresses and warns, because falling back would swap subscriptions on other devices twice.
- The cached feed retains the local address and is never rewritten. A request through Culvert has its links rewritten in the copy sent (address and slug hash), extending `_on_served_address` because a second address in the cache would make local and remote requests invalidate each other. The rewrite is deterministic, so conditional requests still receive a 304. The fallback is a second cached copy ([measurements](status.md#measurements)).
- Enabling displays a single prompt, then generates the values and connects. Disabling retains the values. Resetting and changing the relay server create new values and URLs behind a warning, so nothing registered with one relay is presented to another. MinusPod never regenerates values silently: it displays address lost, secret rejected, address in use by another instance or relay version not supported, and waits.
- Authenticated feeds are required while Culvert is enabled: default for new installs, turned on at enable (local URLs change once, and the prompt explains this), not switchable off. A request without a valid key is rejected before any processing.
- The macOS launcher keeps the Mac awake while Culvert is enabled, reconnects on wake and a network change, and closes the socket as soon as shutdown starts, within its 15-second quit watchdog. **VERIFY**: the bundled Python trusts the relay's certificate, with a TLS context that uses `certifi`.
- A Mac's `.local` name resolves by multicast, which some networks and Android versions block, and its IP changes with DHCP. MinusPod 2.104.31 serves a feed on the address the request came in on and adds "Add to My Phone", a QR code for a `/pair/<token>` page that picks the name if it resolves on the phone and the IP otherwise. The remote address never changes.

## Access and hosting

- The official relay is open to anyone without sign-up, and limits are tightened only if usage requires it. Anyone can deploy their own relay and point MinusPod at it.
- The relay is a conduit: relayed traffic passes through the operator's Cloudflare account.
- Cloudflare enforces its terms per account, so a complaint against a relay can affect everything else on the account. Its terms exempt its Developer Platform from the large-file restriction on its CDN, but that exemption is written around content hosted on Cloudflare, and passing audio through a Worker from an outside origin is not clearly covered. Anyone running a relay should weigh both.
- The relay is built on the current Cloudflare account. The entire `minuspod.app` zone moves to another account later, so the hostname and every feed URL remain the same. Culvert still shares a zone with the docs, demo, and AdSieve.
- Complaints follow AdSieve's takedown flow ([acceptable-use.md](acceptable-use.md)). The relay stores no content, so it can stop relaying an instance but cannot delete its content.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Per-instance certificates with a relay that forwards TLS unopened, as Plex Relay does | The operator could not see traffic, but it requires a server rather than Workers, paid bandwidth, a certificate per instance, and certificate handling in MinusPod. Workers cannot pass TLS through. |
| A Cloudflare Tunnel per user with Workers VPC | Requires a `cloudflared` sidecar, and the bindings are declared one per host and port, which does not fit users who come and go. |
| Documenting a user-run tunnel or Tailscale Funnel only | Still works and remains documented as "My own address". Culvert exists for users who will not set one up. |
| A loopback port for relayed requests | An always-bound extra port could collide on host networking and stop MinusPod from starting. |
| Culvert replacing the instance's feed address | Every existing subscription would break when it was switched on or off. |
| Requiring feed keys on the Culvert path only | Two rules to explain. The global setting, on by default for new installs, gives one. |
| A second cached feed per show for Culvert | Doubles feed storage and must be kept in sync. Kept as the fallback for the serve-time rewrite. |
| Keeping a feed copy on the relay for offline instances | Breaks the rule that the relay stores nothing. |
| A preview flag on the MinusPod client | Not worth the extra switch. A feature branch does the same job. |

## Open items

- **OPEN**: default values for the daily thresholds and the registration limit. The shipped values (10000 requests and 5 GiB per instance per day, 5 registrations per network per day) are provisional and are set after the load test. The daily limits were raised from 2000 requests and 2 GiB after the first days of real use.
- **VERIFY** on the deployed relay: [status.md](status.md#not-verified-on-the-deployed-runtime) lists each.
