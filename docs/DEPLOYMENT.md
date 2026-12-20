# Deployment

[< Docs index](README.md) | [Project README](../README.md)

How a change reaches production, and how to upgrade or roll back. First-time setup is in [installation.md](installation.md).

## Contents

- [The pipeline](#the-pipeline)
- [The deploy job](#the-deploy-job)
- [Upgrades](#upgrades)
- [Rollback](#rollback)
- [Deploying by hand](#deploying-by-hand)

## The pipeline

Nothing deploys from a branch. While `CULVERT_DEPLOY_ENABLED` is `true`, every push to `main` deploys, including a docs-only merge. The `deploy` job refuses to run on any ref except `refs/heads/main`. The jobs in `.github/workflows/main.yml`:

| Job | What it does |
|---|---|
| `checks` | `scripts/run_ci_checks.sh`: ruff, black, mypy, the admin contract check and pytest |
| `smoke` | `scripts/smoke_worker.py` against a local Worker. Also runs `uv run pywrangler sync --force` and uploads the resulting `pylock.toml` as the `worker-lock` artifact, kept 7 days. |
| `lock` | Needs `smoke`. Syncs on a fresh runner and compares with the tested lock through `scripts/compare_lock.py`, listing each package added, removed or changed. |
| `deploy` | Needs all three. Runs on a push to `main` or a manual run of the workflow, only on `main` and only while `CULVERT_DEPLOY_ENABLED` is `true`, in the `production` environment. |

## The deploy job

The workflow also runs by hand: Actions, the CI workflow, Run workflow, branch `main`. A run from any other branch skips `deploy`. Use it to deploy `main` when it was merged before the variable was set.

1. Download the `worker-lock` artifact, sync and compare again before touching production. A re-run after the artifact expires fails here.
2. Record the live Worker version (`scripts/deploy_rollback.py record`). If the status cannot be read, the step fails and production is unchanged. On a first deploy, or when the live Worker is not healthy, it warns and the deploy proceeds with no rollback target.
3. Write `D1_DATABASE_ID` into `wrangler.toml` in the job's checkout. It fails if the placeholder is still there.
4. Apply pending [D1](glossary.md#d1) migrations: `uv run pywrangler d1 migrations apply culvert --remote --force`. `--force` (alias `-y`) applies them without a prompt, as CI would anyway.
5. Deploy with `uv run pywrangler deploy`. This also applies the [Durable Object](glossary.md#durable-object) class migrations in `wrangler.toml`.
6. Check `/v1/health` with `scripts/check_deploy_health.py`. It polls up to 12 times, 10 seconds apart, and passes only when `status` is `ok` and `version` equals `__version__` in `backend/app/version.py`.
7. If step 6 fails after step 5 succeeded, roll the Worker back to the recorded version and poll until it reports the recorded app version. The job still ends as failed.

## Upgrades

1. Bump `__version__` in `backend/app/version.py` and `version` in `pyproject.toml` ([releasing.md](releasing.md)). The health check compares with `__version__`, so a deploy without a bump cannot show the new Worker is live.
2. Keep every migration additive: new tables, nullable columns, indexes. Migrations run before the new code, so the Worker already running must work against the migrated schema. A destructive change takes two releases. See [migrations/README.md](../migrations/README.md).
3. Merge to `main`.

Cautions:

- Migrations and Durable Object class migrations are not rolled back.
- A deploy ends every instance socket with no close frame. Instances reconnect with backoff.
- Settings load on every request. A `CHUNK_BYTES` or `ACK_EVERY_BYTES` above `WINDOW_BYTES` fails every request, `/v1/health` included, and the health check triggers the rollback.

## Rollback

The job rolls back by itself in step 7 of the deploy job. It cannot when the Worker was not deployed in the run, when this is the first deploy, or when the live Worker did not answer a healthy `/v1/health` beforehand. The first deploy has no rollback target and warns. Later deploys have one and have not needed it. The rollback itself has never run.

## Deploying by hand

Caution: use this only when the job cannot run. Put the real database ID in `wrangler.toml` in a local copy only and never commit it. With the Cloudflare credentials in the environment (`d1`, `deployments` and `rollback` go to wrangler through `npx --yes wrangler`, which fetches it from npm when run):

```bash
uv run pywrangler d1 migrations apply culvert --remote --force
uv run pywrangler deploy
uv run pywrangler deployments status --json
uv run pywrangler rollback <version-id> --yes -m "reason"
curl -s https://relay.example.com/v1/health
```
