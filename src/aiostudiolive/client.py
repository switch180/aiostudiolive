"""Asyncio client for PreSonus StudioLive Series III consoles."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import random
import struct
import time
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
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
DCA_GROUPS = 24
SUBGROUPS = ("A", "B", "C", "D")
ROUTABLE_KINDS = frozenset({"line", "return", "fxreturn", "talkback"})
FAT_CHANNEL_BLOCKS = {
    "gate": "gate/on",
    "comp": "comp/on",
    "eq": "eq/eqallon",
    "limiter": "limit/limiteron",
}
RECORDER_WARNINGS = ("diskSpaceWarning", "fileSizeWarning", "performanceWarning")

KEEPALIVE_INTERVAL = 1.0
LIVENESS_TIMEOUT = 5.0
CONNECT_TIMEOUT = 15.0
RECONNECT_MIN = 2.0
RECONNECT_MAX = 30.0


class DisconnectReason(StrEnum):
    """Why the connection to the console ended (or a connection attempt failed)."""

    NO_REPLY = "no_reply"  # connected, but the console stopped sending
    REFUSED = "refused"  # the console refused the connection
    UNREACHABLE = "unreachable"  # no answer at all (timeout, no route)
    CLOSED_BY_PEER = "closed_by_peer"  # the console closed or reset the connection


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
        self._last_rx: float | None = None
        self._last_rtt: float | None = None
        self._gen = 0  # connection generation; stale tasks from older connections are ignored
        self._session_tasks: set[asyncio.Task[None]] = set()
        self._reconnect_task: asyncio.Task[None] | None = None
        self._dead: asyncio.Event = asyncio.Event()
        self._connecting = False
        self.last_disconnect_reason: DisconnectReason | None = None
        self.connected_since: datetime | None = None
        self.disconnected_since: datetime | None = None
        self.reconnect_attempts = 0
        self._last_rx_wall: datetime | None = None
        self._tcp_open = False
        self._store_lock = asyncio.Lock()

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
        now = datetime.now(UTC)
        if value:
            self.connected_since, self.disconnected_since = now, None
        else:
            self.connected_since, self.disconnected_since = None, now
        for cb in list(self._conn_cbs):
            try:
                cb(value)
            except Exception:
                _LOGGER.exception("connection callback failed")

    # ------------------------------------------------------------ lifecycle
    @property
    def connection_state(self) -> str:
        """``"connected"``, ``"connecting"`` (first connect or reconnecting), ``"disconnected"``
        or ``"closed"`` (after :meth:`close`). See also :attr:`last_disconnect_reason`."""
        if self.connected:
            return "connected"
        if self._closing:
            return "closed"
        if self._connecting or (
            self._reconnect_task is not None and not self._reconnect_task.done()
        ):
            return "connecting"
        return "disconnected"

    async def connect(self, timeout: float = CONNECT_TIMEOUT) -> None:
        """Connect, subscribe, and wait for the full state dump."""
        self._closing = False
        try:
            await asyncio.wait_for(self._open(), timeout)
        except (TimeoutError, OSError, StudioLiveError) as err:
            # A failed first connect leaves nothing running (no reconnect loop).
            reason = self._attempt_reason(err)
            await self.close()
            self.last_disconnect_reason = reason
            raise CannotConnect(f"cannot connect to {self.host}:{self.port}: {err!r}") from err

    async def _open(self) -> None:
        """One connection attempt. Raises when the console doesn't complete the handshake."""
        self._gen += 1
        gen = self._gen
        self._connecting = True
        self._tcp_open = False
        try:
            self._synced.clear()
            self._subscribed.clear()
            self._dead = asyncio.Event()
            self._chunks.reset()
            self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
            self._tcp_open = True
            self._loop_time = asyncio.get_running_loop().time()
            self._spawn_session(self._read_loop(gen))
            sub = dict(p.SUBSCRIBE_DEFAULTS)
            sub["clientDescription"] = self.client_name
            await self._send("JM", p.encode_json(sub))
            synced = asyncio.ensure_future(self._synced.wait())
            dead = asyncio.ensure_future(self._dead.wait())
            try:
                await asyncio.wait({synced, dead}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                synced.cancel()
                dead.cancel()
            if not self._synced.is_set():
                raise StudioLiveError("connection closed before the console sent its state")
            self._spawn_session(self._keepalive_loop(gen))
            if self._meter_transport is not None:
                await self._send_meter_port()
            if self._dead.is_set():  # closed right after sending its state
                raise StudioLiveError("connection closed right after the console sent its state")
            self.last_disconnect_reason = None
            self._set_connected(True)
        except BaseException:
            await self._end_session()
            raise
        finally:
            self._connecting = False

    async def close(self) -> None:
        """Unsubscribe and stop; disables auto-reconnect."""
        self._closing = True
        self._gen += 1  # anything still running belongs to an old connection now
        self._close_meters()
        if self._writer and not self._writer.is_closing():
            with contextlib.suppress(Exception):
                await self._send("JM", p.encode_json({"id": "Unsubscribe"}))
        reconnect, self._reconnect_task = self._reconnect_task, None
        if reconnect is not None and reconnect is not asyncio.current_task():
            reconnect.cancel()
        await self._end_session()
        for task in list(self._tasks):
            if task is not asyncio.current_task():
                task.cancel()
        self._tasks.clear()

    async def _end_session(self) -> None:
        """Close the socket and stop this connection's tasks (not the reconnect loop)."""
        for task in list(self._session_tasks):
            if task is not asyncio.current_task():
                task.cancel()
        self._session_tasks.clear()
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        for fut in self._file_waiters.values():
            if not fut.done():
                fut.set_exception(StudioLiveError("connection lost"))
        self._file_waiters.clear()
        self._file_parts.clear()
        self._set_connected(False)

    def _spawn(self, coro: Any) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _spawn_session(self, coro: Any) -> None:
        task = self._spawn(coro)
        self._session_tasks.add(task)
        task.add_done_callback(self._session_tasks.discard)

    def _attempt_reason(self, err: BaseException) -> DisconnectReason:
        """Classify a failed connection attempt."""
        if isinstance(err, ConnectionRefusedError):
            return DisconnectReason.REFUSED
        if isinstance(err, StudioLiveError | ConnectionResetError):
            return DisconnectReason.CLOSED_BY_PEER
        if isinstance(err, TimeoutError) and self._tcp_open:
            return DisconnectReason.NO_REPLY  # connected, but the console never sent its state
        return DisconnectReason.UNREACHABLE

    def _lost(self, gen: int, reason: DisconnectReason) -> None:
        """A connection of generation ``gen`` ended. Ignored for stale or unfinished ones."""
        if gen != self._gen or self._closing:
            return
        if self._connecting:
            self._dead.set()  # the attempt in progress fails on its own
            return
        self._gen += 1
        self.last_disconnect_reason = reason
        self.reconnect_attempts = 0
        _LOGGER.debug("lost connection to %s: %s", self.host, reason)
        self._spawn(self._after_loss())

    async def _after_loss(self) -> None:
        await self._end_session()
        if not self.auto_reconnect or self._closing:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = self._spawn(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        delay = RECONNECT_MIN
        lost_at = time.monotonic()
        while not self._closing:
            await asyncio.sleep(delay)
            self.reconnect_attempts += 1
            try:
                await asyncio.wait_for(self._open(), CONNECT_TIMEOUT)
            except (TimeoutError, OSError, StudioLiveError) as err:
                self.last_disconnect_reason = self._attempt_reason(err)
                delay = min(delay * 2, RECONNECT_MAX)
                if self.reconnect_attempts == 1:
                    _LOGGER.warning(
                        "cannot reconnect to %s (%s); retrying",
                        self.host,
                        self.last_disconnect_reason,
                    )
                else:
                    _LOGGER.debug(
                        "reconnect %d to %s failed (%s); next try in %.0f s",
                        self.reconnect_attempts,
                        self.host,
                        self.last_disconnect_reason,
                        delay,
                    )
                continue
            _LOGGER.info(
                "reconnected to %s after %s (%d attempts)",
                self.host,
                _duration(time.monotonic() - lost_at),
                self.reconnect_attempts,
            )
            return

    # -------------------------------------------------------------- I/O
    async def _send(
        self, code: str, payload: bytes = b"", cbytes: bytes = p.DEFAULT_CBYTES
    ) -> None:
        if self._writer is None:
            raise StudioLiveError("not connected")
        self._writer.write(p.build(code, payload, cbytes))
        await self._writer.drain()

    def _touch(self) -> None:
        """Record that bytes arrived from the console."""
        self._loop_time = asyncio.get_running_loop().time()
        self._last_rx = time.monotonic()
        self._last_rx_wall = datetime.now(UTC)

    async def _keepalive_loop(self, gen: int) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                # Liveness is "any byte received": the console streams state changes and
                # periodic updates, and it does not reliably answer the keepalive itself.
                if loop.time() - self._loop_time > LIVENESS_TIMEOUT:
                    _LOGGER.debug("no traffic from %s for %.0f s", self.host, LIVENESS_TIMEOUT)
                    self._lost(gen, DisconnectReason.NO_REPLY)
                    return
                rid = random.randint(0, 0xFFFF)  # noqa: S311 - not security sensitive
                await self._send("KA")
                await self._send("FR", struct.pack(">H", rid) + b"Ftbr\x00\x00")
        except (OSError, StudioLiveError):
            self._lost(gen, DisconnectReason.CLOSED_BY_PEER)

    async def _read_loop(self, gen: int) -> None:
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
            _LOGGER.debug("read error from %s: %r", self.host, err)
        self._lost(gen, DisconnectReason.CLOSED_BY_PEER)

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
        elif code == "MB":
            if pkt.payload[:4] == b"mt64":
                for kind, flags in p.decode_mute_bitmap(pkt.payload).items():
                    for idx, muted in enumerate(flags, start=1):
                        path = "main/ch1/mute" if kind == "main" else f"{kind}/ch{idx}/mute"
                        self._update(path, 1.0 if muted else 0.0)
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
        await self.set_value(f"{channel}/volume", _clamp01(position))

    def get_volume(self, channel: str) -> float | None:
        v = self.get_float(f"{channel}/volume")
        return None if v is None else min(1.0, max(0.0, v))

    async def set_volume_db(self, channel: str, db: float) -> None:
        """Set a fader in dB (-84 is the bottom, -inf allowed; NaN and +inf are rejected)."""
        if math.isnan(db) or db == math.inf:
            raise ValueError("dB value must be a number below +inf")
        await self.set_volume(channel, db_to_position(db))

    def get_volume_db(self, channel: str) -> float | None:
        pos = self.get_volume(channel)
        return None if pos is None else position_to_db(pos)

    async def step_volume_db(self, channel: str, delta_db: float) -> float:
        """Move a fader by ``delta_db`` dB; returns the new dB value."""
        if not math.isfinite(delta_db):
            raise ValueError("dB step must be a finite number")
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
        await self.set_value(f"{source}/aux{aux}", _clamp01(position))

    async def set_send_enabled(self, source: str, aux: int, enabled: bool) -> None:
        """Enable/disable a send (``assign_aux<N>``; true == sent)."""
        await self.set_value(f"{source}/assign_aux{aux}", 1.0 if enabled else 0.0)

    async def set_preamp_gain(self, channel: str, position: float) -> None:
        """Set preamp gain as a 0..1 position over the console's range."""
        await self.set_value(f"{channel}/preampgain", _clamp01(position))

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
            self._file_parts.pop(rid, None)
        data = json.loads(raw.decode("utf-8", "replace"))
        files = data.get("files", []) if isinstance(data, dict) else []
        return [f for f in files if isinstance(f, dict)]

    # DCA groups ------------------------------------------------------------
    @staticmethod
    def dca(group: int) -> str:
        """Channel id of DCA group ``group`` (1-24), for the volume/mute/solo methods.

        ``await client.set_mute(client.dca(3), True)``
        """
        if not 1 <= group <= DCA_GROUPS:
            raise ValueError(f"DCA group must be 1-{DCA_GROUPS}")
        return f"filtergroup/ch{group}"

    def dca_name(self, group: int) -> str:
        return self.channel_name(self.dca(group)) or f"DCA {group}"

    # pan -------------------------------------------------------------------
    def get_pan(self, channel: str) -> float | None:
        return self.get_float(f"{channel}/pan")

    def _send_pan_path(self, source: str, aux: int) -> str:
        if aux < 1:
            raise ValueError("aux must be 1 or higher")
        first = aux if aux % 2 else aux - 1
        if not (self.is_linked(f"aux/ch{first}") or self.is_linked(f"aux/ch{first + 1}")):
            raise ValueError(f"aux {aux} is not part of a stereo pair; only stereo sends pan")
        return f"{source}/aux{first}{first + 1}_pan"

    def get_send_pan(self, source: str, aux: int) -> float | None:
        return self.get_float(self._send_pan_path(source, aux))

    # Fat Channel -------------------------------------------------------------
    def _fat_path(self, channel: str, block: str) -> str:
        sub = FAT_CHANNEL_BLOCKS.get(block)
        if sub is None:
            raise ValueError(f"block must be one of {', '.join(FAT_CHANNEL_BLOCKS)}")
        path = f"{channel}/{sub}"
        if self.get(path) is None:
            raise ValueError(f"{channel} has no {block}")
        return path

    async def set_fat_channel(self, channel: str, block: str, on: bool) -> None:
        """Switch a Fat Channel block ("gate", "comp", "eq" or "limiter") on or off."""
        await self.set_value(self._fat_path(channel, block), 1.0 if on else 0.0)

    def is_fat_channel_on(self, channel: str, block: str) -> bool:
        return bool(self.get_float(self._fat_path(channel, block)))

    async def set_high_pass(self, channel: str, position: float) -> None:
        """Set the high-pass filter as a 0..1 position over its range; 0 switches it off."""
        path = f"{channel}/filter/hpf"
        if self.get(path) is None:
            raise ValueError(f"{channel} has no high-pass filter")
        await self.set_value(path, _clamp01(position))

    def get_high_pass(self, channel: str) -> float | None:
        return self.get_float(f"{channel}/filter/hpf")

    async def set_high_pass_hz(self, channel: str, hz: float | None) -> None:
        """Set the high-pass cutoff in Hz (24-1000); ``None`` switches the filter off."""
        await self.set_high_pass(channel, 0.0 if hz is None else high_pass_hz_to_position(hz))

    def get_high_pass_hz(self, channel: str) -> float | None:
        """High-pass cutoff in Hz, or None when the filter is off (or unknown)."""
        pos = self.get_high_pass(channel)
        return None if pos is None else high_pass_position_to_hz(pos)

    # routing ---------------------------------------------------------------
    def _route_path(self, channel: str, param: str) -> str:
        kind = channel.split("/", 1)[0]
        if kind not in ROUTABLE_KINDS:
            raise ValueError(f"{kind} channels cannot be assigned to main or subgroups")
        return f"{channel}/{param}"

    async def set_main_assign(self, channel: str, assigned: bool) -> None:
        """Assign a channel to the main mix, or remove it."""
        await self.set_value(self._route_path(channel, "lr"), 1.0 if assigned else 0.0)

    def is_main_assigned(self, channel: str) -> bool:
        return bool(self.get_float(self._route_path(channel, "lr")))

    @staticmethod
    def _subgroup_index(group: str | int) -> int:
        if isinstance(group, str) and group.upper() in SUBGROUPS:
            return SUBGROUPS.index(group.upper()) + 1
        if isinstance(group, int) and not isinstance(group, bool) and 1 <= group <= 4:
            return group
        raise ValueError("subgroup must be 'A'-'D' or 1-4")

    async def set_subgroup_assign(self, channel: str, group: str | int, assigned: bool) -> None:
        """Assign a channel to subgroup A-D (or 1-4), or remove it."""
        path = self._route_path(channel, f"sub{self._subgroup_index(group)}")
        await self.set_value(path, 1.0 if assigned else 0.0)

    def is_subgroup_assigned(self, channel: str, group: str | int) -> bool:
        path = self._route_path(channel, f"sub{self._subgroup_index(group)}")
        return bool(self.get_float(path))

    # master section --------------------------------------------------------
    def get_monitor_level(self) -> float | None:
        v = self.get_float("mastersection/mon_level")
        return None if v is None else _clamp01(v)

    async def set_solo_level(self, position: float) -> None:
        """Solo bus level as a 0..1 position."""
        await self.set_value("mastersection/solo_level", _clamp01(position))

    def get_solo_level(self) -> float | None:
        v = self.get_float("mastersection/solo_level")
        return None if v is None else _clamp01(v)

    @property
    def talkback_on(self) -> bool:
        return bool(self.get_float("mastersection/talkpressed"))

    # SD recorder -----------------------------------------------------------
    @property
    def recorder_status(self) -> str | None:
        """The recorder's status text, e.g. "Ready"."""
        return self._str("sdrecorder/status")

    @property
    def is_recording(self) -> bool:
        return bool(self.get_float("sdrecorder/transport/record"))

    @property
    def recorder_record_time(self) -> str | None:
        return self._str("sdrecorder/transport/currentRecordTime")

    @property
    def recorder_remaining_time(self) -> str | None:
        return self._str("sdrecorder/transport/remainingTime")

    @property
    def recorder_warnings(self) -> list[str]:
        """Active recorder warnings (disk space, file size, performance, record error)."""
        out = [w for w in RECORDER_WARNINGS if self.get_float(f"sdrecorder/transport/{w}")]
        err = self._str("sdrecorder/transport/record_error")
        if err and err != "0":
            out.append(err)
        return out

    # scenes ----------------------------------------------------------------
    async def recall_scene(self, project: str, scene: str, timeout: float = 5.0) -> None:
        """Recall ``scene`` (a file name from :meth:`list_scenes`) of ``project``.

        Raises :class:`StudioLiveError` when the scene isn't stored in that project.
        """
        _check_file_name(scene, ".scn")
        names = [f.get("name") for f in await self.list_scenes(project, timeout)]
        if scene not in names or "Empty Location" in scene:
            raise StudioLiveError(f"no scene {scene} in {project}")
        await self.recall_project(project, scene)

    async def _require_project(self, project: str, timeout: float) -> None:
        _check_file_name(project, ".proj")
        names = [f.get("name") for f in await self.list_files("presets/proj", timeout)]
        if project not in names or "Empty Location" in project:
            raise StudioLiveError(f"no project {project} on the console")

    async def list_scenes(self, project: str, timeout: float = 5.0) -> list[dict[str, Any]]:
        """Scene slots of ``project`` (a file name from ``list_files("presets/proj")``).

        Unused slots are listed too, titled ``"* Empty Location *"``.
        """
        _check_file_name(project, ".proj")
        return await self.list_files(f"presets/proj/{project}", timeout)

    async def store_scene(
        self, project: str, name: str, slot: int | None = None, timeout: float = 5.0
    ) -> str:
        """Save the current mix as scene ``name`` in ``project``; returns the scene file.

        ``slot`` (1-99) picks an empty scene slot; by default the first empty one is used.
        Occupied slots are refused (overwriting isn't supported). Raises
        :class:`StudioLiveError` when scene storing is disabled on the console, the project
        doesn't exist, the slot is in use or none is free, or the console doesn't confirm.
        """
        if not name.strip() or any(c in name for c in _BAD_NAME_CHARS):
            raise ValueError("scene name must be non-empty, without dots, slashes or NULs")
        if slot is not None and not 1 <= slot <= 99:
            raise ValueError("slot must be 1-99")
        if self.get_float("presets/storedisabled"):
            raise StudioLiveError("storing scenes is disabled on the console")
        async with self._store_lock:
            return await self._store_scene(project, name, slot, timeout)

    async def _store_scene(self, project: str, name: str, slot: int | None, timeout: float) -> str:
        await self._require_project(project, timeout)
        empty = _empty_slots(await self.list_scenes(project, timeout))
        if slot is None:
            if not empty:
                raise StudioLiveError(f"no empty scene slot in {project}")
            slot = empty[0]
        elif slot not in empty:
            raise StudioLiveError(f"scene slot {slot} of {project} is in use")
        file = f"presets/proj/{project}/{slot:02d}.{name.strip()}.scn"
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def _on_reply(msg: dict[str, Any]) -> None:
            stored = msg.get("id") == "StoredPreset" and msg.get("presetFile") == file
            if stored and not fut.done():
                fut.set_result(None)

        remove = self.on_json(_on_reply)
        try:
            await self._send(
                "JM",
                p.encode_json(
                    {"id": "StorePreset", "url": "presets", "presetTarget": "", "presetFile": file}
                ),
            )
            await asyncio.wait_for(fut, timeout)
        except TimeoutError as err:
            raise StudioLiveError(f"console did not confirm storing {file}") from err
        finally:
            remove()
        return file

    @property
    def loaded_project(self) -> str | None:
        """Title (or file name) of the loaded project."""
        return self._str("presets/loaded_project_title") or self._str("presets/loaded_project_name")

    @property
    def loaded_scene(self) -> str | None:
        """Title (or file name) of the loaded scene."""
        return self._str("presets/loaded_scene_title") or self._str("presets/loaded_scene_name")

    # connection health -----------------------------------------------------
    @property
    def seconds_since_traffic(self) -> float | None:
        """Seconds since the console last sent anything (None before the first packet)."""
        return None if self._last_rx is None else time.monotonic() - self._last_rx

    @property
    def last_rx(self) -> datetime | None:
        """When the console last sent anything (UTC), or None."""
        return self._last_rx_wall

    @property
    def last_rtt(self) -> float | None:
        """Round-trip time of the last successful :meth:`ping`, in seconds."""
        return self._last_rtt

    async def ping(self, timeout: float = 2.0) -> float:
        """Measure a request/response round trip to the console, in seconds.

        Raises ``TimeoutError`` when the console does not answer in time.
        """
        start = time.monotonic()
        await self.list_files("presets/proj", timeout)
        self._last_rtt = time.monotonic() - start
        return self._last_rtt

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
        """Firmware version string, e.g. ``"3.4.0.111374"``."""
        return self._str("global/mixer_version")

    @property
    def firmware_date(self) -> str | None:
        """Firmware build date as the console reports it, e.g. ``"Mar 24 2026"``."""
        return self._str("global/mixer_version_date")

    @property
    def firmware_version_tuple(self) -> tuple[int, ...] | None:
        """Firmware version as integers for comparison, e.g. ``(3, 4, 0, 111374)``."""
        fw = self.firmware
        if fw is None:
            return None
        parts = fw.strip().split(".")
        if not all(p.isascii() and p.isdigit() for p in parts):
            return None
        return tuple(int(p) for p in parts)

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


def _clamp01(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("value must be a finite number")
    return min(1.0, max(0.0, value))


_BAD_NAME_CHARS = frozenset((".", "/", "\\", "\x00"))
HPF_MIN_HZ = 24.0
HPF_MAX_HZ = 1000.0
HPF_MIN_POSITION = 0.001  # smallest "on" position; 0 is off


def high_pass_position_to_hz(position: float) -> float | None:
    """High-pass position (0..1) to Hz on the console's log scale; 0 (off) gives None."""
    if position <= 0:
        return None
    return float(HPF_MIN_HZ * (HPF_MAX_HZ / HPF_MIN_HZ) ** min(1.0, position))


def high_pass_hz_to_position(hz: float) -> float:
    """High-pass cutoff in Hz to a 0..1 position (clamped to the console's 24-1000 Hz range).

    Position 0 means "off", so the lowest cutoff maps just above it and never switches the
    filter off. Raises ``ValueError`` for non-finite values.
    """
    if not math.isfinite(hz):
        raise ValueError("cutoff must be a finite number of Hz")
    hz = min(HPF_MAX_HZ, max(HPF_MIN_HZ, hz))
    pos = math.log(hz / HPF_MIN_HZ) / math.log(HPF_MAX_HZ / HPF_MIN_HZ)
    return max(HPF_MIN_POSITION, pos)


def _empty_slots(files: list[dict[str, Any]]) -> list[int]:
    out = []
    for f in files:
        title, fname = str(f.get("title", "")), str(f.get("name", ""))
        prefix = fname[:2]
        if "Empty Location" in title and prefix.isascii() and prefix.isdigit():
            out.append(int(prefix))
    return sorted(out)


def _check_file_name(name: str, ext: str) -> None:
    """A single console file name with extension ``ext`` (no paths)."""
    if (
        not name.endswith(ext)
        or len(name) <= len(ext)
        or ".." in name
        or any(c in name for c in ("/", "\\", "\x00"))
    ):
        raise ValueError(f"expected a {ext} file name without a path, got {name!r}")


def _duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"
