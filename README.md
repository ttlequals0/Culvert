<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo.svg" alt="Culvert" width="440">
  </picture>
</p>

# Culvert

Culvert is a pass-through feed relay for
[MinusPod](https://github.com/ttlequals0/MinusPod), a self-hosted tool that
removes ads from podcasts.

Some podcast apps fetch feeds from their own servers, so they cannot reach a
MinusPod instance on a home network. Culvert gives that instance a public feed
address with no open ports and no tunnel. The instance dials out to the relay,
and the relay passes podcast app requests down that connection. It stores no
content.

**Status: design stage.** Nothing is deployed and there is no code to run yet.
The design is in [docs/design.md](docs/design.md) and the order of work, for
both this repo and MinusPod, is in [docs/build-plan.md](docs/build-plan.md).

## What it does and does not do

- Serves only what a podcast app fetches: feeds, audio, artwork, transcripts and chapters. GET and HEAD only.
- Gives no access to the MinusPod web UI or API.
- Caches nothing and keeps no feed copy. An offline instance answers 503.
- Does not hide traffic from the relay operator. TLS terminates at Cloudflare, so the operator and Cloudflare can see relayed traffic in transit.

## Layout

| Path | What it holds |
|---|---|
| `assets/` | Logo and icon, light and dark, as SVG and PNG |
| `backend/app/` | The Worker's Python package |
| `contract/` | The wire protocol and HTTP contract, with its own version |
| `docs/` | Design and, later, operations and privacy |
| `tests/` | Tests, run by `scripts/run_ci_checks.sh` |

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14.

```bash
scripts/run_ci_checks.sh
```

That runs ruff, black, mypy and pytest, the same list CI runs.

## License

MIT. See [LICENSE](LICENSE).
