# Configuration

[< Docs index](README.md) | [Project README](../README.md)

How to set and change the relay's behavior. The full list of names, defaults and units is in [environment-variables.md](environment-variables.md).

## Contents

- [Where settings live](#where-settings-live)
- [Changing a var](#changing-a-var)
- [Provisional limits](#provisional-limits)
- [Per-instance overrides](#per-instance-overrides)
- [Moving to a paid plan](#moving-to-a-paid-plan)
- [Logging settings](#logging-settings)
- [Local settings](#local-settings)

## Where settings live

| Kind | Where | Changed by |
|---|---|---|
| Vars | `[vars]` in `wrangler.toml` | A commit and a [deploy](DEPLOYMENT.md) |
| Secrets | Worker secrets | `uv run pywrangler secret put <NAME>`, no deploy |
| Runtime [kill switch](glossary.md#kill-switch) | [D1](glossary.md#d1) table `relay_settings` | `PUT /admin/v1/limits/kill-switch`, no deploy |
| Per-instance limit overrides and bans | D1 | The [admin API](api.md#admin-surface) |
| Cron schedule | `[triggers]` in `wrangler.toml` | A deploy. It must match `HOURLY_CRON` in `backend/app/services/maintenance.py`. |

## Changing a var

1. Edit `[vars]` in `wrangler.toml` on a branch. Do not commit the real database ID.
2. Merge to `main`. The [deploy job](DEPLOYMENT.md#the-pipeline) applies it.

Caution: a deploy ends every instance socket with no close frame. Instances reconnect with backoff. A deploy that sets `CHUNK_BYTES` or `ACK_EVERY_BYTES` above `WINDOW_BYTES` fails every request, and the health check rolls it back.

## Provisional limits

`DAILY_REQUESTS`, `DAILY_BYTES` and `REGISTRATIONS_PER_IP_DAY` are conservative placeholders until the load test sets them ([design.md](design.md#open-items)). `GET /admin/v1/limits` reports `provisional: true`. The stream, window, chunk and timeout defaults are specified and not provisional. The daily numbers are not part of the contract.

## Per-instance overrides

An override replaces the Worker default for one instance. The call replaces all three overrides, and a null or missing field clears that override. See [operations](operations.md#per-instance-limits).

## Moving to a paid plan

A paid plan needs no code or URL change. Raise the `CAP_*` vars to match the new caps, because they only drive the [webhook notices](operations.md#webhooks). Raise `DAILY_*` if you want higher per-instance limits.

## Logging settings

`wrangler.toml` keeps app log lines on and invocation logs and traces off, because invocation logs store headers and client addresses. Keep `invocation_logs = false` and `enabled = false` under `[observability.traces]`. See [operations](operations.md#logs).

## Local settings

`.dev.vars` (from `.dev.vars.example`, not committed) holds placeholder secrets and `ENVIRONMENT=development`. Leave `ADMIN_TOKEN` out to keep the admin routes off. See [CONTRIBUTING.md](CONTRIBUTING.md).
