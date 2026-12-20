# Migrations

Plain SQL files for D1, applied in name order:

| File | What it adds |
|---|---|
| `0001_instances.sql` | `instances`, the table the Worker reads by token hash on every listener request and the Durable Object writes at registration |
| `0002_limits_usage_bans.sql` | The rest of the `instances` columns (registration and last-connect network hashes, limit overrides, ban mirror, expiry day), the `usage` table and the `bans` table |
| `0003_relay_counters.sql` | `relay_counters`, relay-wide counts with no instance in them |
| `0004_relay_settings.sql` | `relay_settings`, relay-wide switches set through the admin API. The Worker reads the kill switch row with the token lookup |

Only hashes and counts are stored.

D1 is SQLite, so the same files run against the in-memory database the tests
use (`app.core.migrations.apply_migrations`). To apply them to the local
database that `pywrangler dev` uses:

```bash
uv run pywrangler d1 migrations apply culvert --local
```

Rules for D1:

- A Worker has no interactive transactions.
- A query binds at most 100 parameters and a statement is at most 100 KB.
- Keep one statement per `;` at a line end and no `;` inside a string, so the
  test runner can split the files.
- Keep each migration additive: new tables, new nullable columns, new indexes.
  A destructive change takes two releases, one to stop using the old schema and
  one to drop it. Migrations are not rolled back.

## One-time setup

The `deploy` job in `.github/workflows/main.yml` does every deploy. It stays off
until the repository variable `CULVERT_DEPLOY_ENABLED` is `true`. Before turning it on:

1. Create the database with `uv run pywrangler d1 create culvert`.
2. Create a GitHub environment named `production` restricted to the `main` branch and set
   these secrets on it, not on the repository: `CLOUDFLARE_API_TOKEN` (Workers Scripts and D1
   edit), `CLOUDFLARE_ACCOUNT_ID` and `D1_DATABASE_ID`. The job writes the database ID into
   `wrangler.toml`, which keeps a placeholder in git.
3. Run `scripts/zone_setup.py <zone> culvert.minuspod.app` once, with `--dry-run` first.
   It adds the Cache Rule that bypasses cache for the hostname and turns on Always Use HTTPS.

## Deploy order

1. Record the live Worker version for the rollback (`scripts/deploy_rollback.py record`).
2. Apply pending migrations: `uv run pywrangler d1 migrations apply culvert --remote --force`.
3. Deploy the Worker with `uv run pywrangler deploy`. That also applies the Durable Object
   class migrations in `wrangler.toml`.
4. Check `/v1/health` with `scripts/check_deploy_health.py`. It retries for about two minutes
   and fails unless the status is `ok` and `version` equals `__version__` in `backend/app/version.py`.
5. If step 4 fails after step 3 succeeded, the job rolls the Worker back to the recorded version.
   D1 and Durable Object migrations stay applied, so the previous Worker must work against them.

Migrations run before the new code, so the Worker version already running must work
against the migrated schema.
