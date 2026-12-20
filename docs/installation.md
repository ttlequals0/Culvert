# Installation

[< Docs index](README.md) | [Project README](../README.md)

First deployment of a relay on Cloudflare, step by step. To use the official relay you need none of this: turn on Culvert in MinusPod. Nothing here has run against Cloudflare yet ([status.md](status.md)).

## Contents

- [Requirements](#requirements)
- [API tokens](#api-tokens)
- [Steps](#steps)
- [Run your own relay for MinusPod](#run-your-own-relay-for-minuspod)

## Requirements

| Need | Detail |
|---|---|
| Cloudflare account | Workers, [Durable Objects](glossary.md#durable-object) with SQLite storage, [D1](glossary.md#d1) and cron triggers. The free plan is enough to start. Its [daily caps](limitations.md#free-plan-caps) are shared with every other Worker on the account. |
| A zone | The hostname in `wrangler.toml` must be in a zone on the account. `scripts/zone_setup.py` and the deploy job are written for a custom domain, not `workers.dev`. |
| API tokens | A deploy token for the CI job, and a token for `scripts/zone_setup.py`. See [API tokens](#api-tokens). |
| GitHub repository | The deploy job runs from a clone on GitHub. |
| Local tools | [uv](https://docs.astral.sh/uv/) and Python 3.14. Wrangler comes from `uv run pywrangler`. Never run `npm install`. |

Run every `pywrangler` command with `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` set in the environment, loaded from a file outside the repository. Never put them, the database ID or a secret in a tracked file.

`pywrangler` passes the commands it does not define (`secret put`, `d1`, `deployments`, `rollback`) to wrangler through `npx --yes wrangler`, which fetches wrangler from npm when you run it.

## API tokens

The deploy token, for the CI job and for the commands in steps 1 and 5:

| Permission | Scope | Why |
|---|---|---|
| Account > Workers Scripts > Edit | The account | Upload the Worker and its Durable Object classes |
| Account > D1 > Edit | The account | Create the database and apply migrations |
| Zone > Workers Routes > Edit | The relay's zone | Create the custom domain that `routes` declares |
| Zone > Zone > Read | The relay's zone | Wrangler looks the zone up by name |

Cloudflare's documentation lists deploying a Worker that does not exist yet as needing more than the Editor role, so the first deploy may need a broader token. This is unverified until the first deploy.

`scripts/zone_setup.py` needs its own token. It looks the zone up by name, reads and writes the cache ruleset, and reads and writes the `always_use_https` setting:

| Permission | Scope | Why |
|---|---|---|
| Zone > Zone > Read | The relay's zone | Zone lookup |
| Zone > Cache Rules > Edit | The relay's zone | The `Culvert: bypass cache` rule |
| Zone > Zone Settings > Edit | The relay's zone | Always Use HTTPS |

## Steps

Do these in order. Nothing is automatic.

### 1. Create the D1 database

```bash
uv run pywrangler d1 create culvert
```

Copy the ID it prints. `wrangler.toml` keeps the placeholder `00000000-0000-0000-0000-000000000000`, and the deploy job writes the real ID into its own checkout.

### 2. Set up the `production` environment

Create a GitHub environment named `production` under Settings > Environments and restrict its deployment branches to `main`. Caution: put the secrets on the environment, not the repository, so a workflow run from another branch cannot read them. The `deploy` job runs in this environment.

| Name | Kind | Value |
|---|---|---|
| `CLOUDFLARE_API_TOKEN` | Environment secret | The deploy token |
| `CLOUDFLARE_ACCOUNT_ID` | Environment secret | `<account-id>` |
| `D1_DATABASE_ID` | Environment secret | `<database-id>` from step 1 |
| `CULVERT_URL` | Repository variable, optional | The relay's `https://` address with no path. Defaults to the official relay, so set it for any other. The version check and the rollback poll it. |
| `CULVERT_DEPLOY_ENABLED` | Repository variable | `true` turns the deploy job on. Leave it unset until step 4. |

The record step reads the live deployment with the deploy token, so the token must be able to read deployments (unverified, as above).

### 3. Set up the zone

Do this before the first deploy. Dry run, apply, verify:

```bash
uv run python scripts/zone_setup.py <zone> relay.example.com --dry-run
uv run python scripts/zone_setup.py <zone> relay.example.com
uv run python scripts/zone_setup.py <zone> relay.example.com --check
```

`<zone>` is the zone name or its 32-character ID. The token comes from `CLOUDFLARE_API_TOKEN` and is never printed.

| Setting | What the script writes | Why |
|---|---|---|
| Cache Rule `Culvert: bypass cache` | Expression `(http.host eq "<hostname>")`, action `set_cache_settings`, `cache` false, enabled | The relay keeps no copy. The rule stops the zone adding one. The origin's `Cache-Control` still reaches the podcast app. |
| Always Use HTTPS | Zone setting `always_use_https` set to `on` | A backstop for an address typed by hand with `http://`. Production also answers plain `http` with 308 itself. |

- It creates the cache ruleset if the zone has none. Otherwise it adds the rule, or patches the rule with the same expression or description. It never removes or reorders other rules.
- It reads the zone again after writing and fails if the zone still differs.
- `--dry-run` prints the changes and makes none. `--check` changes nothing and exits 1 when the zone differs. They cannot be combined.
- Exit codes: 0 compliant or changed, 1 API failure or a `--check` difference, 2 token unset or an invalid hostname.
- It does not create the custom domain. The deploy does, through `routes` in `wrangler.toml`.

### 4. Turn the deploy on

Caution: in a non-interactive run, wrangler overwrites an existing DNS record or custom domain on the relay's hostname without asking. The hostname must be unused or already Culvert's.

Set the secrets and the variable (`CULVERT_DEPLOY_ENABLED` to `true`). Then push to `main`, or run the workflow by hand: Actions, the CI workflow, Run workflow, branch `main`. The by-hand run is for when `main` was merged before the variable was set. It runs every job, and the deploy job runs only on `main` while the variable is `true`. The first deploy has no earlier Worker, so the record step warns and the job cannot roll back that deploy. How the job works is in [DEPLOYMENT.md](DEPLOYMENT.md).

### 5. Set the Worker secrets

Do this after the first deploy. Setting them before a Worker exists is untested. `secret put` goes to wrangler as described above. Generate long values with a tool that does not echo them.

```bash
uv run pywrangler secret put IP_HASH_SECRET
uv run pywrangler secret put ADMIN_TOKEN
uv run pywrangler secret put WEBHOOK_URL
uv run pywrangler secret put WEBHOOK_SECRET
```

Each command prompts for the value. Until `IP_HASH_SECRET` is set, a first registration answers 503. Until `ADMIN_TOKEN` is set, the admin routes answer 404. The webhook secrets are optional. Rules for each are in [environment-variables.md](environment-variables.md#secrets).

### 6. Check the relay

```bash
curl -s https://relay.example.com/v1/health
curl -s https://relay.example.com/v1/contract
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://relay.example.com/admin/v1/health
```

`/v1/health` answers `status`, `environment`, `version` and `protocol`. The admin route answers 200 with the token and 401 without it. Then confirm in the Cloudflare dashboard that invocation logs and traces are off.

## Run your own relay for MinusPod

Caution: changing the relay server in MinusPod is a reset. The instance gets new values and every remote URL changes.

1. Fork the repository.
2. In `wrangler.toml`, change the `routes` pattern to your hostname. Do not commit the database ID.
3. Complete the steps above with your hostname, and set `CULVERT_URL` to it.
4. In MinusPod open Settings, find **Culvert (feed relay)**, enter the relay address (HTTPS, except localhost) and confirm. The old relay forgets the old address on its own.
5. Watch the connection state in Settings until it reaches Connected. `GET /admin/v1/health` then shows `instancesSeenToday` of 1 or more.

Also decide:

- Whether to keep the free-plan limits. Raise `DAILY_*` and `CAP_*` after a move to a paid plan.
- Where reports go. The takedown form names the official relay. Replace it, [acceptable-use.md](acceptable-use.md) and [privacy.md](privacy.md) with your own.
- Cloudflare enforces its terms per account, so a complaint about a relay can affect everything else on the account. See [design.md](design.md#access-and-hosting).
