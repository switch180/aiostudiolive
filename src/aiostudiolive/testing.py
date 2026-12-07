"""In-process fake StudioLive console for tests (no hardware needed)."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import zlib
from typing import Any

from . import protocol as p

# --- tiny UBJSON encoder (keys as i<len>, big-endian numbers) -------------


def _ub_str(s: str) -> bytes:
    raw = s.encode()
    if len(raw) < 128:
        return b"i" + struct.pack(">b", len(raw)) + raw
    return b"l" + struct.pack(">i", len(raw)) + raw


def ubjson_encode(value: Any) -> bytes:
    if isinstance(value, bool):
        return b"T" if value else b"F"
    if value is None:
        return b"Z"
    if isinstance(value, int):
        if -128 <= value < 128:
            return b"i" + struct.pack(">b", value)
        if 0 <= value < 256:
            return b"U" + struct.pack(">B", value)
        if -32768 <= value < 32768:
            return b"I" + struct.pack(">h", value)
        if -(2**31) <= value < 2**31:
            return b"l" + struct.pack(">i", value)
        return b"L" + struct.pack(">q", value)
    if isinstance(value, float):
        return b"d" + struct.pack(">f", value)
    if isinstance(value, str):
        return b"S" + _ub_str(value)
    if isinstance(value, list):
        return b"[" + b"".join(ubjson_encode(v) for v in value) + b"]"
    if isinstance(value, dict):
        return b"{" + b"".join(_ub_str(k) + ubjson_encode(v) for k, v in value.items()) + b"}"
    raise TypeError(type(value))


def tree_from_flat(values: dict[str, Any]) -> dict[str, Any]:
    """Build a console-style ``Synchronize`` tree from ``{"aux/ch5/mute": 1.0}``."""
    root: dict[str, Any] = {"id": "Synchronize", "children": {}, "values": {}}
    for path, val in values.items():
        parts = path.split("/")
        node = root
        for part in parts[:-1]:
            node = node.setdefault("children", {}).setdefault(part, {"values": {}})
        node.setdefault("values", {})[parts[-1]] = val
    return root


def default_values(lines: int = 8, auxes: int = 8, dcas: int = 24) -> dict[str, Any]:
    v: dict[str, Any] = {
        "global/mixer_name": "StudioLive 24R",
        "global/mixer_version": "3.4.0.111374",
        "global/mixer_version_date": "Mar 24 2026",
        "global/mixer_serial": "TEST0001",
        "global/devicename": "Test Mixer",
        "permissions/access_code": "99999",
        "main/ch1/volume": 0.7466,
        "main/ch1/mute": 0.0,
        "main/ch1/name": "Main",
        "presets/loaded_project_name": "proj1",
        "presets/loaded_project_title": "Project 1",
        "presets/loaded_scene_name": "scene1",
        "presets/loaded_scene_title": "Scene 1",
        "presets/storedisabled": 0.0,
        "mutegroup/allon": 0.0,
        "mutegroup/alloff": 0.0,
        "mastersection/anysolo": 0.0,
        "mastersection/mon_level": 0.0,
        "mastersection/solo_level": 0.65625,
        "mastersection/talkpressed": 0.0,
        "sdrecorder/status": "Ready",
        "sdrecorder/transport/record": 0.0,
        "sdrecorder/transport/play": 0.0,
        "sdrecorder/transport/stop": 1.0,
        "sdrecorder/transport/currentRecordTime": "",
        "sdrecorder/transport/remainingTime": "",
        "sdrecorder/transport/record_error": "",
        "sdrecorder/transport/diskSpaceWarning": 0.0,
        "sdrecorder/transport/fileSizeWarning": 0.0,
        "sdrecorder/transport/performanceWarning": 0.0,
        "talkback/ch1/lr": 0.0,
        "talkback/ch1/pan": 0.5,
    }
    for g in range(1, dcas + 1):
        v[f"filtergroup/ch{g}/name"] = f"DCA {g}"
        v[f"filtergroup/ch{g}/volume"] = 0.75
        v[f"filtergroup/ch{g}/mute"] = 0.0
        v[f"filtergroup/ch{g}/solo"] = 0.0
    for i in range(1, lines + 1):
        v[f"line/ch{i}/name"] = f"Ch. {i}"
        v[f"line/ch{i}/username"] = ""
        v[f"line/ch{i}/volume"] = 0.0
        v[f"line/ch{i}/mute"] = 0.0
        v[f"line/ch{i}/preampgain"] = 0.0
        v[f"line/ch{i}/link"] = 0.0
        v[f"line/ch{i}/pan"] = 0.5
        v[f"line/ch{i}/lr"] = 1.0
        for s in range(1, 5):
            v[f"line/ch{i}/sub{s}"] = 0.0
        v[f"line/ch{i}/gate/on"] = 0.0
        v[f"line/ch{i}/comp/on"] = 0.0
        v[f"line/ch{i}/eq/eqallon"] = 0.0
        v[f"line/ch{i}/limit/limiteron"] = 0.0
        v[f"line/ch{i}/filter/hpf"] = 0.0
        for a in range(1, auxes + 1, 2):
            v[f"line/ch{i}/aux{a}{a + 1}_pan"] = 0.5
        for a in range(1, auxes + 1):
            v[f"line/ch{i}/aux{a}"] = 0.0
            v[f"line/ch{i}/assign_aux{a}"] = 1.0
    for a in range(1, auxes + 1):
        v[f"aux/ch{a}/name"] = f"Aux {a}"
        v[f"aux/ch{a}/username"] = ""
        v[f"aux/ch{a}/volume"] = 0.5
        v[f"aux/ch{a}/mute"] = 0.0
        v[f"aux/ch{a}/link"] = 0.0
        v[f"aux/ch{a}/comp/on"] = 0.0
        v[f"aux/ch{a}/eq/eqallon"] = 0.0
        v[f"aux/ch{a}/limit/limiteron"] = 0.0
    # linked pair 5/6 like the reference 24R
    v["aux/ch5/link"] = v["aux/ch6/link"] = 1.0
    v["aux/ch5/username"] = v["aux/ch6/username"] = "Monitors"
    v["aux/ch7/username"] = "Sub"
    return v


MS_CODES = {name: code for code, name in p.MS_TYPES.items()}


class FakeMixer:
    """Asyncio TCP server pretending to be a StudioLive console."""

    def __init__(self, values: dict[str, Any] | None = None, *, chunked: bool = False) -> None:
        self.values: dict[str, Any] = dict(values or default_values())
        self.chunked = chunked
        self.received: list[p.Packet] = []
        self.clients: set[asyncio.StreamWriter] = set()
        self.files: dict[str, list[dict[str, Any]]] = {
            "presets/proj": [{"name": "proj1.proj", "title": "Project 1"}],
            "presets/proj/proj1.proj": [{"name": "scene1.scn", "title": "Scene 1"}],
        }
        self.silent = False  # stop answering (liveness tests)
        self.no_sync = False  # accept connections but never send the state (hung console)
        self.accepts: list[float] = []  # loop time of every accepted connection
        self.meter_targets: set[tuple[str, int]] = set()
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in list(self.clients):
            w.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def drop_clients(self) -> None:
        for w in list(self.clients):
            w.close()
        self.clients.clear()

    def _state_payload(self) -> bytes:
        return zlib.compress(ubjson_encode(tree_from_flat(self.values)))

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients.add(writer)
        self.accepts.append(asyncio.get_running_loop().time())
        framer = p.FrameReader()
        try:
            while data := await reader.read(65536):
                for pkt in framer.feed(data):
                    self.received.append(pkt)
                    if not self.silent:
                        await self._handle(pkt, writer)
        except (ConnectionError, OSError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    async def _send(self, writer: asyncio.StreamWriter, code: str, payload: bytes) -> None:
        writer.write(p.build(code, payload))
        await writer.drain()

    async def broadcast(self, code: str, payload: bytes) -> None:
        for w in list(self.clients):
            try:
                await self._send(w, code, payload)
            except (ConnectionError, OSError):
                self.clients.discard(w)

    async def _handle(self, pkt: p.Packet, writer: asyncio.StreamWriter) -> None:
        if pkt.code == "JM":
            msg = p.decode_json(pkt.payload)
            if msg.get("id") == "StorePreset":
                await self._store_preset(str(msg.get("presetFile", "")))
            elif msg.get("id") == "Subscribe" and not self.no_sync:
                await self._send(writer, "JM", p.encode_json({"id": "SubscriptionReply"}))
                blob = self._state_payload()
                if self.chunked:
                    half = len(blob) // 2
                    for off, part in ((0, blob[:half]), (half, blob[half:])):
                        hdr = b"\x00" * 4 + struct.pack("<III", off, len(blob), len(part))
                        await self._send(writer, "CK", hdr + part)
                else:
                    await self._send(writer, "ZB", b"\x00" * 4 + blob)
        elif pkt.code == "PV":
            key, value, _ = p.decode_pv(pkt.payload)
            await self.apply(key, value, exclude=None)
        elif pkt.code == "UM" and len(pkt.payload) >= 2:
            (port,) = struct.unpack_from("<H", pkt.payload)
            peer = writer.get_extra_info("peername")
            self.meter_targets.add((str(peer[0]), port))
        elif pkt.code == "PS":
            key, svalue = p.decode_ps(pkt.payload)
            self.values[key] = svalue
            await self.broadcast("PS", p.encode_ps(key, svalue))
        elif pkt.code == "FR":
            rid = pkt.payload[:2]
            body = pkt.payload[2:].rstrip(b"\x00")
            data = b""
            if body.startswith(b"List"):
                path = body[4:].decode()
                data = json.dumps({"files": self.files.get(path, [])}).encode()
            hdr = rid + struct.pack("<HHH4sH", 0, 0, len(data), b"\x00" * 4, len(data))
            await self._send(writer, "FD", hdr + data)

    async def send_raw(self, data: bytes) -> None:
        """Send raw framed bytes (e.g. a recorded console reply) to every client."""
        for w in list(self.clients):
            try:
                w.write(data)
                await w.drain()
            except (ConnectionError, OSError):
                self.clients.discard(w)

    async def _store_preset(self, file: str) -> None:
        """Store a scene as the console does: update the loaded-scene labels and confirm."""
        folder, _, fname = file.rpartition("/")
        parts = fname.split(".")
        if len(parts) < 3 or not parts[0].isdigit():
            return
        title = ".".join(parts[1:-1])
        slots = self.files.setdefault(folder, [])
        slots[:] = [f for f in slots if not str(f.get("name", "")).startswith(parts[0] + ".")]
        slots.append({"name": fname, "title": title})
        slots.sort(key=lambda f: str(f.get("name", "")))
        short = file.removeprefix("presets/")
        for key, val in (("loaded_scene_title", title), ("loaded_scene_name", short)):
            self.values[f"presets/{key}"] = val
            await self.broadcast("PS", p.encode_ps(f"presets/{key}", val))
        reply = {
            "id": "StoredPreset",
            "presetFile": file,
            "presetName": title,
            "presetType": parts[-1],
            "url": "presets",
        }
        await self.broadcast("JM", p.encode_json(reply))

    def _mute_paths(self) -> list[str]:
        return [
            k
            for k in self.values
            if k.endswith("/mute") and k.count("/") == 2 and k.split("/", 1)[0] in MS_CODES
        ]

    async def _mute_all(self, muted: bool) -> None:
        """Mute or unmute everything; muting is reported as a compact bitmap, like the console."""
        for k in self._mute_paths():
            self.values[k] = 1.0 if muted else 0.0
        if muted:
            await self.broadcast("MB", self._mute_bitmap())
            return
        for k in self._mute_paths():
            await self.broadcast("PV", p.encode_pv(k, 0.0))

    def _mute_bitmap(self) -> bytes:
        flags: list[int] = []
        sections: list[tuple[int, int, int]] = []
        for kind, code in MS_CODES.items():
            n = 1
            group: list[int] = []
            while f"{kind}/ch{n}/mute" in self.values:
                group.append(1 if self.values[f"{kind}/ch{n}/mute"] else 0)
                n += 1
            if group:
                sections.append((code, len(flags), len(group)))
                flags.extend(group)
        payload = b"mt64" + bytes(2) + struct.pack("<H", len(flags)) + bytes(flags)
        payload += bytes([len(sections)])
        for code, off, n in sections:
            payload += struct.pack("<BBHH", code, 0, off, n)
        return payload

    async def _transport(self, key: str, value: float) -> None:
        """Recorder transport: record and play start it, stop ends it (state echoed)."""
        t = "sdrecorder/transport/"
        if not value:
            return
        if key == t + "stop":
            changes = {"stop": 1.0, "play": 0.0, "record": 0.0, "running": 0.0}
        elif key == t + "record":
            changes = {"record": 1.0, "play": 1.0, "running": 1.0, "stop": 0.0}
        else:
            changes = {"play": 1.0, "running": 1.0, "stop": 0.0}
        for name, val in changes.items():
            self.values[t + name] = val
            await self.broadcast("PV", p.encode_pv(t + name, val))

    @classmethod
    def from_state(cls, tree: dict[str, Any], **kwargs: Any) -> FakeMixer:
        """Build a fake console from a decoded state tree (e.g. a recorded fixture)."""
        from .state import State  # noqa: PLC0415 - avoid a cycle at import time

        st = State()
        st.load_tree(tree)
        return cls(dict(st.values), **kwargs)

    def _partner(self, kind: str, chan: str) -> str | None:
        if not chan.startswith("ch") or not chan[2:].isdigit():
            return None
        if not self.values.get(f"{kind}/{chan}/link"):
            return None
        n = int(chan[2:])
        return f"ch{n + 1 if n % 2 else n - 1}"

    async def apply(self, key: str, value: float, exclude: asyncio.StreamWriter | None) -> None:
        """Apply a change as the console would, echoing to every client.

        Linked odd/even channel pairs of any kind follow each other. Solo changes also update
        the console-wide solo indicator.
        """
        if key in ("mutegroup/allon", "mutegroup/alloff"):
            await self.broadcast("PV", p.encode_pv(key, value))
            if value:
                await self._mute_all(key == "mutegroup/allon")
                self.values[key] = 0.0
                await self.broadcast("PV", p.encode_pv(key, 0.0))
            return
        if key.startswith("sdrecorder/transport/") and key.rsplit("/", 1)[1] in (
            "record",
            "play",
            "stop",
        ):
            await self._transport(key, value)
            return
        keys = [key]
        parts = key.split("/")
        if len(parts) == 3:
            partner = self._partner(parts[0], parts[1])
            if partner:
                keys.append(f"{parts[0]}/{partner}/{parts[2]}")
        for k in keys:
            self.values[k] = float(value)
            kp = k.split("/")
            if kp[-1] == "volume" and kp[0] in MS_CODES and kp[0] != "line":
                await self._broadcast_faders(kp[0])
            else:
                await self.broadcast("PV", p.encode_pv(k, value))
        if parts[-1] == "solo":
            soloed = any(
                isinstance(v, int | float) and not isinstance(v, bool) and v > 0
                for k, v in self.values.items()
                if k.endswith("/solo")
            )
            flag = 1.0 if soloed else 0.0
            self.values["mastersection/anysolo"] = flag
            await self.broadcast("PV", p.encode_pv("mastersection/anysolo", flag, b"\x01\x00"))

    async def _broadcast_faders(self, kind: str) -> None:
        n = 1
        positions = []
        while f"{kind}/ch{n}/volume" in self.values:
            positions.append(round(float(self.values[f"{kind}/ch{n}/volume"]) * 65535))
            n += 1
        payload = b"fdrs\x00\x00" + struct.pack("<H", len(positions))
        payload += struct.pack(f"<{len(positions)}H", *positions)
        payload += b"\x01" + struct.pack("<BBHH", MS_CODES[kind], 0, 0, len(positions))
        await self.broadcast("MS", payload)

    def send_meters(self, levels: list[int], stream: str = "levl") -> None:
        """Send one meter frame (input channels, two taps) to every subscribed client."""
        n = len(levels)
        payload = stream.encode() + b"\x00\x00" + struct.pack("<H", 2 * n)
        payload += struct.pack(f"<{2 * n}H", *levels, *levels)
        payload += b"\x02" + struct.pack("<BBHH", 0, 0, 0, n) + struct.pack("<BBHH", 0, 6, n, n)
        data = p.build("MS", payload, p.METER_CBYTES)
        for host, port in self.meter_targets:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.sendto(data, (host, port))
            finally:
                sock.close()

    def send_datagram(self, data: bytes) -> None:
        """Send raw bytes (e.g. a recorded meter datagram) to every meter subscriber."""
        for host, port in self.meter_targets:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.sendto(data, (host, port))
            finally:
                sock.close()
