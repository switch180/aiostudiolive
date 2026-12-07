"""Live level metering: decoded meter frames delivered to a callback (~20 Hz per stream).

Use :meth:`aiostudiolive.StudioLiveClient.subscribe_meters`. ``MeterFrame.line_levels_dbfs()``
returns input channel levels in dBFS keyed by channel number.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import Callable
from dataclasses import dataclass, field

from .protocol import ProtocolError, parse_datagram

FULL_SCALE = 65535
STREAMS = frozenset({"levl", "redu", "rtan"})
MAX_METER_VALUES = 4096


@dataclass(frozen=True, slots=True)
class MeterSection:
    group: int
    tap: int
    offset: int
    count: int


@dataclass(slots=True)
class MeterFrame:
    """One decoded meter datagram."""

    stream: str
    values: list[int]
    sections: list[MeterSection] = field(default_factory=list)

    def section(self, group: int, tap: int) -> list[int] | None:
        """Raw values for ``(group, tap)``, e.g. ``(0, 6)`` = input channels post-fader."""
        for s in self.sections:
            if s.group == group and s.tap == tap:
                return self.values[s.offset : s.offset + s.count]
        return None

    def line_levels_dbfs(self, tap: int = 6) -> dict[int, float]:
        """Input channel levels in dBFS keyed by channel number (``line/ch N``)."""
        vals = self.section(0, tap)
        if vals is None:
            return {}
        return {i: to_dbfs(v) for i, v in enumerate(vals, start=1)}


def to_dbfs(value: int) -> float:
    """Linear u16 meter value to dBFS (-inf reported as -120)."""
    if value <= 0:
        return -120.0
    return max(-120.0, 20.0 * math.log10(value / FULL_SCALE))


def decode_meter_payload(payload: bytes) -> MeterFrame:
    """Decode one meter frame payload."""
    if len(payload) < 8:
        raise ProtocolError("meter frame too short")
    stream = payload[:4].decode("ascii", "replace")
    if stream not in STREAMS:
        raise ProtocolError(f"unknown meter stream {stream!r}")
    (count,) = struct.unpack_from("<H", payload, 6)
    if count > MAX_METER_VALUES:
        raise ProtocolError("meter count too large")
    pos = 8
    end = pos + count * 2
    if len(payload) < end + 1:
        raise ProtocolError("meter frame truncated")
    values = list(struct.unpack_from(f"<{count}H", payload, pos))
    nrec = payload[end]
    pos = end + 1
    sections: list[MeterSection] = []
    for _ in range(nrec):
        if len(payload) < pos + 6:
            raise ProtocolError("meter section table truncated")
        group, tap, offset, n = struct.unpack_from("<BBHH", payload, pos)
        pos += 6
        if offset + n > count:
            raise ProtocolError("meter section out of range")
        sections.append(MeterSection(group, tap, offset, n))
    return MeterFrame(stream, values, sections)


class MeterProtocol(asyncio.DatagramProtocol):
    """Receives meter datagrams from one console and hands decoded frames to a callback."""

    def __init__(self, host: str, callback: Callable[[MeterFrame], None]) -> None:
        self._host = host
        self._callback = callback
        self.frames = 0
        self.errors = 0

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        if str(addr[0]) != self._host:
            return  # only accept meters from the console we subscribed to
        try:
            pkt = parse_datagram(data)
            if pkt.code != "MS":
                return
            frame = decode_meter_payload(pkt.payload)
        except ProtocolError:
            self.errors += 1
            return
        self.frames += 1
        self._callback(frame)
