# Quickstart

```python
import asyncio
from aiostudiolive import StudioLiveClient


async def main() -> None:
    mixer = StudioLiveClient("10.0.1.42")
    await mixer.connect()

    print(mixer.model, mixer.firmware)
    print(mixer.channel_name("aux/ch5"), mixer.get_volume_db("aux/ch5"))

    # React to changes made anywhere (console, Universal Control, other clients)
    mixer.on_change(lambda path, value: print("changed", path, value))

    await mixer.set_mute("aux/ch5", True)  # mute Aux 5 (its linked partner follows)
    await mixer.step_volume_db("aux/ch7", -1.0)  # Aux 7 fader down 1 dB
    await mixer.fade("main/ch1", 0.5, duration=2)  # 2-second fade on the main fader

    await mixer.close()


asyncio.run(main())
```

## Solo and mute groups

```python
await mixer.set_solo("line/ch3", True)  # linked partners follow on the console
print(mixer.any_solo)  # True while anything is soloed
await mixer.set_mute_group(1, True)
print(mixer.mute_group_name(1))
```

## Meters

```python
import time

from aiostudiolive import MeterSmoother, MeterTracker

tracker = MeterTracker()  # bounded per-path peaks
smoother = MeterSmoother()  # display ballistics, at most 20 updates/s


def on_meter(frame):
    tracker.feed(frame)
    view = smoother.update(frame.by_path(), time.monotonic())
    if view:
        ...  # push {path: (level_db, peak_db)} to a UI


await mixer.subscribe_meters(on_meter)
peaks = tracker.snapshot()  # e.g. once a second: {"aux/ch7": -23.5, ...}
```

Meter levels arrive about 20 times a second. Don't store them in a database at that rate. Sample `MeterTracker.snapshot()` instead.

## Finding consoles

```python
from aiostudiolive.discovery import discover

for device in await discover(timeout=4):
    print(device.host, device.model, device.serial, device.name)
```

Consoles broadcast on UDP 47809 every few seconds. On a PC that also runs Universal Control, UC holds that port and discovery may find nothing. Enter the host by hand in that case.

## Connection lifecycle

- `connect()` raises `CannotConnect` if the console doesn't answer within 15 s.
- Once connected, the client sends a keepalive every second. If nothing arrives for 5 s, it reconnects with exponential backoff (2 s up to 30 s).
- `on_connection(cb)` reports connection changes.
- `close()` unsubscribes and stops reconnecting.
