# Changelog

## 0.2.0 (2026-12-07)

- Solo: `set_solo`, `toggle_solo`, `is_soloed` and the console-wide `any_solo` indicator. Raises `ValueError` for channel kinds without solo (main, FX buses, talkback).
- Mute groups 1-8: `set_mute_group`, `is_mute_group_active`, `mute_group_name`.
- Meters:
  - Input levels default to the input measurement point, so all 32 channels are covered.
  - New: `aux_levels_dbfs`, `main_levels_dbfs`, `by_path`, `reduction_raw`.
  - `MeterTracker` keeps a bounded per-path peak, for once-a-second consumers.
- `aiostudiolive.smoothing`: `MeterSmoother` (meter display ballistics) and `WriteCoalescer` (latest-value-wins rate limiting for fader drags).
- Test fixtures recorded from a StudioLive 24R (sanitized) and replayed in CI. `FakeMixer` now mirrors linked pairs of any channel kind and updates the solo indicator.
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
