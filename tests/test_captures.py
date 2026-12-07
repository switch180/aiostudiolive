"""Tests replaying sanitized recordings from a StudioLive 24R (firmware 3.4.0)."""

from __future__ import annotations

import asyncio
import zlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from aiostudiolive import MeterFrame, MeterTracker, StudioLiveClient
from aiostudiolive.meters import decode_meter_payload
from aiostudiolive.protocol import FrameReader, decode_pv, parse_datagram
from aiostudiolive.taper import position_to_db
from aiostudiolive.testing import FakeMixer
from aiostudiolive.ubjson import decode

FIXTURES = Path(__file__).parent / "fixtures"


def _hex_lines(name: str) -> list[bytes]:
    return [bytes.fromhex(x) for x in (FIXTURES / name).read_text().split() if x]


def _meter_frames() -> list[MeterFrame]:
    return [decode_meter_payload(parse_datagram(d).payload) for d in _hex_lines("meters_24r.hex")]


def _state_tree() -> dict[str, object]:
    tree = decode(zlib.decompress((FIXTURES / "state_24r_trimmed.zlib").read_bytes()))
    assert isinstance(tree, dict)
    return tree


# --- recorded state ---------------------------------------------------------


@pytest.fixture
async def recorded_mixer() -> AsyncIterator[FakeMixer]:
    m = FakeMixer.from_state(_state_tree(), chunked=True)
    await m.start()
    yield m
    await m.stop()


@pytest.fixture
async def recorded_client(recorded_mixer: FakeMixer) -> AsyncIterator[StudioLiveClient]:
    c = StudioLiveClient("127.0.0.1", recorded_mixer.port)
    await c.connect(timeout=5)
    yield c
    await c.close()


def test_recorded_state_is_sanitized() -> None:
    blob = zlib.decompress((FIXTURES / "state_24r_trimmed.zlib").read_bytes())
    assert b"RA2E" not in blob  # real serial prefix
    tree = _state_tree()
    perms = tree["children"]["permissions"]["values"]  # type: ignore[index]
    assert perms["access_code"] == "00000"


async def test_recorded_state_loads(recorded_client: StudioLiveClient) -> None:
    c = recorded_client
    assert c.model == "StudioLive 24R"
    assert c.serial == "SANITIZED01"
    assert c.channel_name("line/ch3") == "Windows"
    assert c.channel_name("aux/ch5") == "Monitors"
    assert c.channel_name("aux/ch7") == "Sub"
    assert c.is_linked("aux/ch5")
    assert c.is_linked("line/ch1")
    assert c.any_solo is False
    assert c.get_volume_db("main/ch1") == pytest.approx(0.0, abs=0.1)
    assert c.mute_group_name(1)  # named or default label
    assert c.state.redacted()["permissions/access_code"] == "**REDACTED**"


async def test_recorded_solo_follows_linked_input_pair(
    recorded_client: StudioLiveClient,
) -> None:
    c = recorded_client
    await c.set_solo("line/ch1", True)
    async with asyncio.timeout(2):
        while not (c.is_soloed("line/ch2") and c.any_solo):
            await asyncio.sleep(0.01)
    await c.set_solo("line/ch1", False)
    async with asyncio.timeout(2):
        while c.any_solo or c.is_soloed("line/ch2"):
            await asyncio.sleep(0.01)


# --- recorded meters -----------------------------------------------------------


def test_recorded_meters_decode() -> None:
    frames = _meter_frames()
    assert [f.stream for f in frames] == ["levl", "levl", "levl", "redu", "rtan"]
    lev = frames[1]
    line = lev.line_levels_dbfs()
    assert len(line) == 32  # every input channel, including 29-32
    for ch in (3, 4, 31, 32):  # program on Windows and the monitor returns
        assert line[ch] > -60
    assert line[1] == -120.0
    aux = lev.aux_levels_dbfs()
    assert aux[1] == -120.0
    assert aux[3] > -50
    assert aux[4] > -50
    assert aux[7] > -90  # sub feed
    main = lev.main_levels_dbfs()
    assert set(main) == {1, 2}
    assert main[1] == pytest.approx(line[3], abs=1.5)  # main carries the Windows pair
    paths = lev.by_path()
    assert paths["main/ch1/L"] == main[1]
    assert "aux/ch7" in paths


def test_recorded_reduction_and_rta() -> None:
    frames = _meter_frames()
    redu = frames[3].reduction_raw(1)
    assert redu is not None
    assert len(redu) == 20
    assert frames[3].by_path() == {}
    assert frames[4].stream == "rtan"
    assert len(frames[4].values) == 100


def test_tracker_window_peak_and_bounded_memory() -> None:
    frames = [f for f in _meter_frames() if f.stream == "levl"]
    tracker = MeterTracker()
    for f in frames:
        tracker.feed(f)
    size = tracker.size
    for _ in range(200):  # 10 s at 20 Hz
        for f in frames:
            tracker.feed(f)
    assert tracker.size == size  # independent of frame count
    for f in frames:
        for path, db in f.by_path().items():
            assert (tracker.peak_dbfs(path) or -999) >= db
    assert tracker.peak_dbfs("main/ch1") == max(
        tracker.peak_dbfs("main/ch1/L") or -999, tracker.peak_dbfs("main/ch1/R") or -999
    )
    assert tracker.pair_peak_dbfs("line/ch3", "line/ch4") is not None
    snap = tracker.snapshot()
    assert "aux/ch7" in snap
    assert tracker.peak_dbfs("aux/ch7") is None  # new window
    assert tracker.latest_dbfs("aux/ch7") is not None


async def test_recorded_meter_datagrams_reach_subscriber(
    recorded_client: StudioLiveClient, recorded_mixer: FakeMixer
) -> None:
    got: list[MeterFrame] = []
    await recorded_client.subscribe_meters(got.append)
    async with asyncio.timeout(2):
        while not recorded_mixer.meter_targets:
            await asyncio.sleep(0.01)
    for d in _hex_lines("meters_24r.hex"):
        recorded_mixer.send_datagram(d)
    async with asyncio.timeout(2):
        while len(got) < 5:
            await asyncio.sleep(0.01)
    assert {f.stream for f in got} == {"levl", "redu", "rtan"}


# --- recorded fader drag ----------------------------------------------------------


def _drag_values(chunk: int | None) -> list[tuple[str, float, bytes]]:
    stream = b"".join(_hex_lines("fader_drag_24r.hex"))
    reader = FrameReader()
    pieces = (
        [stream] if chunk is None else [stream[i : i + chunk] for i in range(0, len(stream), chunk)]
    )
    return [decode_pv(p.payload) for piece in pieces for p in reader.feed(piece) if p.code == "PV"]


@pytest.mark.parametrize("chunk", [None, 1, 7, 64, 1500])
def test_recorded_fader_drag_reassembles_identically(chunk: int | None) -> None:
    assert _drag_values(chunk) == _drag_values(None)


def test_recorded_fader_drag_values() -> None:
    values = _drag_values(None)
    assert len(values) >= 40
    for key, value, flags in values:
        assert key == "line/ch1/volume"
        assert 0.0 <= value <= 1.0
        assert flags == b"\x00\x00"
        assert abs(value * 171 - round(value * 171)) < 0.01  # Universal Control's fader steps
        assert -84.0 <= position_to_db(value) <= 10.0
