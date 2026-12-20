# Glossary

[< Docs index](README.md) | [Project README](../README.md)

Terms the relay docs use, in plain words, each linked to the docs that cover it.

## Contents

- [A](#a)
- [C](#c)
- [D](#d)
- [E](#e)
- [F](#f)
- [H](#h)
- [I](#i)
- [K](#k)
- [L](#l)
- [N](#n)
- [R](#r)
- [S](#s)
- [T](#t)
- [W](#w)
- [X](#x)

## A

**<a id="ack"></a>Ack** - A relay-to-app frame saying how many bytes drained to the listener since the last `ack`. It opens room in the [window](#window). [Flow control](how-it-works.md#streams-and-flow-control), [protocol](../contract/protocol.md#ack)

**<a id="alarm"></a>Alarm** - The one timer a Durable Object has. It runs four jobs: usage flush, daily check, idle expiry and tombstone purge. [The alarm](how-it-works.md#the-alarm)

**<a id="app"></a>App** - The MinusPod instance's relay client, the other end of the socket. The protocol calls the instance side the app and the Culvert side the relay. [Protocol](../contract/protocol.md)


## C

**<a id="chunk"></a>Chunk** - The payload of one binary frame, at most `CHUNK_BYTES` (256 KiB by default). [Environment variables](environment-variables.md#vars)

**<a id="close-codes"></a>Close codes** - WebSocket close codes the relay sends: 1011 (failed while accepting), 4001 (replaced), 4002 (banned or over a limit), 4003 (protocol error), 4004 (address expired). It never sends 1001. [Protocol](../contract/protocol.md#close-codes), [Troubleshooting](troubleshooting.md#close-codes-and-stream-cancels)

**<a id="contract-version"></a>Contract version** - The semantic version of the wire protocol and HTTP routes MinusPod calls, reported at `/v1/contract` and in `ready`. It is separate from the server version. [Releasing](releasing.md#versions)


## D

**<a id="d1"></a>D1** - Cloudflare's SQLite database. It holds the instance registry the Worker reads on every listener request, and bans, usage and counters. [Stored data](how-it-works.md#stored-data)

**<a id="drain"></a>Drain** - Bytes written to the listener's response. The relay acknowledges bytes as they drain. [Flow control](how-it-works.md#streams-and-flow-control)


**<a id="durable-object"></a>Durable Object** - The per-instance object that holds the socket, counters and limits, named by the hash of the route token. [Request path](how-it-works.md#request-path)

## E

**<a id="epoch"></a>Epoch** - A counter the object bumps on each accepted connect and stores on the socket, so frames and streams of a replaced socket are ignored. [Registration](how-it-works.md#registration)


## F

**<a id="feed-key"></a>Feed key** - The `?key=` value in a feed URL that MinusPod checks. The relay passes it on and never stores or logs it. [Security](security.md#trust-model)

## H

**<a id="hibernation"></a>Hibernation** - The state of a Durable Object with an open socket and no work. It costs nothing, and a control-frame ping does not end it. [Wake and sleep](how-it-works.md#wake-and-sleep)


## I

**<a id="idle"></a>Idle** - Two meanings. An instance is idle when it has not connected for `IDLE_EXPIRY_DAYS`, and a stream is idle when the app sends nothing for `STALL_TIMEOUT_S` with nothing waiting for the listener. [Expiry](how-it-works.md#expiry), [Streams](how-it-works.md#streams-and-flow-control)

**<a id="instance"></a>Instance** - One MinusPod installation, identified to the relay by its route token and served by one Durable Object. [Identity](how-it-works.md#identity)

**<a id="instance-secret"></a>Instance secret** - A private 64-character hex value an instance sends on connect to prove it owns its route token. The relay stores only its hash. [Identity](how-it-works.md#identity)


## K

**<a id="kill-switch"></a>Kill switch** - A relay-wide stop. While the `KILL_SWITCH` var or the runtime flag is on, every listener request and connect answers 429. [Operations](operations.md#kill-switch)


## L

**<a id="lifetime"></a>Lifetime** - The longest a stream may live, `STREAM_MAX_SECONDS` (6 hours). An older stream is cancelled with the error class `lifetime`. [Streams](how-it-works.md#streams-and-flow-control)

**<a id="listener"></a>Listener** - A podcast app fetching a remote URL through the relay. [Request path](how-it-works.md#request-path)


## N

**<a id="network-ban"></a>Network ban** - A ban on a network hash. It refuses new connects from that network and closes sockets of instances last seen on it. [Operations](operations.md#a-network)


## R

**<a id="relay"></a>Relay** - Culvert itself: the Worker, the Durable Objects and D1. The official one runs at `culvert.minuspod.app`. [How it works](how-it-works.md)

**<a id="rotation"></a>Rotation** - Replacing the instance secret over an authenticated socket with a `rotate` frame. Feed URLs do not change. [Registration](how-it-works.md#registration)

**<a id="route-token"></a>Route token** - A public 64-character hex value in every remote feed URL. The Worker hashes it to find the instance. [Identity](how-it-works.md#identity)


## S

**<a id="show-name-key"></a>Show-name key** - A private 64-character hex value that never leaves MinusPod. It keys the HMAC that turns a show's slug into the 16-character slug hash in remote URLs. MinusPod calls it the slug key. [Remote URLs](how-it-works.md#remote-urls)

**<a id="slug-hash"></a>Slug hash** - The 16-character hex hash that replaces a show's slug in a remote URL. [Remote URLs](how-it-works.md#remote-urls)

**<a id="stall"></a>Stall** - A stream whose listener drained fewer than `MIN_DRAIN_BYTES` in a `STALL_TIMEOUT_S` window while bytes waited. It is cancelled with the error class `stalled`. [Streams](how-it-works.md#streams-and-flow-control)

**<a id="stream"></a>Stream** - One listener request carried over the socket, named by a numeric id that is unique per socket. At most `MAX_STREAMS` are open per instance. [Protocol](../contract/protocol.md#frames)


## T

**<a id="token-ban"></a>Token ban** - A ban on a route token hash, stopping one instance. [Operations](operations.md#by-hash)

**<a id="tombstone"></a>Tombstone** - The record that keeps an expired or operator-expired address from being registered again. A tombstoned token answers 410. [Expiry](how-it-works.md#expiry)


**<a id="trust-on-first-use"></a>Trust on first use** - The registration rule: the first authenticated connect for a new token sets its secret, and later connects must match. [Registration](how-it-works.md#registration)

## W

**<a id="wake"></a>Wake** - A hibernated Durable Object running again. The Worker avoids waking one for a 404, 410 or ban. [Request path](how-it-works.md#request-path)

**<a id="wasted-frame"></a>Wasted frame** - A frame from the app that does no work: an unknown type, an unknown or unopened stream id, an out-of-range `res` status, a rotation that fails or changes nothing, or a stream ended with `err`. More than `WASTED_FRAMES_PER_HOUR` closes the socket with 4003. [Streams](how-it-works.md#streams-and-flow-control)

**<a id="window"></a>Window** - The most bytes the app may have sent and not yet had acknowledged on one stream, `WINDOW_BYTES` (4 MiB by default). Also the `STALL_TIMEOUT_S` interval in which a listener must drain. [Flow control](how-it-works.md#streams-and-flow-control)


**<a id="worker"></a>Worker** - The Cloudflare Worker that routes every request and answers those that need no instance. [Request path](how-it-works.md#request-path)

## X

**<a id="x-culvert"></a>X-Culvert** - The response header that marks an answer as the relay's own: `secret_rejected`, `expired`, `protocol`, `limited`, `offline`, `timeout` or `origin_error`. An origin's answer passes through without it. [Troubleshooting](troubleshooting.md)

