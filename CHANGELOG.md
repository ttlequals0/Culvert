# Changelog

All notable changes to the server are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The wire protocol
has its own version, in `contract/README.md`.

## [Unreleased]

### Added

- The relay refuses a listener request with 429, `X-Culvert: limited` and `Retry-After: 5` when the instance already has `maxStreams` streams open, before any request reaches the app.
- Every listener response, the origin's and the relay's own, carries `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`, because all instances share one origin.

- Relay skeleton, not yet deployed: a Python Worker and a Durable Object per instance that accept the instance's hibernating WebSocket, register a token on its first authenticated connect, and relay GET and HEAD requests as streams, with status and allowlisted header pass-through, `ack`, `cancel`, and the 404, 405, 410, 502, 503 and 504 answers from the design.
- `GET /v1/health` and `GET /v1/contract`, reporting the server and contract versions.
- D1 `instances` table and migration. The Worker answers an unknown token 404 and a tombstoned one 410 from one primary-key read, without waking a Durable Object.
- `wrangler.toml` with the Durable Object binding, D1 binding with a placeholder ID, limit and retention vars, and app log lines on with invocation logs and traces off.
- `scripts/smoke_worker.py`, run in CI on every pull request: a local Worker, a stand-in instance and a multi-megabyte byte-identical relay.
- `deploy` job on main, with version recording, D1 and Durable Object migrations, a deployed-version check and rollback. It stays off until `CULVERT_DEPLOY_ENABLED` is set.
- `scripts/zone_setup.py`, which sets the zone's Cache Rule and Always Use HTTPS, with `--dry-run` and `--check`.
- Tests that replay the contract fixtures, and guards that the listener path imports only the standard library, that nothing calls the Cache API, and that no log call carries a request detail.
- Logo and icon in `assets/`, in light and dark versions, shown at the top of the README.
- Takedown request form, and the privacy and acceptable-use pages in `docs/`.
- Build plan in `docs/build-plan.md`.
- Design plan in `docs/design.md`.
- Defaults for limits, retention and identity lengths in `backend/app/config.py`, pinned by tests.
- Contract 0.1.0 in `contract/`: frame specification, OpenAPI document and fixture transcripts, checked by tests.

### Changed

- A listener whose request is waiting for a response when the instance's socket drops or is replaced gets 503 `offline`.
- Design and build plan updated: checked against MinusPod 2.104.31, and unknown addresses are answered from D1 without waking a Durable Object.
- Relay work merges and deploys in stages, one pull request per phase, and MinusPod vendors the contract fixtures pinned to a Culvert commit.

### Removed

- Template files that a Cloudflare Worker does not use: the React frontend, Docker and Compose files, nginx and supervisor configuration, Alembic, SQLAlchemy models and the FastAPI application.
