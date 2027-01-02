# Contributing

[< Docs index](README.md) | [Project README](../README.md)

## Contents

- [Prerequisites](#prerequisites)
- [Local Worker](#local-worker)
- [Tests and checks](#tests-and-checks)
- [Smoke test](#smoke-test)
- [Admin contract](#admin-contract)
- [Workflow diagrams](#workflow-diagrams)
- [Pull requests](#pull-requests)

## Prerequisites

[uv](https://docs.astral.sh/uv/) and Python 3.14. Wrangler comes from `uv run pywrangler`. Never run `npm install`, and never run anything that contacts Cloudflare (`pywrangler deploy`, `--remote`, `scripts/zone_setup.py`) unless you mean to deploy.

## Local worker

```bash
uv sync
cp .dev.vars.example .dev.vars
uv run pywrangler d1 migrations apply culvert --local
uv run pywrangler dev --ip 127.0.0.1 --port 8787
```

- `.dev.vars` is not committed. It sets `ENVIRONMENT=development`, so no real `IP_HASH_SECRET` is needed. Leave `ADMIN_TOKEN` out to keep the admin routes disabled.
- `curl http://127.0.0.1:8787/v1/health` and `/v1/contract` should respond.
- To run the hourly job, start with `--test-scheduled` and request `/cdn-cgi/handler/scheduled?cron=7+*+*+*+*`.
- `backend/entry.py` is the only file that imports the Workers runtime. Keep `backend/app/` importable under plain Python.

## Tests and checks

```bash
scripts/run_ci_checks.sh
```

It runs ruff, black `--check`, mypy (strict), the admin contract check, and pytest, the same list CI runs. The tests replay the contract fixtures against the relay logic and need no Cloudflare account. Run long commands under a cap:

```bash
systemd-run --user --scope -q -p MemoryMax=4G -p MemorySwapMax=0 timeout 900 scripts/run_ci_checks.sh
```

## Smoke test

`uv run python scripts/smoke_worker.py` is what the `smoke` CI job runs. It fetches wrangler on first use and never contacts Cloudflare's API. Use `--size-mib` for another body size (default 16). The run takes about three minutes.

- It applies the migrations to a fresh local [D1](glossary.md#d1) database and starts `pywrangler dev`.
- It checks the routes, registration, a byte-identical relay of the body, the stream cap, window enforcement, a slow [listener](glossary.md#listener), stalled listeners, cancel, reconnect, [rotation](glossary.md#rotation), malformed frames, and an offline [tombstone](glossary.md#tombstone).
- It restarts the Worker with low limits and short alarm intervals to check limits, bans through the admin API, expiry, self-heal, and signed webhooks, then twice more for an unconfigured production relay and the [kill switch](glossary.md#kill-switch).
- It prints the relay rate, the slow listener's peak unacknowledged bytes, and the stall cancel time, and stops the dev server on exit.

## Admin contract

The admin routes are in `backend/app/api/admin/routes.py` and call `backend/app/services/admin.py`. After changing one, run `uv run python scripts/generate_openapi.py`. Every route and frame is in `contract/` before the code is reported done.

## Workflow diagrams

`scripts/generate_workflow_diagrams.py` generates the paired light and dark SVGs under `docs/images/` using the standard library only. Output must remain deterministic across reruns.

- Mirror the MinusPod Slate light and dark HSL tokens and assert contrast at generation time. Body text clears 9.5:1 against page and card surfaces, muted text clears 7.0:1, neutral badges clear 4.5:1, and semantic text on 10%, 12%, or 20% tinted surfaces uses paired `*-on-tint` tokens at 4.5:1 or higher.
- Author on a width of 960 px (`M = 24`) with a minimum font size of 12 px and the Roboto sans-serif stack. Use flat `rx="8"` cards without shadows, `subCard` and `groupBg` nesting, accent stripes clipped to each card's rounded `<clipPath>`, sentence-case `badgeBase` pills (12 px, weight 500, `rx="4"`, 22 px height), orthogonal rails for multi-branch junctions, and arrowhead markers matched to connector tones.
- Do not add emojis, decorative colored dots, gradients, glow effects, extra fonts, or accent hues outside the token table.
- Render both light and dark SVGs in Chromium across desktop (1440 x 900), mobile (390 x 844), narrow (320 x 568), and zoom (720 x 450) viewports, and verify zero text overlaps, zero clipped or overflowing nodes, and zero contrast ratios below 4.5:1.

## Pull requests

- Branch off `main`. Never commit to `main`.
- Record user-visible changes in [CHANGELOG.md](../CHANGELOG.md).
- Comments are one line where possible. No `--` dash asides, em dashes, or emoji in prose.
- Never put an account ID, database ID, namespace ID, token, real [route token](glossary.md#route-token), or feed URL in a tracked file or a PR.
