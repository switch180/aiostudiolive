# Changelog

## Unreleased

- DCA groups 1-24: `dca(n)` gives the channel id for the existing volume, mute and solo methods; `dca_name(n)`.
- Mute all: `mute_all()` and `unmute_all()`. Channel mute state stays current after a console-wide mute.
- Pan: `set_pan` / `get_pan`, and `set_send_pan` / `get_send_pan` for sends into stereo aux pairs.
- Fat Channel: `set_fat_channel` / `is_fat_channel_on` for gate, compressor, EQ and limiter; high-pass filter by position (`set_high_pass`) or in Hz (`set_high_pass_hz`, `get_high_pass_hz`).
- Routing: `set_main_assign` / `is_main_assigned` and `set_subgroup_assign` / `is_subgroup_assigned` (subgroups A-D).
- Master section: monitor and solo levels, talkback.
- SD recorder: `recorder_record`, `recorder_play`, `recorder_stop`, `is_recording`, `is_playing`, `recorder_status`, record and remaining time, `recorder_warnings`.
- Scenes: `store_scene` (first empty slot or a given slot, waits for the console's confirmation), `recall_scene`, `list_scenes`, `loaded_project`, `loaded_scene`.
- Connection health: `ping()` round-trip time, `last_rtt`, `seconds_since_traffic`.
- Firmware: `firmware_date` and `firmware_version_tuple` (for comparing versions).
- `FakeMixer`: DCAs, routing, Fat Channel, master section and recorder values; scene storing, mute all and recorder transport behave like a 24R. New recordings from a 24R (sanitized) are replayed in tests.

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
