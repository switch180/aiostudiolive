"""Discover StudioLive consoles from their UDP broadcast announcements."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from dataclasses import dataclass

from .protocol import DISCOVERY_PORT, TCP_PORT, ProtocolError, parse_datagram

ALLOWED_SOURCE_PORTS = frozenset({DISCOVERY_PORT, TCP_PORT})
MODEL_PREFIXES = ("StudioLive", "CS18AI", "NSB")


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    host: str
    model: str
    serial: str
    name: str


def parse_announcement(data: bytes) -> tuple[str, str, str] | None:
    """Parse a ``DA`` broadcast; returns (model, serial, name) or None."""
    try:
        pkt = parse_datagram(data)
    except ProtocolError:
        return None
    if pkt.code != "DA" or len(data) <= 32:
        return None
    parts = [x.decode("utf-8", "replace") for x in data[32:].split(b"\x00")]
    if len(parts) < 3:
        return None
    model, serial = parts[0].strip(), parts[2].strip()
    name = parts[3].strip() if len(parts) > 3 and parts[3].strip() else model
    if not model.startswith(MODEL_PREFIXES) or not serial:
        return None
    return model, serial, name


class _Proto(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.found: dict[str, DiscoveredDevice] = {}

    def datagram_received(self, data: bytes, addr: tuple[str | int, int]) -> None:
        host, port = str(addr[0]), int(addr[1])
        if port not in ALLOWED_SOURCE_PORTS:
            return
        parsed = parse_announcement(data)
        if parsed:
            model, serial, name = parsed
            self.found[serial] = DiscoveredDevice(host, model, serial, name)


async def discover(timeout: float = 4.0) -> list[DiscoveredDevice]:
    """Listen for console broadcasts (they are sent every ~3 s)."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    reuse_port = getattr(socket, "SO_REUSEPORT", None)
    if reuse_port is not None:
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", DISCOVERY_PORT))
    transport, proto = await loop.create_datagram_endpoint(_Proto, sock=sock)
    try:
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    return sorted(proto.found.values(), key=lambda d: d.serial)
