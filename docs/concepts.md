# Concepts

## Paths

Every control is addressed by a path made of a channel prefix and a parameter:

| Channel | Prefix | Count on a 24R |
|---|---|---|
| Inputs | `line/chN` | 32 |
| Aux (FlexMix) buses | `aux/chN` | 16 |
| FX buses | `fxbus/chN` | 4 |
| Subgroups | `sub/chN` | 4 |
| Main | `main/ch1` | 1 |
| DCA groups | `filtergroup/chN` | 24 |
| Returns, FX returns, talkback | `return/chN`, `fxreturn/chN`, `talkback/ch1` | 3, 4, 1 |

`client.channel_count("aux")` reads the counts from the console.

## Volume vs gain

These are different controls. Don't mix them up:

| Concept | Path | Value | Helper |
|---|---|---|---|
| **Volume**: the fader level | `<ch>/volume` | 0..1 position | `set_volume`, `set_volume_db`, `step_volume_db`, `fade` |
| **Mute** | `<ch>/mute` | bool | `set_mute`, `toggle_mute` |
| **Preamp gain**: input gain staging | `line/chN/preampgain` | 0..1 of the range in `state.ranges` (0–60 dB) | `set_preamp_gain` |
| **Digital gain** | `line/chN/digitalgain` | 0..1 | `set_value` |
| **Send level**: a channel into a bus | `line/chN/auxM` | 0..1 | `set_send_level` |
| **Send on/off** | `line/chN/assign_auxM` | bool, true = sent | `set_send_enabled` |

Preamp gain only takes effect when the input source is analog (`inputsrc` = 0). For digital sources (network or USB), `diggainactive` is 1 and `digitalgain` applies instead. A write to `preampgain` on a digital source is accepted but not kept.

## Linked (stereo) pairs

When `aux/ch5/link` is set, aux 5 and 6 behave as one stereo bus: the console applies a write to either side to both and echoes both. The client doesn't need to write both sides.

## Fader levels in dB

`set_volume_db`, `get_volume_db` and `step_volume_db` convert between dB and fader position for you (−84 dB is the bottom of the fader, +10 dB the top). `aiostudiolive.taper` exposes the conversion functions.

## Access code

The console state includes `permissions/access_code` in plain text. The library never logs it, and `State.redacted()` masks it. A console with all `permissions/*` flags off accepts control without the code.
