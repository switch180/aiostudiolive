"""Reconnecting to a console that accepts connections but never sends its state."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable

import pytest

from aiostudiolive import DisconnectReason, StudioLiveClient
from aiostudiolive import client as client_mod
from aiostudiolive.testing import FakeMixer


@pytest.fixture(autouse=True)
def _fast_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod, "RECONNECT_MIN", 0.05)
    monkeypatch.setattr(client_mod, "RECONNECT_MAX", 0.4)
    monkeypatch.setattr(client_mod, "CONNECT_TIMEOUT", 0.15)


async def _settle(cond: Callable[[], bool], timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def test_hung_console_backs_off_with_one_reconnect_loop(
    client: StudioLiveClient, mixer: FakeMixer
) -> None:
    reasons: list[bool] = []
    client.on_connection(reasons.append)
    mixer.no_sync = True
    start = len(mixer.accepts)
    await mixer.drop_clients()
    await _settle(lambda: client.connection_state == "connecting")
    assert client.last_disconnect_reason == DisconnectReason.CLOSED_BY_PEER
    await _settle(lambda: len(mixer.accepts) >= start + 5)
    times = mixer.accepts[start:]
    gaps = [b - a for a, b in itertools.pairwise(times)]
    # one loop: attempts never overlap, and the delay keeps growing up to the cap
    assert all(g >= 0.15 for g in gaps)
    assert gaps[-1] > gaps[0]
    assert client.last_disconnect_reason == DisconnectReason.NO_REPLY  # TCP opens, no state
    assert client.reconnect_attempts >= 5
    assert client.disconnected_since is not None
    assert reasons == [False]

    mixer.no_sync = False
    await _settle(lambda: client.connected)
    assert client.connection_state == "connected"
    assert client.last_disconnect_reason is None
    assert client.connected_since is not None
    assert reasons == [False, True]


async def test_traffic_age_ignores_failed_attempts(
    client: StudioLiveClient, mixer: FakeMixer
) -> None:
    mixer.no_sync = True
    mixer.silent = True  # nothing at all arrives any more
    await mixer.drop_clients()
    await _settle(lambda: client.connection_state == "connecting")
    first = client.seconds_since_traffic
    assert first is not None
    count = len(mixer.accepts)
    await _settle(lambda: len(mixer.accepts) >= count + 2)
    later = client.seconds_since_traffic
    assert later is not None
    assert later > first  # reconnect attempts are not traffic


async def test_close_stops_reconnecting(client: StudioLiveClient, mixer: FakeMixer) -> None:
    mixer.no_sync = True
    await mixer.drop_clients()
    await _settle(lambda: client.connection_state == "connecting")
    await client.close()
    assert client.connection_state == "closed"
    count = len(mixer.accepts)
    await asyncio.sleep(0.6)
    assert len(mixer.accepts) == count


async def test_failed_first_connect_reports_reason(mixer: FakeMixer) -> None:
    mixer.no_sync = True
    c = StudioLiveClient("127.0.0.1", mixer.port)
    with pytest.raises(client_mod.CannotConnect):
        await c.connect(timeout=0.2)
    assert c.connection_state == "closed"
    assert c.last_disconnect_reason == DisconnectReason.NO_REPLY
    count = len(mixer.accepts)
    await asyncio.sleep(0.3)
    assert len(mixer.accepts) == count  # no background reconnects after a failed first connect


async def test_refused_and_last_rx(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.last_rx is not None
    port = mixer.port
    await mixer.stop()  # nothing listens any more
    c = StudioLiveClient("127.0.0.1", port)
    with pytest.raises(client_mod.CannotConnect):
        await c.connect(timeout=5)  # Windows reports a refused local port after ~2 s
    assert c.last_disconnect_reason == DisconnectReason.REFUSED


async def test_connection_dropped_right_after_sync_is_not_reported_connected(
    mixer: FakeMixer, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = StudioLiveClient._load_tree

    def load_then_drop(self: StudioLiveClient, tree: object) -> None:
        original(self, tree)
        self._lost(self._gen, DisconnectReason.CLOSED_BY_PEER)  # closes just after its state

    monkeypatch.setattr(StudioLiveClient, "_load_tree", load_then_drop)
    c = StudioLiveClient("127.0.0.1", mixer.port, auto_reconnect=False)
    reports: list[bool] = []
    c.on_connection(reports.append)
    with pytest.raises(client_mod.CannotConnect):
        await c.connect(timeout=2)
    assert reports == []  # never reported as connected, so no connected/disconnected flap
    assert c.connection_state == "closed"
    assert c.last_disconnect_reason == DisconnectReason.CLOSED_BY_PEER
