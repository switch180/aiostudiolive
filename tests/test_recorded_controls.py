"""Replay sanitized StudioLive 24R recordings (firmware 3.4.0) of control changes.

Each fixture line is ``tx <hex>`` (sent to the console by its own control app) or
``rx <hex>`` (the console's reply), one framed packet per line.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from aiostudiolive import StudioLiveClient
from aiostudiolive.protocol import FrameReader, Packet, decode_json, decode_mute_bitmap, decode_pv
from aiostudiolive.testing import FakeMixer, default_values

FIXTURES = Path(__file__).parent / "fixtures"


def _recording(name: str) -> list[tuple[str, bytes]]:
    out = []
    for line in (FIXTURES / name).read_text().splitlines():
        if line.strip():
            direction, data = line.split()
            out.append((direction, bytes.fromhex(data)))
    return out


def _packets(name: str, direction: str) -> list[Packet]:
    reader = FrameReader()
    return [pkt for d, data in _recording(name) if d == direction for pkt in reader.feed(data)]


async def _settle(cond: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


@pytest.fixture
async def mixer32() -> AsyncIterator[FakeMixer]:
    values = default_values(lines=32, auxes=16)
    for ch in (27, 28):  # a linked input pair, as recorded
        values[f"line/ch{ch}/link"] = 1.0
    m = FakeMixer(values)
    await m.start()
    yield m
    await m.stop()


@pytest.fixture
async def client32(mixer32: FakeMixer) -> AsyncIterator[StudioLiveClient]:
    c = StudioLiveClient("127.0.0.1", mixer32.port)
    await c.connect(timeout=5)
    yield c
    await c.close()


def _recorded_requests(name: str) -> list[tuple[str, float, bytes]]:
    return [decode_pv(p.payload) for p in _packets(name, "tx") if p.code == "PV"]


async def _sent_pvs(mixer: FakeMixer, n: int) -> list[tuple[str, float, bytes]]:
    def pvs() -> list[tuple[str, float, bytes]]:
        return [decode_pv(p.payload) for p in mixer.received if p.code == "PV"]

    await _settle(lambda: len(pvs()) >= n)
    return pvs()


async def test_routing_and_fat_channel_requests_match_recording(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    recorded = _recorded_requests("routing_fat_channel_24r.hex")
    assert [(k, v) for k, v, _ in recorded] == [
        ("line/ch19/comp/on", 1.0),
        ("line/ch19/comp/on", 0.0),
        ("line/ch19/sub1", 1.0),
        ("line/ch19/sub1", 0.0),
        ("line/ch19/filter/hpf", pytest.approx(0.22)),
        ("line/ch19/filter/hpf", 0.0),
        ("line/ch27/lr", 0.0),
        ("line/ch27/lr", 1.0),
    ]
    c = client32
    await c.set_fat_channel("line/ch19", "comp", True)
    await c.set_fat_channel("line/ch19", "comp", False)
    await c.set_subgroup_assign("line/ch19", "A", True)
    await c.set_subgroup_assign("line/ch19", "A", False)
    await c.set_high_pass_hz("line/ch19", 55.0)
    await c.set_high_pass_hz("line/ch19", None)
    await c.set_main_assign("line/ch27", False)
    await c.set_main_assign("line/ch27", True)
    sent = await _sent_pvs(mixer32, len(recorded))
    for (key, value, flags), (rkey, rvalue, rflags) in zip(sent, recorded, strict=True):
        assert key == rkey
        assert value == pytest.approx(rvalue, abs=0.005)
        assert flags == rflags


async def test_routing_echo_updates_linked_partner(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    replies = [data for d, data in _recording("routing_fat_channel_24r.hex") if d == "rx"]
    for data in replies[:-2]:  # through "ch27 off main"; the console echoes the partner first
        await mixer32.send_raw(data)
    await _settle(lambda: not client32.is_main_assigned("line/ch28"))
    assert not client32.is_main_assigned("line/ch27")
    assert not client32.is_fat_channel_on("line/ch19", "comp")
    assert client32.get_high_pass_hz("line/ch19") is None
    for data in replies[-2:]:
        await mixer32.send_raw(data)
    await _settle(lambda: client32.is_main_assigned("line/ch27"))
    assert client32.is_main_assigned("line/ch28")


def test_recorded_mute_bitmap_decodes() -> None:
    bitmaps = [p for p in _packets("mute_all_24r.hex", "rx") if p.code == "MB"]
    assert len(bitmaps) == 2
    first = decode_mute_bitmap(bitmaps[0].payload)
    assert list(first) == ["line"]
    assert first["line"] == [True] * 32
    second = decode_mute_bitmap(bitmaps[1].payload)
    assert {k: len(v) for k, v in second.items()} == {
        "return": 3,
        "fxreturn": 4,
        "talkback": 1,
        "aux": 16,
        "fxbus": 4,
        "sub": 4,
        "main": 1,
    }
    assert all(all(v) for v in second.values())


async def test_recorded_mute_all_then_unmute_all(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    packets = _recording("mute_all_24r.hex")
    split = next(
        i for i, (_, data) in enumerate(packets) if b"mutegroup/alloff" in data
    )  # the unmute-all reply starts here
    for _, data in packets[:split]:
        await mixer32.send_raw(data)
    await _settle(lambda: client32.is_muted("aux/ch16"))
    assert all(client32.is_muted(f"line/ch{n}") for n in range(1, 33))
    assert client32.is_muted("main/ch1")
    for _, data in packets[split:]:
        await mixer32.send_raw(data)
    await _settle(lambda: not client32.is_muted("aux/ch2"))
    assert not any(client32.is_muted(f"line/ch{n}") for n in range(1, 33))


async def test_recorded_recorder_session(client32: StudioLiveClient, mixer32: FakeMixer) -> None:
    replies = [data for d, data in _recording("recorder_24r.hex") if d == "rx"]
    states = []
    for data in replies:
        await mixer32.send_raw(data)
        await asyncio.sleep(0.01)
        states.append(client32.is_recording)
    assert True in states
    await _settle(lambda: not client32.is_recording)
    assert client32.get_float("sdrecorder/transport/stop") == 1.0
    assert client32.recorder_warnings == []  # the console's "0" is not an error


def _store_requests() -> list[dict[str, Any]]:
    return [decode_json(p.payload) for p in _packets("scene_store_24r.hex", "tx") if p.code == "JM"]


async def test_store_scene_request_matches_recording(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    recorded = _store_requests()[-1]
    assert recorded["presetFile"].endswith("/02.SDK test scene.scn")
    mixer32.files["presets/proj"] = [{"name": "01.SDK test.proj", "title": "SDK test"}]
    mixer32.files["presets/proj/01.SDK test.proj"] = [
        {"name": "01.New Scene.scn", "title": "New Scene"},
        {"name": "02._ Empty Location _.scn", "title": "* Empty Location *"},
    ]
    file = await client32.store_scene("01.SDK test.proj", "SDK test scene", slot=2)
    assert file == recorded["presetFile"]
    sent = [decode_json(p.payload) for p in mixer32.received if p.code == "JM"]
    assert sent[-1] == recorded


async def test_recorded_store_confirmation_updates_labels(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    confirmations: list[dict[str, Any]] = []
    client32.on_json(lambda m: confirmations.append(m) if m.get("id") == "StoredPreset" else None)
    for direction, data in _recording("scene_store_24r.hex"):
        if direction == "rx":
            await mixer32.send_raw(data)
    await _settle(lambda: len(confirmations) == 3)
    assert [c["presetType"] for c in confirmations] == ["proj", "scn", "scn"]
    assert client32.loaded_project == "SDK test"
    assert client32.loaded_scene == "SDK test scene"
    assert json.dumps(confirmations[-1]).count("SDK test scene") == 2


async def test_fat_channel_and_solo_level_requests_match_recording(
    client32: StudioLiveClient, mixer32: FakeMixer
) -> None:
    recorded = _recorded_requests("fat_channel_solo_level_24r.hex")
    assert [(k, v) for k, v, _ in recorded] == [
        ("line/ch19/gate/on", 0.0),
        ("line/ch19/gate/on", 1.0),
        ("line/ch19/eq/eqallon", 0.0),
        ("line/ch19/eq/eqallon", 1.0),
        ("line/ch19/limit/limiteron", 1.0),
        ("line/ch19/limit/limiteron", 0.0),
        ("mastersection/solo_level", pytest.approx(0.7489, abs=1e-4)),
        ("mastersection/solo_level", pytest.approx(0.6589, abs=1e-4)),
    ]
    c = client32
    await c.set_fat_channel("line/ch19", "gate", False)
    await c.set_fat_channel("line/ch19", "gate", True)
    await c.set_fat_channel("line/ch19", "eq", False)
    await c.set_fat_channel("line/ch19", "eq", True)
    await c.set_fat_channel("line/ch19", "limiter", True)
    await c.set_fat_channel("line/ch19", "limiter", False)
    await c.set_solo_level(recorded[6][1])
    await c.set_solo_level(recorded[7][1])
    sent = await _sent_pvs(mixer32, len(recorded))
    for (key, value, flags), (rkey, rvalue, rflags) in zip(sent, recorded, strict=True):
        assert key == rkey
        assert value == pytest.approx(rvalue)
        assert flags == rflags
