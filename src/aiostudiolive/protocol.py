"""Packet framing and payload codecs used by the client (internal module)."""

from __future__ import annotations

import json
import struct
import zlib
from dataclasses import dataclass
from typing import Any

from .ubjson import decode as ubjson_decode

MAGIC = b"UC\x00\x01"
HEADER_LEN = 6
MIN_FRAME_BODY = 6  # code + c-bytes
DEFAULT_CBYTES = bytes([0x68, 0x00, 0x65, 0x00])
METER_CBYTES = bytes([0x00, 0x00, 0x65, 0x00])
# A 24R state dump inflates to ~0.4 MiB; these caps leave large headroom while bounding work.
MAX_DECOMPRESSED = 8 * 1024 * 1024
MAX_CHUNKED_TOTAL = 4 * 1024 * 1024

TCP_PORT = 53000
DISCOVERY_PORT = 47809


class ProtocolError(ValueError):
    """Raised on malformed packets."""


@dataclass(slots=True, frozen=True)
class Packet:
    code: str
    cbytes: bytes
    payload: bytes


def build(code: str, payload: bytes = b"", cbytes: bytes = DEFAULT_CBYTES) -> bytes:
    """Build a framed packet."""
    if len(code) != 2 or len(cbytes) != 4:
        raise ValueError("code must be 2 chars and cbytes 4 bytes")
    body = code.encode("ascii") + cbytes + payload
    if len(body) > 0xFFFF:
        raise ValueError("packet too large")
    return MAGIC + struct.pack("<H", len(body)) + body


class FrameReader:
    """Incremental TCP stream de-framer.

    Handles packets split across (or coalesced within) TCP segments, including a
    magic header that straddles two reads, and resynchronises on garbage.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Packet]:
        self._buf += data
        out: list[Packet] = []
        while True:
            idx = self._buf.find(MAGIC)
            if idx < 0:
                # keep a possible partial magic at the tail
                keep = 0
                for k in range(min(len(MAGIC) - 1, len(self._buf)), 0, -1):
                    if MAGIC.startswith(bytes(self._buf[-k:])):
                        keep = k
                        break
                del self._buf[: len(self._buf) - keep]
                return out
            if idx:
                del self._buf[:idx]
            if len(self._buf) < HEADER_LEN:
                return out
            (length,) = struct.unpack_from("<H", self._buf, 4)
            if length < MIN_FRAME_BODY:
                del self._buf[:1]  # bogus header; resync
                continue
            total = HEADER_LEN + length
            if len(self._buf) < total:
                return out
            frame = bytes(self._buf[:total])
            del self._buf[:total]
            try:
                code = frame[6:8].decode("ascii")
            except UnicodeDecodeError:
                continue
            out.append(Packet(code, frame[8:12], frame[12:]))


def parse_datagram(data: bytes) -> Packet:
    """Parse a UDP datagram (discovery / metering), whose length field is unreliable."""
    if len(data) < 12 or not data.startswith(MAGIC):
        raise ProtocolError("not a UCNet datagram")
    return Packet(data[6:8].decode("ascii", "replace"), data[8:12], data[12:])


# --- payload codecs ---------------------------------------------------------


def encode_json(obj: dict[str, Any]) -> bytes:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return struct.pack("<I", len(raw)) + raw


def decode_json(payload: bytes) -> dict[str, Any]:
    if len(payload) < 4:
        raise ProtocolError("JM too short")
    (length,) = struct.unpack_from("<I", payload)
    raw = payload[4 : 4 + length]
    result = json.loads(raw.decode("utf-8", "replace"))
    if not isinstance(result, dict):
        raise ProtocolError("JM payload is not an object")
    return result


def encode_pv(key: str, value: float, flags: bytes = b"\x00\x00") -> bytes:
    return key.encode() + b"\x00" + flags + struct.pack("<f", float(value))


def decode_pv(payload: bytes) -> tuple[str, float, bytes]:
    idx = payload.find(b"\x00")
    if idx < 0 or len(payload) < idx + 3 + 4:
        raise ProtocolError("PV malformed")
    key = payload[:idx].decode("utf-8", "replace")
    flags = payload[idx + 1 : idx + 3]
    (value,) = struct.unpack_from("<f", payload, idx + 3)
    return key, value, flags


def encode_ps(key: str, value: str) -> bytes:
    return key.encode() + b"\x00\x00\x00" + value.encode() + b"\x00"


def decode_ps(payload: bytes) -> tuple[str, str]:
    idx = payload.find(b"\x00")
    if idx < 0:
        raise ProtocolError("PS malformed")
    key = payload[:idx].decode("utf-8", "replace")
    value = payload[idx + 3 :].split(b"\x00", 1)[0].decode("utf-8", "replace")
    return key, value


def decode_pc(payload: bytes) -> tuple[str, str]:
    idx = payload.find(b"\x00")
    if idx < 0 or len(payload) < idx + 3 + 4:
        raise ProtocolError("PC malformed")
    key = payload[:idx].decode("utf-8", "replace")
    rgba = payload[idx + 3 : idx + 7]
    return key, rgba.hex()


def encode_pc(key: str, rgba: bytes) -> bytes:
    if len(rgba) != 4:
        raise ValueError("rgba must be 4 bytes")
    return key.encode() + b"\x00\x00\x00" + rgba


def inflate(data: bytes) -> bytes:
    d = zlib.decompressobj()
    out = d.decompress(data, MAX_DECOMPRESSED)
    if d.unconsumed_tail:
        raise ProtocolError("decompressed state exceeds limit")
    return out


def decode_state_blob(blob: bytes) -> Any:
    """Inflate and decode a compressed state blob (CPU heavy: run off the event loop)."""
    return ubjson_decode(inflate(blob))


def zb_blob(payload: bytes) -> bytes:
    if len(payload) < 4:
        raise ProtocolError("ZB too short")
    return payload[4:]


def decode_zb(payload: bytes) -> Any:
    return decode_state_blob(zb_blob(payload))


class ChunkAssembler:
    """Reassemble CK (chunked zlib) packets."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._size = 0

    def reset(self) -> None:
        self._parts, self._size = [], 0

    def feed_blob(self, payload: bytes) -> bytes | None:
        """Add a chunk; return the complete compressed blob once all chunks arrived."""
        if len(payload) < 16:
            raise ProtocolError("CK too short")
        offset, total, size = struct.unpack_from("<III", payload, 4)
        data = payload[16 : 16 + size]
        if total > MAX_CHUNKED_TOTAL or len(data) != size:
            self.reset()
            raise ProtocolError("CK chunk invalid")
        if offset == 0:
            self.reset()
        if offset != self._size or self._size + size > total:
            self.reset()
            raise ProtocolError("CK chunk out of sequence")
        self._parts.append(data)
        self._size += size
        if self._size == total:
            blob = b"".join(self._parts)
            self.reset()
            return blob
        return None

    def feed(self, payload: bytes) -> Any | None:
        blob = self.feed_blob(payload)
        return None if blob is None else decode_state_blob(blob)


MS_TYPES: dict[int, str] = {
    0: "line",
    1: "return",
    2: "fxreturn",
    3: "talkback",
    4: "aux",
    5: "fxbus",
    6: "sub",
    7: "main",
    8: "mono",
    11: "master",
}


def decode_ms_faders(payload: bytes) -> dict[str, list[float]]:
    """Decode an ``MS``/``fdrs`` fader-position packet to {type: [pos 0..1, ...]}."""
    if len(payload) < 8 or payload[:4] != b"fdrs":
        raise ProtocolError("not an fdrs packet")
    (count,) = struct.unpack_from("<H", payload, 6)
    pos = 8
    if len(payload) < pos + count * 2 + 1:
        raise ProtocolError("fdrs truncated")
    values = [v / 65535.0 for v in struct.unpack_from(f"<{count}H", payload, pos)]
    pos += count * 2
    groups = payload[pos]
    pos += 1
    out: dict[str, list[float]] = {}
    for _ in range(groups):
        if len(payload) < pos + 6:
            break
        gtype, _strip, offset, n = struct.unpack_from("<BBHH", payload, pos)
        pos += 6
        name = MS_TYPES.get(gtype)
        if name is not None:
            out[name] = values[offset : offset + n]
    return out


def decode_mute_bitmap(payload: bytes) -> dict[str, list[bool]]:
    """Decode a console-wide mute snapshot to {type: [muted, ...]} (one flag per channel)."""
    if len(payload) < 8 or payload[:4] != b"mt64":
        raise ProtocolError("not an mt64 packet")
    (count,) = struct.unpack_from("<H", payload, 6)
    pos = 8
    if len(payload) < pos + count + 1:
        raise ProtocolError("mt64 truncated")
    values = payload[pos : pos + count]
    pos += count
    groups = payload[pos]
    pos += 1
    out: dict[str, list[bool]] = {}
    for _ in range(groups):
        if len(payload) < pos + 6:
            raise ProtocolError("mt64 section table truncated")
        gtype, _tap, offset, n = struct.unpack_from("<BBHH", payload, pos)
        pos += 6
        if offset + n > count:
            raise ProtocolError("mt64 section out of range")
        name = MS_TYPES.get(gtype)
        if name is not None and name not in out:  # first section per type holds the flags
            out[name] = [v == 1 for v in values[offset : offset + n]]
    return out


SUBSCRIBE_DEFAULTS: dict[str, Any] = {
    "id": "Subscribe",
    "clientName": "UC-Surface",
    "clientInternalName": "ucremoteapp",
    "clientType": "StudioLive API",
    "clientDescription": "aiostudiolive",
    "clientIdentifier": "aiostudiolive",
    "clientOptions": "perm users levl redu rtan",
    "clientEncoding": 23106,
}
