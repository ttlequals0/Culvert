# Releasing

[< Docs index](README.md) | [Project README](../README.md)

There is one channel: every merge to `main` that passes the checks deploys, when `CULVERT_DEPLOY_ENABLED` is true ([DEPLOYMENT.md](DEPLOYMENT.md)).

## Versions

| Version | Where it lives | Changes when |
|---|---|---|
| Server version | `__version__` in `backend/app/version.py`, equal to `version` in `pyproject.toml` | A release. The deploy health check compares with it. |
| [Contract version](glossary.md#contract-version) | `CONTRACT_VERSION` in `backend/app/contract.py`, stated once in `contract/README.md`, and in `contract/openapi.json`, `contract/fixtures/index.json`, and every fixture | A frame or a route MinusPod calls changes ([versioning rules](../contract/protocol.md#versioning)) |
| Admin contract version | `ADMIN_CONTRACT_VERSION` in `backend/app/contract.py`, in `contract/admin-openapi.json` | The admin routes change. It never changes the contract version. |

A test pins that the contract versions agree. Adding a description of existing behavior to a document does not change the contract version.

## Per-release flow

1. On a branch off `main`, bump `__version__` and `pyproject.toml`, and add a section to [CHANGELOG.md](../CHANGELOG.md). It lists server versions, and the contract version is separate.
2. Run `scripts/run_ci_checks.sh` ([CONTRIBUTING.md](CONTRIBUTING.md#tests-and-checks)).
3. Open a pull request. Fix review findings in it.
4. After an explicit instruction to merge, squash-merge to `main`. The `deploy` job migrates, deploys, verifies the version, and rolls back on failure.
5. If the contract changed, MinusPod re-vendors `contract/fixtures` into `tests/fixtures/culvert`, pinned to the Culvert commit SHA on `main`.
