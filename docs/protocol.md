# Protocol notes (UCNet)

Reverse-engineered by the featherbear/presonus-studiolive-api project and verified against a 24R. All integers are little-endian unless noted.

## Framing

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `55 43 00 01` (`UC\0\1`) |
| 4 | 2 | number of bytes that follow (code + C-bytes + payload) |
| 6 | 2 | ASCII message code |
| 8 | 4 | "C-bytes" connection identity (`68 00 65 00` from clients) |
| 12 | n | payload |

## Message codes

| Code | Meaning | Payload |
|---|---|---|
| `JM` | JSON | u32 length + UTF-8 JSON |
| `PV` | parameter value | `key\0` + 2 flag bytes + f32 |
| `PS` | parameter string | `key\0` + 2 bytes + string + `\0` |
| `PC` | parameter colour | `key\0` + 2 bytes + RGBA |
| `ZB` | full state | 4 bytes + zlib(UBJSON) |
| `CK` | chunked state | 4 bytes + u32 offset, u32 total, u32 size + data |
| `MS` | fader positions | `fdrs`, u16 count, u16 values (/65535), group descriptors |
| `KA` | keepalive | empty |
| `FR`/`FD` | file request / data | u16 BE id + `List<path>` / chunked JSON |
| `UM` | register a UDP meter port | u16 port |
| `DA` | discovery broadcast (UDP 47809) | model, `AUD`, serial, name |

## Session

1. Connect to TCP 53000 and send `JM {"id":"Subscribe", ...}`.
2. The console replies `JM {"id":"SubscriptionReply"}` and sends the whole state as `ZB` (or `CK` chunks).
3. Changes arrive as `PV`/`PS`/`PC`. Bus and main fader moves arrive as `MS fdrs` packets.
4. The client sends `KA` plus an `FR "Ftbr"` probe every second. The console answers with `FD`.

## Verified on a StudioLive 24R (firmware 3.4.0)

- Writing `aux/ch5/mute` on the linked pair 5/6 also mutes ch6 and echoes `PV aux/ch6/mute`.
- Writing `aux/chN/volume` is echoed as an `MS fdrs` packet (16-bit resolution).
- Send-level writes (`line/chN/auxM`) are echoed as `PV`.
- `preampgain` writes take effect only on analog inputs.
- Subscribing and writing needed no access code while all `permissions/*` flags were off.
