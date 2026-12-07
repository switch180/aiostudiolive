"""Asyncio client for PreSonus StudioLive Series III consoles."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import random
import struct
from collections.abc import Callable
from typing import Any

from . import protocol as p
from .meters import MeterFrame, MeterProtocol
from .state import State
from .taper import db_to_position, position_to_db

_LOGGER = logging.getLogger(__name__)

ChangeCallback = Callable[[str, Any], None]
ConnectionCallback = Callable[[bool], None]

SOLO_KINDS = frozenset(
    {"line", "return", "fxreturn", "aux", "sub", "filtergroup", "autofiltergroup"}
)
MUTE_GROUPS = 8

KEEPALIVE_INTERVAL = 1.0
LIVENESS_TIMEOUT = 5.0
CONNECT_TIMEOUT = 15.0
RECONNECT_MIN = 2.0
RECONNECT_MAX = 30.0


class StudioLiveError(Exception):
    """Base error."""


class CannotConnect(StudioLiveError):
    """Raised when the console cannot be reached or does not answer."""


class StudioLiveClient:
    """Keep a session with a StudioLive console and mirror its state.

    Paths follow the console's own naming, e.g. ``aux/ch5/volume`` (fader
    position 0..1), ``aux/ch5/mute`` (bool), ``line/ch3/preampgain``.
    """

    def __init__(
        self,
        host: str,
        port: int = p.TCP_PORT,
        *,
        client_name: str = "aiostudiolive",
        auto_reconnect: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self.client_name = client_name
        self.auto_reconnect = auto_reconnect
        self.state = State()
        self.connected = False

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        self._loop_time = 0.0
        self._synced = asyncio.Event()
        self._subscribed = asyncio.Event()
        self._chunks = p.ChunkAssembler()
        self._file_waiters: dict[int, asyncio.Future[bytes]] = {}
        self._file_parts: dict[int, bytearray] = {}
        self._change_cbs: list[ChangeCallback] = []
        self._conn_cbs: list[ConnectionCallback] = []
        self._json_cbs: list[Callable[[dict[str, Any]], None]] = []
        self._meter_transport: asyncio.DatagramTransport | None = None
        self._meter_cb: Callable[[MeterFrame], None] | None = None

    # ---------------------------------------------------------------- events
    def on_change(self, cb: ChangeCallback) -> Callable[[], None]:
        self._change_cbs.append(cb)
        return lambda: self._change_cbs.remove(cb)

    def on_connection(self, cb: ConnectionCallback) -> Callable[[], None]:
        self._conn_cbs.append(cb)
        return lambda: self._conn_cbs.remove(cb)

    def on_json(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._json_cbs.append(cb)
        return lambda: self._json_cbs.remove(cb)

    def _emit_change(self, path: str, value: Any) -> None:
        for cb in list(self._change_cbs):
            try:
                cb(path, value)
            except Exception:
                _LOGGER.exception("change callback failed")

    def _set_connected(self, value: bool) -> None:
        if self.connected == value:
            return
        self.connected = value
        for cb in list(self._conn_cbs):
            try:
                cb(value)
            except Exception:
                _LOGGER.exception("connection callback failed")

    # ------------------------------------------------------------ lifecycle
    async def connect(self, timeout: float = CONNECT_TIMEOUT) -> None:
        """Connect, subscribe, and wait for the full state dump."""
        self._closing = False
        try:
            await asyncio.wait_for(self._open(), timeout)
        except (TimeoutError, OSError) as err:
            # A failed first connect leaves nothing running (no reconnect loop).
            await self.close()
            raise CannotConnect(f"cannot connect to {self.host}:{self.port}: {err!r}") from err

    async def _open(self) -> None:
        self._synced.clear()
        self._subscribed.clear()
        self._chunks.reset()
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        self._touch()
        self._spawn(self._read_loop())
        sub = dict(p.SUBSCRIBE_DEFAULTS)
        sub["clientDescription"] = self.client_name
        await self._send("JM", p.encode_json(sub))
        await self._synced.wait()
        self._spawn(self._keepalive_loop())
        if self._meter_transport is not None:
            await self._send_meter_port()
        self._set_connected(True)

    async def close(self) -> None:
        """Unsubscribe and stop; disables auto-reconnect."""
        self._closing = True
        self._close_meters()
        if self._writer and not self._writer.is_closing():
            with contextlib.suppress(Exception):
                await self._send("JM", p.encode_json({"id": "Unsubscribe"}))
        await self._teardown()
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()

    async def _teardown(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        for fut in self._file_waiters.values():
            if not fut.done():
                fut.set_exception(StudioLiveError("connection lost"))
        self._file_waiters.clear()
        self._set_connected(False)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _connection_lost(self) -> None:
        await self._teardown()
        for task in list(self._tasks):
            if task is not asyncio.current_task():
                task.cancel()
        if self.auto_reconnect and not self._closing:
            self._spawn(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        delay = RECONNECT_MIN
        while not self._closing:
            await asyncio.sleep(delay)
            try:
                await asyncio.wait_for(self._open(), CONNECT_TIMEOUT)
                _LOGGER.info("reconnected to %s", self.host)
                return
            except (TimeoutError, OSError) as err:
                _LOGGER.debug("reconnect to %s failed: %r", self.host, err)
                await self._teardown()
                delay = min(delay * 2, RECONNECT_MAX)

    # -------------------------------------------------------------- I/O
    async def _send(
        self, code: str, payload: bytes = b"", cbytes: bytes = p.DEFAULT_CBYTES
    ) -> None:
        if self._writer is None:
            raise StudioLiveError("not connected")
        self._writer.write(p.build(code, payload, cbytes))
        await self._writer.drain()

    def _touch(self) -> None:
        self._loop_time = asyncio.get_running_loop().time()

    async def _keepalive_loop(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                if loop.time() - self._loop_time > LIVENESS_TIMEOUT:
                    _LOGGER.warning("no traffic from %s; reconnecting", self.host)
                    self._spawn(self._connection_lost())
                    return
                rid = random.randint(0, 0xFFFF)  # noqa: S311 - not security sensitive
                await self._send("KA")
                await self._send("FR", struct.pack(">H", rid) + b"Ftbr\x00\x00")
        except (OSError, StudioLiveError):
            self._spawn(self._connection_lost())

    async def _read_loop(self) -> None:
        framer = p.FrameReader()
        assert self._reader is not None
        reader = self._reader
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                self._touch()
                for pkt in framer.feed(data):
                    try:
                        blob = self._state_blob(pkt)
                        if blob is not None:
                            # inflating + decoding the state tree is CPU heavy: keep it off the loop
                            tree = await asyncio.to_thread(p.decode_state_blob, blob)
                            self._load_tree(tree)
                        else:
                            self._handle(pkt)
                    except Exception as err:
                        _LOGGER.debug("dropping malformed %s packet: %r", pkt.code, err)
        except OSError as err:
            _LOGGER.debug("read error: %r", err)
        if not self._closing:
            self._spawn(self._connection_lost())

    # ------------------------------------------------------------ handlers
    def _state_blob(self, pkt: p.Packet) -> bytes | None:
        """Return a complete compressed state blob from a ZB/CK packet, if any."""
        if pkt.code == "ZB":
            return p.zb_blob(pkt.payload)
        if pkt.code == "CK":
            return self._chunks.feed_blob(pkt.payload)
        return None

    def _handle(self, pkt: p.Packet) -> None:
        code = pkt.code
        if code == "PV":
            key, value, _flags = p.decode_pv(pkt.payload)
            self._update(key, value)
        elif code == "PS":
            key, svalue = p.decode_ps(pkt.payload)
            self._update(key, svalue)
        elif code == "PC":
            key, color = p.decode_pc(pkt.payload)
            self._update(key, color)
        elif code == "MS":
            if pkt.payload[:4] == b"fdrs":
                for kind, positions in p.decode_ms_faders(pkt.payload).items():
                    for idx, pos in enumerate(positions, start=1):
                        path = "main/ch1/volume" if kind == "main" else f"{kind}/ch{idx}/volume"
                        self._update(path, pos)
        elif code == "JM":
            msg = p.decode_json(pkt.payload)
            if msg.get("id") == "SubscriptionReply":
                self._subscribed.set()
            for cb in list(self._json_cbs):
                try:
                    cb(msg)
                except Exception:
                    _LOGGER.exception("json callback failed")
        elif code == "FD":
            self._handle_fd(pkt.payload)

    def _load_tree(self, tree: Any) -> None:
        if not isinstance(tree, dict) or tree.get("id") != "Synchronize":
            return
        self.state.load_tree(tree)
        self._synced.set()
        self._emit_change("", None)

    def _update(self, key: str, value: Any) -> None:
        key = key.replace(".", "/")
        if self.state.set(key, value):
            self._emit_change(key, value)

    def _handle_fd(self, payload: bytes) -> None:
        if len(payload) < 14:
            return
        rid = struct.unpack_from(">H", payload)[0]
        if rid not in self._file_waiters:
            return
        bytes_read, _u1, total, _u2, size = struct.unpack_from("<HHH4sH", payload, 2)
        chunk = payload[14 : 14 + size]
        buf = self._file_parts.setdefault(rid, bytearray())
        if bytes_read != len(buf):
            return
        buf += chunk
        if len(buf) >= total:
            del self._file_parts[rid]
            fut = self._file_waiters.pop(rid)
            if not fut.done():
                fut.set_result(bytes(buf))

    # ------------------------------------------------------------- commands
    async def set_value(self, path: str, value: float) -> None:
        """Send a raw ``PV`` float/bool to ``path`` and update local state."""
        flags = b"\x00\x01" if path.startswith("filtergroup/") else b"\x00\x00"
        await self._send("PV", p.encode_pv(path, value, flags))
        self._update(path, float(value))

    async def set_string(self, path: str, value: str) -> None:
        await self._send("PS", p.encode_ps(path, value))
        self._update(path, value)

    def get(self, path: str, default: Any = None) -> Any:
        return self.state.get(path, default)

    def get_float(self, path: str) -> float | None:
        """A finite numeric value at ``path``, or None (guards against bad console data)."""
        v = self.state.get(path)
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
            return None
        return float(v)

    # convenience ----------------------------------------------------------
    async def set_mute(self, channel: str, muted: bool) -> None:
        """Mute a channel/bus, e.g. ``set_mute("aux/ch5", True)``."""
        await self.set_value(f"{channel}/mute", 1.0 if muted else 0.0)

    async def toggle_mute(self, channel: str) -> None:
        await self.set_mute(channel, not self.is_muted(channel))

    def is_muted(self, channel: str) -> bool:
        return bool(self.get_float(f"{channel}/mute"))

    # solo ------------------------------------------------------------------
    async def set_solo(self, channel: str, soloed: bool) -> None:
        """Solo a channel or bus, e.g. ``set_solo("line/ch3", True)``.

        Raises ValueError for channel kinds without solo (main, FX buses, talkback).
        """
        kind = channel.split("/", 1)[0]
        if kind not in SOLO_KINDS:
            raise ValueError(f"{kind} channels have no solo")
        await self.set_value(f"{channel}/solo", 1.0 if soloed else 0.0)

    async def toggle_solo(self, channel: str) -> None:
        await self.set_solo(channel, not self.is_soloed(channel))

    def is_soloed(self, channel: str) -> bool:
        return bool(self.get_float(f"{channel}/solo"))

    @property
    def any_solo(self) -> bool:
        """True while any channel on the console is soloed."""
        return bool(self.get_float("mastersection/anysolo"))

    # mute groups -------------------------------------------------------------
    async def set_mute_group(self, group: int, active: bool) -> None:
        """Turn mute group ``group`` (1-8) on or off."""
        if not 1 <= group <= MUTE_GROUPS:
            raise ValueError(f"mute group must be 1-{MUTE_GROUPS}")
        await self.set_value(f"mutegroup/mutegroup{group}", 1.0 if active else 0.0)

    def is_mute_group_active(self, group: int) -> bool:
        return bool(self.get_float(f"mutegroup/mutegroup{group}"))

    def mute_group_name(self, group: int) -> str:
        name = self.get(f"mutegroup/mutegroup{group}username")
        return name.strip() if isinstance(name, str) and name.strip() else f"Mute group {group}"

    async def set_volume(self, channel: str, position: float) -> None:
        """Set a fader position (0..1) on ``<channel>/volume``."""
        await self.set_value(f"{channel}/volume", min(1.0, max(0.0, position)))

    def get_volume(self, channel: str) -> float | None:
        v = self.get_float(f"{channel}/volume")
        return None if v is None else min(1.0, max(0.0, v))

    async def set_volume_db(self, channel: str, db: float) -> None:
        await self.set_volume(channel, db_to_position(db))

    def get_volume_db(self, channel: str) -> float | None:
        pos = self.get_volume(channel)
        return None if pos is None else position_to_db(pos)

    async def step_volume_db(self, channel: str, delta_db: float) -> float:
        """Move a fader by ``delta_db`` dB; returns the new dB value."""
        current = self.get_volume_db(channel)
        if current is None:
            raise StudioLiveError(f"unknown channel {channel}")
        target = current + delta_db
        await self.set_volume_db(channel, target)
        return position_to_db(db_to_position(target))

    async def fade(self, channel: str, position: float, duration: float) -> None:
        """Fade a fader to ``position`` over ``duration`` seconds."""
        start = self.get_volume(channel) or 0.0
        steps = max(1, int(duration / 0.04))
        for i in range(1, steps + 1):
            await self.set_volume(channel, start + (position - start) * i / steps)
            await asyncio.sleep(duration / steps)

    async def set_send_level(self, source: str, aux: int, position: float) -> None:
        """Set a channel's send level into Aux ``aux`` (``<source>/aux<N>``)."""
        await self.set_value(f"{source}/aux{aux}", min(1.0, max(0.0, position)))

    async def set_send_enabled(self, source: str, aux: int, enabled: bool) -> None:
        """Enable/disable a send (``assign_aux<N>``; true == sent)."""
        await self.set_value(f"{source}/assign_aux{aux}", 1.0 if enabled else 0.0)

    async def set_preamp_gain(self, channel: str, position: float) -> None:
        """Set preamp gain as a 0..1 position over the console's range."""
        await self.set_value(f"{channel}/preampgain", min(1.0, max(0.0, position)))

    async def recall_project(self, project: str, scene: str | None = None) -> None:
        path = f"presets/proj/{project}" + (f"/{scene}" if scene else "")
        await self._send(
            "JM",
            p.encode_json(
                {
                    "id": "RestorePreset",
                    "url": "presets",
                    "presetTarget": "",
                    "presetTargetSlave": 0,
                    "presetFile": path,
                }
            ),
        )

    async def list_files(self, path: str, timeout: float = 5.0) -> list[dict[str, Any]]:
        """List console files, e.g. ``presets/proj`` or ``presets/proj/<file>``."""
        rid = random.randint(1, 0xFFFF)  # noqa: S311
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._file_waiters[rid] = fut
        await self._send("FR", struct.pack(">H", rid) + b"List" + path.encode() + b"\x00\x00")
        try:
            raw = await asyncio.wait_for(fut, timeout)
        finally:
            self._file_waiters.pop(rid, None)
        data = json.loads(raw.decode("utf-8", "replace"))
        files = data.get("files", []) if isinstance(data, dict) else []
        return [f for f in files if isinstance(f, dict)]

    # --------------------------------------------------------------- meters
    async def subscribe_meters(
        self, callback: Callable[[MeterFrame], None], local_port: int = 0
    ) -> int:
        """Stream live meters (~20 Hz per stream) to ``callback``; returns the UDP port.

        Re-registers automatically after a reconnect. Call :meth:`unsubscribe_meters` to stop.
        """
        self._close_meters()
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: MeterProtocol(self.host, self._dispatch_meter),
            local_addr=("0.0.0.0", local_port),  # noqa: S104 - console sends to our address
        )
        self._meter_transport = transport
        self._meter_cb = callback
        await self._send_meter_port()
        return int(transport.get_extra_info("sockname")[1])

    async def unsubscribe_meters(self) -> None:
        self._close_meters()

    def _close_meters(self) -> None:
        if self._meter_transport is not None:
            self._meter_transport.close()
        self._meter_transport = None
        self._meter_cb = None

    async def _send_meter_port(self) -> None:
        if self._meter_transport is None:
            return
        port = int(self._meter_transport.get_extra_info("sockname")[1])
        await self._send("UM", struct.pack("<H", port), p.METER_CBYTES)

    def _dispatch_meter(self, frame: MeterFrame) -> None:
        if self._meter_cb is not None:
            try:
                self._meter_cb(frame)
            except Exception:
                _LOGGER.exception("meter callback failed")

    # ------------------------------------------------------------ metadata
    @property
    def model(self) -> str | None:
        return self._str("global/mixer_name")

    @property
    def serial(self) -> str | None:
        return self._str("global/mixer_serial")

    @property
    def firmware(self) -> str | None:
        return self._str("global/mixer_version")

    def _str(self, path: str) -> str | None:
        v = self.get(path)
        return v if isinstance(v, str) and v else None

    def channel_count(self, kind: str) -> int:
        return sum(1 for c in self.state.children(kind) if c[:2] == "ch" and c[2:].isdigit())

    def channel_name(self, channel: str) -> str | None:
        for key in ("username", "name"):
            v = self.get(f"{channel}/{key}")
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None

    def is_linked(self, channel: str) -> bool:
        return bool(self.get_float(f"{channel}/link"))
