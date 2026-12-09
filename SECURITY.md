# Security

Lenny runs Claude Code on your Mac with full permissions, so security bugs matter here.

## Supported versions

Security fixes go into the latest release. Please update before reporting.

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |
| < 0.1   | No        |

## Report a problem

Please don't open a public issue for a security bug. Use GitHub's private
[Report a vulnerability](https://github.com/helloooproject/lenny-mac/security/advisories/new) form instead.
Say what you found, how to reproduce it, and what it lets an attacker do.
You'll be credited in the advisory unless you'd rather not be.

## What's in scope

- Anything that lets a web page, another user or another machine reach Lenny's local server
  (`server.py`, port 8181) or make him act.
- Reading files through the server, command or argument injection, leaking the ElevenLabs key.
- The Mac app (`tools/LennyApp.swift`) loading or bridging to something it shouldn't.

## Known limits (not bugs)

- Claude Code runs with `bypassPermissions` and your logged-in Chrome. A web page, file or email
  he reads can try to talk him into acting as you (prompt injection). The deny rules are speed bumps,
  not a sandbox.
- Any program already running on your Mac as you can talk to his local server.
