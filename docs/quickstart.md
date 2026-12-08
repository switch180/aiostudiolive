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

## DCA groups

```python
dca = mixer.dca(3)  # DCA groups 1-24 work with the volume, mute and solo methods
await mixer.set_volume_db(dca, -6.0)
await mixer.set_mute(dca, True)
print(mixer.dca_name(3))
```

When the console mutes or unmutes everything at once, `is_muted()` follows for every channel.

## Routing and Fat Channel

```python
await mixer.set_main_assign("line/ch3", False)  # take it out of the main mix
await mixer.set_subgroup_assign("line/ch3", "A", True)  # subgroups A-D

await mixer.set_fat_channel("line/ch3", "comp", True)  # "gate", "comp", "eq", "limiter"
await mixer.set_high_pass_hz("line/ch3", 80)  # None switches the filter off
print(mixer.get_pan("line/ch3"), mixer.get_send_pan("line/ch3", 5))  # 0 left .. 1 right
```

Methods raise `ValueError` for blocks or routes a channel doesn't have (buses have no gate, and only inputs and returns route to main and subgroups).

## Master section and SD recorder

```python
await mixer.set_solo_level(0.5)  # 0..1 position
print(mixer.get_monitor_level(), mixer.talkback_on)
print(mixer.recorder_status, mixer.is_recording, mixer.recorder_warnings)
```

## Scenes

```python
projects = await mixer.list_files("presets/proj")
scenes = await mixer.list_scenes("01.Show.proj")  # empty slots are listed too
file = await mixer.store_scene("01.Show.proj", "Late set")  # first empty slot
await mixer.recall_scene("01.Show.proj", "02.Late set.scn")
print(mixer.loaded_project, mixer.loaded_scene)
```

Recalling a scene changes the whole console. `store_scene` only uses empty slots; it refuses a slot that holds a scene.

## Connection health and firmware

```python
rtt = await mixer.ping()  # seconds; raises TimeoutError if the console doesn't answer
print(mixer.connection_state, mixer.last_disconnect_reason, mixer.reconnect_attempts)
print(mixer.connected_since, mixer.last_rx, mixer.seconds_since_traffic, mixer.last_rtt)
print(mixer.firmware, mixer.firmware_date, mixer.firmware_version_tuple >= (3, 4))
```

Poll `ping()` gently (every 30 s or more); the other values cost nothing to read. `last_disconnect_reason` is a `DisconnectReason`: `no_reply`, `refused`, `unreachable` or `closed_by_peer`.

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

## Discovery and meters on Windows

Discovery and meters need inbound UDP; the control connection doesn't. If `discover()` finds nothing or the meter callback never fires on Windows:

- Discovery listens on UDP 47809. Meters arrive on the port `subscribe_meters()` registers, a random free port unless you pass `local_port`. Pass a fixed `local_port` if you want a firewall rule scoped to that one port; otherwise allow inbound UDP by program.
- Allow inbound UDP from the console's address or subnet (not just your PC's own subnet) for the **base** `python.exe`, the interpreter a virtual environment was created from. A venv's `Scripts\python.exe` is only a launcher, so a firewall rule on it doesn't match.
- Check the network profile. Rules created from Windows' "allow access" prompt often apply to Private networks only, and on managed PCs Group Policy can turn off local firewall rules for a profile. Setting the network to Private, or making the rule apply to the active profile, fixes the first; if Group Policy blocks local rules, ask IT to add the rule by policy.
- Broadcast discovery only reaches consoles on the same subnet or VLAN. Across VLANs, connect by IP (`StudioLiveClient(host)`, TCP 53000): the control connection needs no inbound rule, but meters still need inbound UDP allowed from the console's address or subnet.

## Connection lifecycle

- `connect()` raises `CannotConnect` if the console doesn't answer within 15 s.
- Once connected, the client sends a keepalive every second. If nothing arrives for 5 s, it reconnects with exponential backoff (2 s up to 30 s). A console that accepts the connection but never sends its state counts as a failed attempt, and the backoff keeps growing.
- Logging: retries are logged at DEBUG, the first failed reconnect once at WARNING, and recovery at INFO (with the outage length and number of attempts).
- `on_connection(cb)` reports connection changes.
- `close()` unsubscribes and stops reconnecting.
