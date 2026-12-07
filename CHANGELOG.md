# Changelog

## Unreleased

- Repository automation: the upstream watcher now verifies Copilot assignment and labels issues `copilot` when the Actions token can't assign the agent.

## 0.1.0 (2026-12-07)

- Security hardening after review: bounded decompression and decoding (off the event loop), validated chunk reassembly, a malformed packet never ends the session, no background reconnect after a failed first connect, type-checked console values (`get_float`).
- Live level meters (`subscribe_meters`).

## 0.1.0a1

- First alpha.
  - Asyncio client: full console state, live updates, keepalive, and auto-reconnect.
  - Live level meters (`subscribe_meters`).
  - Mute, fader volume (position and dB), send level and on/off, preamp gain, project/scene recall, and file listing.
  - Discovery of consoles from their UDP broadcasts.
