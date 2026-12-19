# Contract

The wire protocol between MinusPod and Culvert, and the HTTP routes Culvert serves.

Current contract version: 0.1.0

| Path | Holds |
|---|---|
| [protocol.md](protocol.md) | The frame specification: types, fields, close and error codes, limits, flow control |
| [openapi.json](openapi.json) | The HTTP routes: `/v1/connect`, `/r/{token}/{path}`, `/v1/contract`, `/v1/health` |
| [fixtures/](fixtures/) | One JSON transcript per scenario, replayed by MinusPod's fake relay and by Culvert's own tests |

The design behind it is in [docs/design.md](../docs/design.md), section 4.

MinusPod vendors `fixtures/` into its `tests/fixtures/culvert`, with the Culvert commit SHA (on main) recorded beside it, the same way it vendors AdSieve's fixtures. A contract change is re-vendored in step.

## Versioning

The contract has its own semantic version, separate from the server version in
`backend/app/version.py`. Culvert reports it at `GET /v1/contract` and in the
`ready` frame.

MinusPod pins a version and checks it strictly, by the same rule it uses for
AdSieve: the major must match and the relay's minor must be equal or newer.
On a mismatch MinusPod pauses Culvert and reports that the relay version is
not supported.
