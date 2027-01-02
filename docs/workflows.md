# Workflows

[< Docs index](README.md) | [Project README](../README.md)

This page shows the main flows through the relay as diagrams. Each section links to the page that specifies the behavior.

## Contents

- [Overview](#overview)
- [Register and connect](#register-and-connect)
- [Listener request](#listener-request)
- [Slow listeners and large bodies](#slow-listeners-and-large-bodies)
- [Limits and endings](#limits-and-endings)
- [Usage and alerts](#usage-and-alerts)

## Overview

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-overview-dark.svg">
  <img alt="A podcast app requests a feed from the Worker, which hands the request to the Durable Object. The object sends it as a req frame down the WebSocket that the MinusPod or Audicle instance opened and returns the instance's response." src="images/wf-overview-light.svg">
</picture>

The instance opens the only connection, outward, and the relay serves listeners over it. The Worker rejects unknown, expired, and banned tokens without waking a Durable Object. See [request path](how-it-works.md#request-path).

## Register and connect

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-connect-dark.svg">
  <img alt="An instance connect passes the scheme check, kill switch, header check, secret check, and limit check. Each stage can reject with a status and an X-Culvert value before the relay accepts the socket with 101 and sends ready." src="images/wf-connect-light.svg">
</picture>

An unseen token registers on its first authenticated connect, and every later connect must present the same secret. The statuses and `X-Culvert` values are listed in [protocol.md](../contract/protocol.md#connect), and the registration rules are covered in [registration](how-it-works.md#registration).

## Listener request

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-listener-dark.svg">
  <img alt="The Worker checks a listener request for path and token hash and hands it to the Durable Object, which sends it to the instance as a req frame. The instance responds with a res frame and body frames, and the response returns to the podcast app. The diagram lists the rejections each stage can return." src="images/wf-listener-light.svg">
</picture>

The Worker makes a single D1 read and no write per request. The object assigns a stream, sends a `req` frame, and returns the response as the body frames drain. The frames are specified in [protocol.md](../contract/protocol.md#frames), the responses in [listener responses](../contract/protocol.md#listener-responses), and the flow-control rule in [streams and flow control](how-it-works.md#streams-and-flow-control).

## Slow listeners and large bodies

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-slow-listener-dark.svg">
  <img alt="The Worker holds the listener's connection for a body of unknown length or above 1 MiB and pipes it through a stream of its own. A second request to the Durable Object is answered when the stream ends, and the Worker cuts the body only if the ending failed." src="images/wf-slow-listener-light.svg">
</picture>

A response is watched if its body has an unknown length or a declared length above 1 MiB. The object marks it with an internal identity header, and the Worker pipes the body to the listener via a stream of its own. A second request to the object is answered when the stream ends, and the Worker cuts the body if the ending failed, so the object can hibernate. See [slow listeners and large bodies](design.md#slow-listeners-and-large-bodies).

## Limits and endings

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-endings-dark.svg">
  <img alt="A table of eight ways a stream ends, with what the listener and the instance see for each: complete, listener gone, stalled, idle, lifetime cap, socket lost, over limit, and kill switch." src="images/wf-endings-light.svg">
</picture>

A stream ends when the response completes, when the listener leaves, or when a timer, a lost socket, a limit, or the kill switch stops it. The causes are listed in [troubleshooting](troubleshooting.md#close-codes-and-stream-cancels), and the settings in [limits](how-it-works.md#limits) and [environment variables](environment-variables.md).

## Usage and alerts

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-usage-dark.svg">
  <img alt="Each Durable Object retains usage counters and flushes them to D1 from its alarm. An hourly Worker cron sums the day's rows, compares them with the daily caps, and sends signed webhook notices." src="images/wf-usage-light.svg">
</picture>

Counters remain in the object until the alarm flushes them to D1. The hourly cron compares the day's totals with the caps and sends webhooks. See [the alarm](how-it-works.md#the-alarm) and [webhooks](operations.md#webhooks).

## Regenerating

```
uv run python scripts/generate_workflow_diagrams.py
```

`scripts/generate_workflow_diagrams.py` writes a light and a dark SVG per diagram to `docs/images/`. A rerun with no change leaves the files byte-identical.
