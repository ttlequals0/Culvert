# Acceptable use

[< Docs index](README.md) | [Project README](../README.md)

This covers the relay the project runs at `culvert.minuspod.app`. Someone who runs their own relay sets their own rules.

These rules apply to every server that uses it.

## What the relay is for

Culvert gives your own MinusPod or Audicle server a public feed address, so podcast apps that fetch from their vendor's servers can reach it. It is for your own listening.

- Anyone may use it. There is no sign-up.
- It is offered as is, with no promise of uptime. It runs on a free plan with daily limits that all users share.

## What is not allowed

- Sharing a remote feed address publicly, or handing it out for others to subscribe to. An address is for the person who runs the server and for the people they have deliberately given a [feed key](glossary.md#feed-key) to.
- Using the relay to distribute content you have no right to distribute.
- Trying to use the relay for anything other than podcast feeds. It serves only what a podcast app fetches, and rejects everything else.
- Registering addresses in bulk, or working around a limit or a ban.

## Limits and bans

- Each server has limits on concurrent streams and on daily use. The maintainer may lower them for a server that uses a large share of the daily budget.
- The maintainer may stop relaying for a server that breaks these rules. A banned address responds with an error, and the server's local feeds continue to work.
- Limits are best effort and exist to keep the relay available to everyone.

## Complaints

Use the [takedown request form](https://github.com/ttlequals0/Culvert/issues/new?template=takedown-request.yml), a GitHub issue. The issue is public, so remove `?key=` and everything after it from any feed address you paste.

What the maintainer can and cannot do:

- The relay stores no audio, feeds, or show names, and the show's name is hashed in every address. The maintainer can see content in transit but cannot remove it from the origin server.
- On a valid request the maintainer stops relaying for the reported server. Only a hash of the address's token is retained, so the same address remains blocked.
- The content lives on the server of whoever runs it. The relay has no control over that server.

## Your own relay

The relay is open source. If these rules do not fit, you can deploy your own and point MinusPod or Audicle at it. See [installation](installation.md#run-your-own-relay-for-minuspod).
