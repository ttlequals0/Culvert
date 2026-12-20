# Migrations

Plain SQL files for D1, applied in name order:

| File | What it adds |
|---|---|
| `0001_instances.sql` | `instances`, the table the Worker reads by token hash on every listener request and the Durable Object writes at registration |
| `0002_limits_usage_bans.sql` | The rest of the `instances` columns (registration and last-connect network hashes, limit overrides, ban mirror, expiry day), the `usage` table and the `bans` table |
| `0003_relay_counters.sql` | `relay_counters`, relay-wide counts with no instance in them |
| `0004_relay_settings.sql` | `relay_settings`, relay-wide switches set through the admin API. The Worker reads the kill switch row with the token lookup |

Only hashes and counts are stored ([docs/privacy.md](../docs/privacy.md)).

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

First-time setup is in [docs/installation.md](../docs/installation.md), and the order a deploy applies migrations in is in [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md#the-deploy-job). Migrations run before the new code, so the Worker already running must work against the migrated schema.
