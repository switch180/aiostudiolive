"""Minimal, bounds-checked UBJSON decoder for StudioLive state dumps.

The console serialises its state tree as a subset of UBJSON (https://ubjson.org):
object keys are always written as ``i <u8 length> <bytes>`` and numbers are
big-endian. This decoder implements the types seen on Series III consoles and
fails closed (raises :class:`UBJSONError`) on anything else.
"""

from __future__ import annotations

import struct
from typing import Any

__all__ = ["UBJSONError", "decode"]

MAX_DEPTH = 64
MAX_NODES = 1_000_000  # values decoded per document (a 24R dump has ~50k)


class UBJSONError(ValueError):
    """Raised when a UBJSON payload cannot be decoded."""


_FIXED: dict[int, tuple[int, str]] = {
    0x69: (1, ">b"),  # i  int8
    0x55: (1, ">B"),  # U  uint8
    0x49: (2, ">h"),  # I  int16
    0x6C: (4, ">i"),  # l  int32
    0x4C: (8, ">q"),  # L  int64
    0x64: (4, ">f"),  # d  float32
    0x44: (8, ">d"),  # D  float64
}
_LENGTH_TYPES = (0x69, 0x55, 0x49, 0x6C)


class _Reader:
    __slots__ = ("buf", "nodes", "pos")

    def __init__(self, buf: bytes) -> None:
        self.buf = memoryview(buf)
        self.pos = 0
        self.nodes = 0

    def take(self, n: int) -> memoryview:
        if n < 0 or self.pos + n > len(self.buf):
            raise UBJSONError(f"truncated payload at offset {self.pos} (need {n} bytes)")
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def byte(self) -> int:
        return self.take(1)[0]

    def peek(self) -> int:
        if self.pos >= len(self.buf):
            raise UBJSONError("unexpected end of payload")
        return self.buf[self.pos]

    def length(self) -> int:
        marker = self.byte()
        if marker not in _LENGTH_TYPES:
            raise UBJSONError(f"invalid length marker 0x{marker:02x} at offset {self.pos - 1}")
        size, fmt = _FIXED[marker]
        (value,) = struct.unpack(fmt, self.take(size))
        if value < 0:
            raise UBJSONError("negative length")
        return int(value)

    def string(self) -> str:
        return bytes(self.take(self.length())).decode("utf-8", errors="replace")


def _value(r: _Reader, marker: int, depth: int) -> Any:
    if depth > MAX_DEPTH:
        raise UBJSONError("nesting too deep")
    r.nodes += 1
    if r.nodes > MAX_NODES:
        raise UBJSONError("too many values")
    if marker in _FIXED:
        size, fmt = _FIXED[marker]
        return struct.unpack(fmt, r.take(size))[0]
    if marker == 0x53:  # S string
        return r.string()
    if marker == 0x43:  # C char
        return chr(r.byte())
    if marker == 0x5A:  # Z null
        return None
    if marker == 0x54:  # T
        return True
    if marker == 0x46:  # F
        return False
    if marker == 0x7B:  # {
        return _object(r, depth + 1)
    if marker == 0x5B:  # [
        return _array(r, depth + 1)
    raise UBJSONError(f"unknown type marker 0x{marker:02x} at offset {r.pos - 1}")


def _object(r: _Reader, depth: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    while True:
        if r.peek() == 0x7D:  # }
            r.pos += 1
            return out
        if r.peek() == 0x4E:  # N no-op
            r.pos += 1
            continue
        key = bytes(r.take(r.length())).decode("utf-8", errors="replace")
        out[key] = _value(r, r.byte(), depth)


def _array(r: _Reader, depth: int) -> list[Any]:
    out: list[Any] = []
    while True:
        marker = r.byte()
        if marker == 0x5D:  # ]
            return out
        if marker == 0x4E:
            continue
        out.append(_value(r, marker, depth))


def decode(data: bytes) -> Any:
    """Decode one UBJSON value from ``data``."""
    r = _Reader(data)
    return _value(r, r.byte(), 0)
