# Changelog

All notable changes to the server are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The wire protocol
has its own version, in `contract/README.md`.

## [Unreleased]

### Added

- Logo and icon in `assets/`, in light and dark versions, shown at the top of the README.
- Takedown request form, and the privacy and acceptable-use pages in `docs/`.
- Build plan in `docs/build-plan.md`.
- Design plan in `docs/design.md`.
- Defaults for limits, retention and identity lengths in `backend/app/config.py`, pinned by tests.
- Contract 0.1.0 in `contract/`: frame specification, OpenAPI document and fixture transcripts, checked by tests.

### Changed

- Design and build plan updated: checked against MinusPod 2.104.31, and unknown addresses are answered from D1 without waking a Durable Object.
- Relay work merges and deploys in stages, one pull request per phase, and MinusPod vendors the contract fixtures pinned to a Culvert commit.

### Removed

- Template files that a Cloudflare Worker does not use: the React frontend, Docker and Compose files, nginx and supervisor configuration, Alembic, SQLAlchemy models and the FastAPI application.
