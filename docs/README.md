# Culvert documentation

Start with the [project README](../README.md), then use these pages for details.

## Contents

### Run a relay

- [Installation](installation.md) - requirements and the first deployment on Cloudflare, step by step, and running your own relay for MinusPod
- [Deployment](DEPLOYMENT.md) - the deploy job, upgrades, rollback, and deploying by hand
- [Configuration](configuration.md) - where settings live, changing a var, provisional limits, moving to a paid plan
- [Environment variables](environment-variables.md) - every Worker var and secret with its default, unit, and meaning
- [Operations](operations.md) - monitoring, per-instance limits, the kill switch, bans and takedowns, webhooks, rotating secrets, logs, data loss
- [Troubleshooting](troubleshooting.md) - what a listener, an instance, and an operator see, by symptom

### Understand it

- [How it works](how-it-works.md) - the request path, identity, registration, wake and sleep, streams, limits, bans, expiry, the alarm
- [Workflows](workflows.md) - diagrams of the overview, connect, listener request, slow listener, stream endings, and usage flows
- [Design](design.md) - decisions and their reasons, the MinusPod changes, alternatives, open items
- [Security](security.md) - the trust model, what can see traffic, secrets, which store wins, hardening
- [Limitations](limitations.md) - scope, free-plan caps, known gaps
- [Glossary](glossary.md) - terms used in these docs

### Integrate

- [API](api.md) - the listener, connect, and admin surfaces, with links to the contract
- [Contract](../contract/README.md) - the wire protocol, OpenAPI documents, fixtures, and contract versioning
  - [Protocol](../contract/protocol.md) - frames, close codes, error codes, limits, and flow control
  - [Fixtures](../contract/fixtures/README.md) - one transcript per scenario

### Policies

- [Privacy and retention](privacy.md) - what the relay sees, stores, and logs, and for how long
- [Acceptable use](acceptable-use.md) - what the relay is for, limits and bans, complaints

### Project

- [Contributing](CONTRIBUTING.md) - local Worker, checks, the smoke test, pull requests
- [Releasing](releasing.md) - versions and the release flow
- [Migrations](../migrations/README.md) - the D1 migration files and their rules
- [Build plan](build-plan.md) - the order of work for this repository and MinusPod
- [Status](status.md) - what is built, what is verified, measurements
- [Integration audit, 2026-12-21](audit-2026-12-21.md) - fixes, test results, and remaining runtime checks
- [Changelog](../CHANGELOG.md)

[< Project README](../README.md)
