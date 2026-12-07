from __future__ import annotations

import asyncio
import struct

import pytest

from aiostudiolive import StudioLiveClient
from aiostudiolive.meters import MeterFrame, decode_meter_payload, to_dbfs
from aiostudiolive.protocol import ProtocolError
from aiostudiolive.testing import FakeMixer


def _payload(values: list[int], records: list[tuple[int, int, int, int]]) -> bytes:
    out = (
        b"levl\x00\x00" + struct.pack("<H", len(values)) + struct.pack(f"<{len(values)}H", *values)
    )
    out += bytes([len(records)]) + b"".join(struct.pack("<BBHH", *r) for r in records)
    return out


def test_decode_and_sections() -> None:
    frame = decode_meter_payload(_payload([65535, 0, 6553, 1], [(0, 0, 0, 2), (0, 6, 2, 2)]))
    assert frame.stream == "levl"
    assert frame.section(0, 6) == [6553, 1]
    assert frame.section(4, 0) is None
    assert frame.line_levels_dbfs()[1] == 0.0  # default: input (tap 0)
    levels = frame.line_levels_dbfs(tap=6)
    assert levels[1] == pytest.approx(-20.0, abs=0.01)
    assert to_dbfs(0) == -120.0
    assert to_dbfs(65535) == 0.0


@pytest.mark.parametrize(
    "payload",
    [
        b"levl",
        b"xxxx\x00\x00\x01\x00\x00\x00\x00",
        b"levl\x00\x00\xff\xff",
        _payload([1, 2], [(0, 0, 1, 5)]),
        _payload([1, 2], [(0, 0, 0, 2)])[:-3],
    ],
)
def test_decode_rejects_malformed(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        decode_meter_payload(payload)


async def test_subscribe_meters_end_to_end(client: StudioLiveClient, mixer: FakeMixer) -> None:
    frames: list[MeterFrame] = []
    port = await client.subscribe_meters(frames.append)
    assert port > 0
    async with asyncio.timeout(2):
        while not mixer.meter_targets:
            await asyncio.sleep(0.01)
    mixer.send_meters([65535, 32768, 0])
    async with asyncio.timeout(2):
        while not frames:
            await asyncio.sleep(0.01)
    assert frames[0].line_levels_dbfs()[2] == pytest.approx(-6.02, abs=0.01)
    await client.unsubscribe_meters()
