# aiostudiolive

[![CI](https://github.com/switch180/aiostudiolive/actions/workflows/ci.yml/badge.svg)](https://github.com/switch180/aiostudiolive/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/aiostudiolive)](https://pypi.org/project/aiostudiolive/)
[![Docs](https://img.shields.io/badge/docs-github.io-blue)](https://switch180.github.io/aiostudiolive/)

An asyncio Python client for **PreSonus StudioLive Series III** digital mixers, using their native network protocol (UCNet, TCP port 53000). It is the library behind the [ha-presonus-studiolive](https://github.com/switch180/ha-presonus-studiolive) Home Assistant integration.

> Not affiliated with or endorsed by PreSonus Audio Electronics or Fender. "StudioLive" and "Universal Control" are their trademarks.

- **Pure stdlib**: no runtime dependencies. Python 3.13+, fully typed.
- **Live state**: the full console state is mirrored locally, and changes from Universal Control, UC Surface or the console itself arrive as callbacks.
- **Robust**: TCP stream reassembly, bounds-checked parsers, zip-bomb guard, keepalive, and reconnect with backoff.

```python
import asyncio
from aiostudiolive import StudioLiveClient


async def main():
    mixer = StudioLiveClient("10.0.1.42")
    await mixer.connect()
    print(mixer.model, mixer.channel_name("aux/ch5"), mixer.get_volume_db("aux/ch5"))
    await mixer.set_mute("aux/ch5", False)  # unmute Aux 5 (and its linked partner)
    await mixer.step_volume_db("aux/ch5", +1.0)  # fader up 1 dB
    await mixer.close()


asyncio.run(main())
```

## Terminology

| Term | Path | Notes |
|---|---|---|
| Volume (fader level) | `aux/ch5/volume`, `main/ch1/volume` | Position 0..1. `aiostudiolive.taper` converts to and from dB. |
| Mute | `<channel>/mute` | Linked stereo pairs mirror each other on the console. |
| Preamp gain | `line/chN/preampgain` | 0..1 over the console range (0–60 dB on a 24R). Analog sources only. |
| Digital gain | `line/chN/digitalgain` | Used when the input source is digital (`diggainactive`). |
| Send level | `line/chN/aux5` | A channel's level into Aux 5. `assign_aux5` turns the send on or off. |

Full docs: https://switch180.github.io/aiostudiolive/

## Credits

The protocol reverse-engineering comes from [featherbear/presonus-studiolive-api](https://github.com/featherbear/presonus-studiolive-api) (MIT) and fixes from its forks: sandinak, BHMSD-bdailey, duncte123 and JoelLogan. This is an independent Python implementation. Behavior was verified against a StudioLive 24R running firmware 3.4.

## License

MIT
