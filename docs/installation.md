# Installation

[< Docs index](README.md) | [Project README](../README.md)

First deployment of a relay on Cloudflare, step by step. To use the official relay you need none of this: enable Culvert in MinusPod or Audicle. The official relay was deployed this way ([status.md](status.md)).

## Contents

- [Requirements](#requirements)
- [API tokens](#api-tokens)
- [Steps](#steps)
- [Run your own relay for MinusPod](#run-your-own-relay-for-minuspod)

## Requirements

| Need | Detail |
|---|---|
| Cloudflare account | Workers, [Durable Objects](glossary.md#durable-object) with SQLite storage, [D1](glossary.md#d1), and cron triggers. The free plan is sufficient to start. Its [daily caps](limitations.md#free-plan-caps) are shared with every other Worker on the account. |
| A zone | The hostname in `wrangler.toml` must be in a zone on the account. `scripts/zone_setup.py` and the deploy job are written for a custom domain, not `workers.dev`. |
| API tokens | A deploy token for the CI job and a token for `scripts/zone_setup.py`. See [API tokens](#api-tokens). Wrangler cannot create tokens, so create them in the dashboard. |
| GitHub repository | The deploy job runs from a clone on GitHub. |
| Local tools | [uv](https://docs.astral.sh/uv/) and Python 3.14. Wrangler comes from `uv run pywrangler`. Never run `npm install`. |

Run every `pywrangler` command with `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` set in the environment, loaded from a file outside the repository. Never put them, the database ID, or a secret in a tracked file.

`pywrangler` passes the commands it does not define (`secret put`, `d1`, `deployments`, `rollback`) to wrangler via `npx --yes wrangler`, which fetches wrangler from npm when you run it.

## API tokens

In the dashboard, choose Create token, then start from scratch. Permissions are added via policies, and zone permissions appear only inside a Zone policy. Cloudflare's reference uses Edit and Write for the same permission, so a label may read either.

The deploy token, for the CI job and for the commands in steps 1 and 5, is one Account policy scoped to the account and one Zone policy scoped to Specified Domains, the relay's zone:

| Permission | Scope | Why |
|---|---|---|
| Account > Workers Scripts > Edit | The account | Upload the Worker and its Durable Object classes |
| Account > D1 > Edit | The account | Create the database and apply migrations |
| Zone > Workers Routes > Edit | The relay's zone | Create the custom domain that `routes` declares |
| Zone > Zone > Read | The relay's zone | Wrangler looks the zone up by name |

These four permissions are sufficient for everything the deploy job does on a first deploy: applying migrations, uploading a Worker that does not exist yet, creating the custom domain and its DNS record, and reading deployments in the record step. They also cover `d1 create`. The token can list the names of every zone on the account, although it can act only on the relay's zone.

`scripts/zone_setup.py` needs its own token, one Zone policy on the relay's zone. It looks the zone up by name, reads and writes the cache ruleset, and reads and writes the `always_use_https` setting:

| Permission | Scope | Why |
|---|---|---|
| Zone > Zone > Read | The relay's zone | Zone lookup |
| Zone > Cache Rules > Edit | The relay's zone | The `Culvert: bypass cache` rule |
| Zone > Zone Settings > Edit | The relay's zone | Always Use HTTPS |

An existing `wrangler login` sign-in can run `d1 create`, `deploy`, and `secret put` locally. It cannot run `scripts/zone_setup.py`, because its scopes do not offer Cache Rules or Zone Settings.

## Steps

Do these in order.

### 1. Create the D1 database

```bash
uv run pywrangler d1 create culvert
```

Copy the ID it prints. `wrangler.toml` retains the placeholder `00000000-0000-0000-0000-000000000000`, and the deploy job writes the real ID into its checkout.

### 2. Set up the `production` environment

Caution: a secret set on the repository can be read by a workflow run from another branch, so put the secrets on the environment. Create a GitHub environment named `production` under Settings > Environments, restrict its deployment branches to `main`, and add the values below. The `deploy` job runs in it.

| Name | Kind | Value |
|---|---|---|
| `CLOUDFLARE_API_TOKEN` | Environment secret | The deploy token |
| `CLOUDFLARE_ACCOUNT_ID` | Environment secret | `<account-id>` |
| `D1_DATABASE_ID` | Environment secret | `<database-id>` from step 1 |
| `CULVERT_URL` | Repository variable, optional | The relay's `https://` address with no path. Defaults to the official relay, so set it for any other. The version check and the rollback poll it. |
| `CULVERT_DEPLOY_ENABLED` | Repository variable | `true` enables the deploy job. Leave it unset until step 4. Once it is `true`, every push to `main` deploys, including a docs-only merge. |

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
| Cache Rule `Culvert: bypass cache` | Expression `(http.host eq "<hostname>")`, action `set_cache_settings`, `cache` false, enabled | The relay retains no copy. The rule stops the zone adding one. The origin's `Cache-Control` still reaches the podcast app. |
| Always Use HTTPS | Zone setting `always_use_https` set to `on` | A backstop for an address typed by hand with `http://`. With it enabled, the zone responds to plain `http` with 301 before the Worker sees it. The Worker responds with 308 when the setting is disabled. A setting that is already enabled is reported as no change. |

- It creates the cache ruleset if the zone has none. Otherwise, it adds the rule or patches the rule with the same expression or description. It never removes or reorders other rules.
- It reads the zone again after writing and fails if the zone still differs.
- `--dry-run` prints the changes and makes none. `--check` changes nothing and exits 1 when the zone differs. They cannot be combined.
- Exit codes: 0 compliant or changed, 1 API failure or a `--check` difference, 2 token unset or an invalid hostname.
- It does not create the custom domain. The deploy does, via `routes` in `wrangler.toml`.

### 4. Turn the deploy on

Caution: in a non-interactive run, wrangler overwrites an existing DNS record or custom domain on the relay's hostname without asking. The hostname must be unused or already Culvert's.

Set the secrets and the variable (`CULVERT_DEPLOY_ENABLED` to `true`). Then push to `main`, or run the workflow by hand: Actions, the CI workflow, Run workflow, branch `main`. The by-hand run is for when `main` was merged before the variable was set. It runs every job, and the deploy job runs only on `main` when the variable is `true`. The first deploy has no earlier Worker, so the record step warns, and the job cannot roll back that deploy. How the job works is described in [DEPLOYMENT.md](DEPLOYMENT.md).

### 5. Set the Worker secrets

Do this after the first deploy. Setting them before a Worker exists is untested. `secret put` goes to wrangler as described above. It reads the value from standard input when piped, so a generated value never has to be typed or shown.

```bash
uv run pywrangler secret put IP_HASH_SECRET
uv run pywrangler secret put ADMIN_TOKEN
uv run pywrangler secret put WEBHOOK_URL
uv run pywrangler secret put WEBHOOK_SECRET
```

Each command prompts for the value unless one is piped in. Until `IP_HASH_SECRET` is set, a first registration returns 503. Until `ADMIN_TOKEN` is set, the admin routes return 404. The webhook secrets are optional. Rules for each are described in [environment-variables.md](environment-variables.md#secrets).

### 6. Check the relay

```bash
curl -s https://relay.example.com/v1/health
curl -s https://relay.example.com/v1/contract
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://relay.example.com/admin/v1/health
```

`/v1/health` returns `status`, `environment`, `version`, and `protocol`. The admin route returns 200 with the token and 401 without it or with an incorrect one. Then confirm in the Cloudflare dashboard that invocation logs and traces are disabled. `wrangler.toml` disables them.

## Run your own relay for MinusPod

Caution: changing the relay server in MinusPod is a reset. The instance receives new values, and every remote URL changes.

1. Fork the repository.
2. In `wrangler.toml`, change the `routes` pattern to your hostname. Do not commit the database ID.
3. Complete the steps above with your hostname, and set `CULVERT_URL` to it.
4. In MinusPod, open Settings, find **Culvert (feed relay)**, enter the relay address (HTTPS, except localhost), and confirm. The old relay forgets the old address automatically.
5. Watch the connection state in Settings until it reaches Connected. `GET /admin/v1/health` then shows `instancesSeenToday` of 1 or more.

Also decide:

- Whether to retain the free-plan limits. Raise `DAILY_*` and `CAP_*` after a move to a paid plan.
- Where reports go. The takedown form names the official relay. Replace it, [acceptable-use.md](acceptable-use.md), and [privacy.md](privacy.md) with your own.
- Cloudflare enforces its terms per account, so a complaint about a relay may affect everything else on the account. See [design.md](design.md#access-and-hosting).
