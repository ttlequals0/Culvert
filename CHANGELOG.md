# Changelog

All notable changes to the server are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The wire protocol
has its own version, in `contract/README.md`.

## [Unreleased]

### Added

- Logo and icon in `assets/`, in light and dark versions, shown at the top of the README.
- Takedown request form, and the privacy and acceptable-use pages in `docs/`, written ahead of the build.
- Build plan in `docs/build-plan.md`.
- Design plan in `docs/design.md`.
- Agreed defaults for limits, retention and identity lengths in `backend/app/config.py`, pinned by tests.

### Removed

- Template files that a Cloudflare Worker does not use: the React frontend, Docker and Compose files, nginx and supervisor configuration, Alembic, SQLAlchemy models and the FastAPI application.
