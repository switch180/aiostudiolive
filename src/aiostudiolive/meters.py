"""Live level metering: decoded meter frames delivered to a callback (~20 Hz per stream).

Use :meth:`aiostudiolive.StudioLiveClient.subscribe_meters`. ``MeterFrame.by_path()`` returns
levels in dBFS keyed by channel path; :class:`MeterTracker` keeps a bounded per-path peak for
low-rate consumers, and :mod:`aiostudiolive.smoothing` provides display smoothing.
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
METER_GROUPS = {"line": 0, "aux": 4, "main": 7}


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

    def levels_dbfs(self, kind: str, tap: int = 0) -> dict[int, float]:
        """Levels in dBFS for ``kind`` ("line", "aux" or "main"), keyed by channel number.

        Tap 0 is the input/pre-fader level and covers every channel the console meters;
        other taps may cover fewer channels. For "main", 1 is left and 2 is right.
        """
        group = METER_GROUPS.get(kind)
        vals = None if group is None else self.section(group, tap)
        if vals is None:
            return {}
        return {i: to_dbfs(v) for i, v in enumerate(vals, start=1)}

    def line_levels_dbfs(self, tap: int = 0) -> dict[int, float]:
        """Input channel levels in dBFS keyed by channel number (``line/chN``)."""
        return self.levels_dbfs("line", tap)

    def aux_levels_dbfs(self, tap: int = 0) -> dict[int, float]:
        """Aux bus levels in dBFS keyed by aux number (only the auxes the console meters)."""
        return self.levels_dbfs("aux", tap)

    def main_levels_dbfs(self, tap: int = 0) -> dict[int, float]:
        """Main bus levels in dBFS: ``{1: left, 2: right}``."""
        return self.levels_dbfs("main", tap)

    def by_path(self, tap: int = 0) -> dict[str, float]:
        """Levels keyed by path: ``line/ch3``, ``aux/ch5``, ``main/ch1/L`` and ``main/ch1/R``."""
        if self.stream != "levl":
            return {}
        out = {f"line/ch{n}": v for n, v in self.line_levels_dbfs(tap).items()}
        out.update({f"aux/ch{n}": v for n, v in self.aux_levels_dbfs(tap).items()})
        main = self.main_levels_dbfs(tap)
        for n, side in ((1, "L"), (2, "R")):
            if n in main:
                out[f"main/ch1/{side}"] = main[n]
        return out

    def reduction_raw(self, tap: int) -> list[int] | None:
        """Raw gain-reduction values (``redu`` stream; 65535 means no reduction)."""
        return self.section(0, tap) if self.stream == "redu" else None


class MeterTracker:
    """Per-path peak and latest level over a window, fed from ``subscribe_meters``.

    Memory is bounded by the number of metered channels, never by the number of frames, so it
    suits low-rate consumers (e.g. Home Assistant sensors sampling once a second).
    """

    def __init__(self, tap: int = 0) -> None:
        self.tap = tap
        self._peak: dict[str, float] = {}
        self._latest: dict[str, float] = {}

    def feed(self, frame: MeterFrame) -> None:
        for path, db in frame.by_path(self.tap).items():
            self._latest[path] = db
            if db > self._peak.get(path, -math.inf):
                self._peak[path] = db

    def latest_dbfs(self, path: str) -> float | None:
        return self._resolve(self._latest, path)

    def peak_dbfs(self, path: str) -> float | None:
        """Highest level since the last :meth:`snapshot`. ``main/ch1`` is max(L, R)."""
        return self._resolve(self._peak, path)

    def pair_peak_dbfs(self, a: str, b: str) -> float | None:
        """Peak of a stereo pair, e.g. ``("aux/ch5", "aux/ch6")``."""
        vals = [v for v in (self.peak_dbfs(a), self.peak_dbfs(b)) if v is not None]
        return max(vals) if vals else None

    def snapshot(self) -> dict[str, float]:
        """Return the window's peaks and start a new window."""
        peaks, self._peak = self._peak, {}
        return peaks

    @property
    def size(self) -> int:
        return len(self._peak) + len(self._latest)

    @staticmethod
    def _resolve(store: dict[str, float], path: str) -> float | None:
        if path in store:
            return store[path]
        sides = [store[k] for k in (f"{path}/L", f"{path}/R") if k in store]
        return max(sides) if sides else None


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
