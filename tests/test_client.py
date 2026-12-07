from __future__ import annotations

import asyncio
import struct

import pytest

import aiostudiolive.client as cl
from aiostudiolive import CannotConnect, StudioLiveClient
from aiostudiolive.testing import FakeMixer


async def _settle(cond, timeout: float = 2.0) -> None:  # type: ignore[no-untyped-def]
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def test_connect_loads_state(client: StudioLiveClient) -> None:
    assert client.connected
    assert client.model == "StudioLive 24R"
    assert client.serial == "TEST0001"
    assert client.channel_count("aux") == 8
    assert client.channel_name("aux/ch5") == "Monitors"
    assert client.channel_name("line/ch3") == "Ch. 3"
    assert client.is_linked("aux/ch5")


async def test_access_code_redacted(client: StudioLiveClient) -> None:
    assert client.state.redacted()["permissions/access_code"] == "**REDACTED**"
    assert "99999" not in repr(client.state.redacted())


async def test_mute_mirrors_linked_pair(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await client.set_mute("aux/ch5", True)
    await _settle(lambda: client.is_muted("aux/ch6"))
    assert mixer.values["aux/ch5/mute"] == 1.0
    await client.toggle_mute("aux/ch5")
    await _settle(lambda: not client.is_muted("aux/ch6"))


async def test_volume_db_and_ms_echo(client: StudioLiveClient, mixer: FakeMixer) -> None:
    changes: list[tuple[str, object]] = []
    client.on_change(lambda k, v: changes.append((k, v)))
    await client.set_volume_db("aux/ch7", -10.0)
    await _settle(lambda: abs(mixer.values["aux/ch7/volume"] - 0.492) < 1e-3)
    new_db = await client.step_volume_db("aux/ch7", 1.0)
    assert new_db == pytest.approx(-9.0, abs=0.01)
    await _settle(lambda: any(k == "aux/ch7/volume" for k, _ in changes))


async def test_remote_change_is_pushed(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await mixer.apply("aux/ch3/volume", 0.25, exclude=None)
    await _settle(lambda: abs((client.get_volume("aux/ch3") or 0) - 0.25) < 1e-3)
    await mixer.apply("line/ch2/mute", 1.0, exclude=None)
    await _settle(lambda: client.is_muted("line/ch2"))


async def test_sends_and_preamp(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await client.set_send_level("line/ch1", 5, 0.3)
    await client.set_send_enabled("line/ch1", 5, False)
    await client.set_preamp_gain("line/ch1", 2.0)  # clamped
    await _settle(lambda: mixer.values.get("line/ch1/preampgain") == 1.0)
    assert mixer.values["line/ch1/aux5"] == pytest.approx(0.3)
    assert mixer.values["line/ch1/assign_aux5"] == 0.0


async def test_list_files_and_recall(client: StudioLiveClient, mixer: FakeMixer) -> None:
    files = await client.list_files("presets/proj")
    assert files[0]["title"] == "Project 1"
    await client.recall_project("proj1.proj", "scene1.scn")
    await _settle(
        lambda: any(p.code == "JM" and b"RestorePreset" in p.payload for p in mixer.received)
    )


async def test_chunked_state() -> None:
    m = FakeMixer(chunked=True)
    await m.start()
    c = StudioLiveClient("127.0.0.1", m.port)
    try:
        await c.connect(timeout=5)
        assert c.model == "StudioLive 24R"
    finally:
        await c.close()
        await m.stop()


async def test_connect_refused() -> None:
    c = StudioLiveClient("127.0.0.1", 1, auto_reconnect=False)
    with pytest.raises(CannotConnect):
        await c.connect(timeout=2)


async def test_reconnect_after_drop(mixer: FakeMixer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cl, "RECONNECT_MIN", 0.05)
    events: list[bool] = []
    c = StudioLiveClient("127.0.0.1", mixer.port)
    c.on_connection(events.append)
    await c.connect(timeout=5)
    try:
        await mixer.drop_clients()
        await _settle(lambda: events[-1] is False)
        await _settle(lambda: c.connected, timeout=5)
        assert events == [True, False, True]
    finally:
        await c.close()
    assert c.connected is False


async def test_close_stops_reconnect(mixer: FakeMixer) -> None:
    c = StudioLiveClient("127.0.0.1", mixer.port)
    await c.connect(timeout=5)
    await c.close()
    await asyncio.sleep(0.1)
    assert not c.connected
    assert not c._tasks


async def test_keepalive_sent(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await _settle(lambda: any(p.code == "KA" for p in mixer.received), timeout=3)
    assert any(p.code == "FR" and b"Ftbr" in p.payload for p in mixer.received)


async def test_failed_connect_leaves_nothing_running() -> None:
    c = StudioLiveClient("127.0.0.1", 1)  # auto_reconnect on
    with pytest.raises(CannotConnect):
        await c.connect(timeout=2)
    await asyncio.sleep(0.1)
    assert not c._tasks


async def test_bad_packets_do_not_kill_session(client: StudioLiveClient, mixer: FakeMixer) -> None:
    from aiostudiolive import protocol as p

    await mixer.broadcast("ZB", b"\x00" * 4 + b"not zlib")
    await mixer.broadcast("CK", b"\x00" * 4 + struct.pack("<III", 5, 10, 3) + b"abc")
    await mixer.broadcast("JM", p.encode_json({"id": "x"})[:6])
    await mixer.apply("aux/ch2/mute", 1.0, exclude=None)
    await _settle(lambda: client.is_muted("aux/ch2"))
    assert client.connected


async def test_non_numeric_values_are_ignored(client: StudioLiveClient) -> None:
    client.state.values["aux/ch1/volume"] = "garbage"
    client.state.values["aux/ch2/volume"] = float("nan")
    assert client.get_volume("aux/ch1") is None
    assert client.get_volume("aux/ch2") is None
    assert client.get_volume_db("aux/ch1") is None
