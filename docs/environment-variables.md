# Environment variables

[< Docs index](README.md) | [Project README](../README.md)

Every Worker var and secret. Defaults come from `backend/app/config.py` and apply when a var is unset. How to set them is described in [configuration.md](configuration.md).

## Vars

| Var | Default | In `wrangler.toml` | Unit | Meaning |
|---|---|---|---|---|
| `ENVIRONMENT` | `development` | `production` | name | `development` skips the IP hash, the registration limit, and network bans. Unset or empty means development, so keep it set in production. |
| `ALLOW_HTTP` | false | not set | switch | Lets a local run of the production settings use plain `http`. Otherwise, production responds to `http` with 308 to `https`. Never set it in a deployment. |
| `MAX_STREAMS` | 8 | 8 | streams | Concurrent streams per instance. Reported in `ready` and `/v1/contract`. |
| `CHUNK_BYTES` | 262144 | 262144 | bytes | Maximum binary frame payload. Must not exceed `WINDOW_BYTES`. |
| `WINDOW_BYTES` | 4194304 | 4194304 | bytes | Unacknowledged bytes allowed per stream. |
| `ACK_EVERY_BYTES` | 1048576 | 1048576 | bytes | Drained bytes between `ack` frames. Must not exceed `WINDOW_BYTES`. |
| `RESPONSE_HEAD_TIMEOUT_S` | 30 | 30 | seconds | Wait for the app's `res` before returning 504. |
| `STALL_TIMEOUT_S` | 60 | 60 | seconds | The window in which a [listener](glossary.md#listener) must drain `MIN_DRAIN_BYTES` while bytes wait, and the time an app may send nothing with nothing waiting. See [streams](how-it-works.md#streams-and-flow-control). |
| `MIN_DRAIN_BYTES` | 65536 | 65536 | bytes | Bytes a listener must drain per `STALL_TIMEOUT_S` window while bytes wait, or the remainder if less is left. Not reported to apps. |
| `STREAM_MAX_SECONDS` | 21600 | 21600 | seconds | Maximum time a stream may live (6 hours). Not reported to apps. |
| `TEXT_FRAME_BYTES` | 65536 | 65536 | bytes | Maximum text frame an app may send. A larger one is a `bad_frame` and closes the socket with 4003. |
| `WASTED_FRAMES_PER_HOUR` | 200 | 200 | frames per hour | [Wasted frames](glossary.md#wasted-frame) per socket before it is closed with 4003. |
| `ROTATIONS_PER_SOCKET` | 5 | 5 | rotations | Successful `rotate` frames per socket. Further ones receive `rotate_failed`, and the socket remains open. |
| `HEARTBEAT_INTERVAL_S` | 20 | 20 | seconds | How often an app is told to send the text `ping`. Reported in `ready`. |
| `HEARTBEAT_STALE_AFTER_S` | 60 | 60 | seconds | A socket with a previously answered `ping` and no recent heartbeat or app frame is closed with 4005 when a listener request finds it. Must exceed `HEARTBEAT_INTERVAL_S`. |
| `IDLE_EXPIRY_DAYS` | 90 | 90 | days | Days without a connection before a registration expires. Reported to instances. |
| `USAGE_RETENTION_DAYS` | 30 | 30 | days | Days of `usage` rows and relay counters retained. |
| `TOMBSTONE_RETENTION_DAYS` | unset | unset | days | When set, a [tombstone](glossary.md#tombstone) is deleted this many days after expiry, and the address can be claimed again. Unset retains tombstones. |
| `IDLE_EXPIRY_SECONDS` | unset | unset | seconds | Overrides the idle period for local runs that need to see an expiry. Do not set it in production. |
| `DAILY_REQUESTS` | 10000 | 10000 | requests per UTC day | Per instance. Provisional. |
| `DAILY_BYTES` | 5368709120 | 5368709120 | bytes per UTC day | Per instance (5 GiB). Provisional. |
| `REGISTRATIONS_PER_IP_DAY` | 5 | 5 | registrations per UTC day | Per network. Provisional. |
| `KILL_SWITCH` | false | false | switch | When true, every listener request and connect returns 429, whatever the runtime flag indicates. |
| `KILL_SWITCH_RETRY_S` | 900 | 900 | seconds | `Retry-After` on a 429 from the [kill switch](glossary.md#kill-switch). |
| `FLUSH_INTERVAL_S` | 3600 | 3600 | seconds | Wait after first traffic before an instance writes its usage to [D1](glossary.md#d1). |
| `CHECK_INTERVAL_S` | 86400 | 86400 | seconds | Time between an instance's D1 checks. |
| `ALARM_RETRY_S` | 600 | not set | seconds | Wait before a failed alarm job or D1 comparison is retried. |
| `CAP_DO_REQUESTS` | 100000 | 100000 | requests per day | [Durable Object](glossary.md#durable-object) request cap that the notices watch. |
| `CAP_DO_GB_S` | 13000 | 13000 | GB-s per day | Durable Object duration cap. |
| `CAP_D1_WRITES` | 100000 | 100000 | rows per day | D1 row-write cap. |
| `CAP_WORKER_REQUESTS` | 100000 | 100000 | requests per day | Worker request cap. |
| `CAP_WARN_PERCENT` | 80 | 80 | percent | Percent of a cap that sends a warning. |
| `REGISTRATION_SPIKE_PER_DAY` | 50 | 50 | registrations per UTC day | Registrations in a day that send a spike notice. |

## Secrets

Set with `uv run pywrangler secret put <NAME>`. Never write one in `wrangler.toml`.

| Secret | Rule | If missing or too short |
|---|---|---|
| `ADMIN_TOKEN` | At least 32 characters | The `/admin/v1/*` routes return 404 as if absent. Nothing else changes. |
| `IP_HASH_SECRET` | At least 32 characters | Outside development, a first registration is rejected with 503 and `Retry-After: 300`, also when the connecting address cannot be parsed. Registered instances continue to work, but their network is no longer recorded, so network bans and the registration limit do not apply to them. |
| `WEBHOOK_URL` | Starts with `https://` or `http://` | The relay sends no notices and writes no notice markers. |
| `WEBHOOK_SECRET` | Any non-empty value | Notices are sent unsigned, with no `X-MinusPod-Signature` header. |

## Parsing rules

- An integer var must be a positive whole number. Zero, a negative number, a non-number, or a boolean is ignored and the default applies, with no error.
- A switch (`KILL_SWITCH`, `ALLOW_HTTP`) is true for `true`, `1`, `yes`, or `on`, in any case. Anything else is false.
- `CHUNK_BYTES` and `ACK_EVERY_BYTES` must not exceed `WINDOW_BYTES`. Otherwise, settings fail to load, and every request fails, `/v1/health` included.
