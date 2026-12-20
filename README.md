<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo.svg" alt="Culvert" width="440">
  </picture>
</p>

# Culvert

Culvert is a pass-through feed relay for
[MinusPod](https://github.com/ttlequals0/MinusPod), a self-hosted tool that
removes ads from podcasts.

Some podcast apps fetch feeds from their own servers, so they cannot reach a
MinusPod instance on a home network. Culvert gives that instance a public feed
address with no open ports and no tunnel. The instance dials out to the relay,
and the relay passes podcast app requests down that connection. It stores no
content.

**Status: the relay is built through the operations layer and not deployed.** The Worker, the Durable Object
and a local smoke test exist, and nothing runs on Cloudflare yet. A GET and HEAD, ranges and
conditional requests relay end to end against a stand-in instance on a local dev server. The stream cap,
the flow-control window, the stall timeout, secret rotation, keepalive by control-frame ping and the 4001
and 4003 closes are built and tested. So are the operations: daily request and byte limits with per-instance
overrides (close code 4002), bans by token or network and a registration limit per network. Idle expiry with
a tombstone (4004), the D1 mirror with its self-heal, the hourly usage flush, the admin API and operator
webhooks are built too. The daily limit numbers are provisional until the load test. The relay never sends close code 1001:
a redeploy drops the socket with no close frame.
The design is in [docs/design.md](docs/design.md) and the order of work, for
both this repo and MinusPod, is in [docs/build-plan.md](docs/build-plan.md).

## What it does and does not do

- Serves only what a podcast app fetches: feeds, audio, artwork, transcripts, chapters and the OPML export. GET and HEAD only.
- Gives no access to the MinusPod web UI or API.
- Caches nothing and keeps no feed copy. An offline instance answers 503.
- Does not hide traffic from the relay operator. TLS terminates at Cloudflare, so the operator and Cloudflare can see relayed traffic in transit.

## Documentation

| Doc | What it covers |
|---|---|
| [Design](docs/design.md) | What is being built and why, and the alternatives that were not chosen |
| [Build plan](docs/build-plan.md) | The order of work for this repo and MinusPod |
| [Operations](docs/operations.md) | Deploying and running the relay: setup, vars, limits, bans, webhooks, logs, troubleshooting |
| [Status](docs/status.md) | What is built, what is verified only locally, measurements and known gaps |
| [Privacy and retention](docs/privacy.md) | What the relay can see, what it stores, for how long |
| [Acceptable use](docs/acceptable-use.md) | What the relay is for, limits and bans, how a complaint is handled |

To report a feed served through the relay, use the [takedown request form](https://github.com/ttlequals0/Culvert/issues/new?template=takedown-request.yml).

## Layout

| Path | What it holds |
|---|---|
| `assets/` | Logo and icon, light and dark, as SVG and PNG |
| `backend/entry.py` | The Worker and the Durable Object: the only file that imports the Workers runtime |
| `backend/app/` | Plain Python the Worker runs: routing, frames, stream state, identity, D1 access, limits, the alarm scheduler, webhooks |
| `backend/app/api/admin/` | The admin routes on FastAPI, imported only when an admin request arrives |
| `contract/` | The frame specification, OpenAPI document and fixtures, with their own version, and the generated `admin-openapi.json` |
| `docs/` | Design, build plan, operations, status, privacy and acceptable use |
| `migrations/` | D1 migrations, and how a deploy applies them |
| `scripts/` | CI checks, the local Worker smoke test, the deploy helpers and the zone setup |
| `tests/` | Tests, run by `scripts/run_ci_checks.sh` |
| `wrangler.toml` | Worker, Durable Object, D1 and observability settings, with placeholder IDs |

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14.

```bash
scripts/run_ci_checks.sh
```

That runs ruff, black, mypy and pytest, the same list CI runs. The tests replay the
contract fixtures against the relay logic and need no Cloudflare account.

To run the Worker locally, with a stand-in instance that connects over a real WebSocket
and a local D1:

```bash
uv run python scripts/smoke_worker.py
```

It applies the migrations to a local database, starts `pywrangler dev`, checks the routes
and relays a 16 MiB body byte for byte, then stops the server. It then starts the Worker again
with low limits and short alarm intervals to check limits, bans through the admin API, expiry,
self-heal and webhooks, and twice more for an unconfigured production relay and the kill switch.
The whole run takes about three minutes. Use `--size-mib` for a
different size. It needs network access to fetch wrangler on first use and never contacts
Cloudflare's API. Wrangler comes from `uv run pywrangler`, never from `npm install`.

### Admin API

The operator routes under `/admin/v1` are FastAPI routes in `backend/app/api/admin/routes.py`, backed by
`backend/app/services/admin.py`. `contract/admin-openapi.json` is generated from them and never edited by hand.
`uv run python scripts/generate_openapi.py` rewrites it, and `uv run python scripts/generate_openapi.py --check`
fails when it is out of date. `scripts/run_ci_checks.sh` runs the check. How to call the routes is in
[docs/operations.md](docs/operations.md#bans-and-takedowns).

`scripts/zone_setup.py` sets the zone's cache rule and Always Use HTTPS through the Cloudflare
API, and deploys go through the `deploy` job on main. See [migrations/README.md](migrations/README.md).

## License

[MIT](LICENSE).

## LLM disclosure

This project was developed using AI agents as a pair programmer. It was NOT vibe coded. For context, I'm a systems engineer who also writes code professionally with 15+ years of experience. The codebase follows engineering best practices, and all architecture and design decisions were made by me, not by AI. All code generated by LLMs was reviewed and tested by me, a human.
