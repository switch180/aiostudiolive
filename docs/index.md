# aiostudiolive

An asyncio Python client for **PreSonus StudioLive Series III** digital mixers, using their native network protocol (UCNet, TCP port 53000).

- Stdlib only, Python 3.13+, fully typed.
- Mirrors the whole console state and pushes changes made anywhere: Universal Control, UC Surface, or the console itself.
- Built for [Home Assistant](https://github.com/switch180/ha-presonus-studiolive), and usable on its own.

```bash
pip install aiostudiolive
```

!!! note
    Not affiliated with or endorsed by PreSonus Audio Electronics or Fender.
    The protocol knowledge comes from
    [featherbear/presonus-studiolive-api](https://github.com/featherbear/presonus-studiolive-api)
    and its contributors. Behaviour is verified against a StudioLive 24R running firmware 3.4.
