# Contract

The wire protocol between MinusPod and Culvert, and the HTTP routes Culvert serves.

Nothing is published here yet. The protocol is described in
[docs/design.md](../docs/design.md), section 4. Phase 0 of
[the build plan](../docs/build-plan.md) adds:

- the frame specification (types, fields, error codes, limits)
- `openapi.json` for the HTTP routes
- `fixtures/`, replayed by MinusPod's fake relay and by Culvert's own tests

MinusPod vendors `fixtures/` into its `tests/fixtures/culvert`, with the Culvert commit SHA (on main) recorded beside it, the same way it vendors AdSieve's fixtures. A contract change is re-vendored in step.

## Versioning

The contract has its own semantic version, separate from the server version in
`backend/app/version.py`. Culvert reports it at `GET /v1/contract` and in the
`ready` frame.

MinusPod pins a version and checks it strictly, by the same rule it uses for
AdSieve: the major must match and the relay's minor must be equal or newer.
On a mismatch MinusPod pauses Culvert and reports that the relay version is
not supported.
