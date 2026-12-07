"""DCAs, pan, Fat Channel, routing, master section, recorder, scenes, health and firmware."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

import pytest

from aiostudiolive import StudioLiveClient, StudioLiveError
from aiostudiolive.client import high_pass_hz_to_position, high_pass_position_to_hz
from aiostudiolive.protocol import decode_pv
from aiostudiolive.testing import FakeMixer, default_values


async def _settle(cond: Callable[[], bool], timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def _received_pv(mixer: FakeMixer, key: str, count: int = 1) -> tuple[str, float, bytes]:
    """The ``count``-th PV the console received for ``key`` (waits for it)."""

    def matches() -> list[tuple[str, float, bytes]]:
        pvs = [decode_pv(x.payload) for x in mixer.received if x.code == "PV"]
        return [pv for pv in pvs if pv[0] == key]

    await _settle(lambda: len(matches()) >= count)
    return matches()[count - 1]


# --- DCA groups -------------------------------------------------------------------


def test_dca_paths() -> None:
    assert StudioLiveClient.dca(1) == "filtergroup/ch1"
    assert StudioLiveClient.dca(24) == "filtergroup/ch24"
    for bad in (0, 25):
        with pytest.raises(ValueError, match="DCA"):
            StudioLiveClient.dca(bad)


async def test_dca_volume_mute_solo(client: StudioLiveClient, mixer: FakeMixer) -> None:
    dca = client.dca(24)
    assert client.dca_name(24) == "DCA 24"
    await client.set_volume_db(dca, -10.0)
    _, _, flags = await _received_pv(mixer, "filtergroup/ch24/volume")
    assert flags == b"\x00\x01"  # DCA writes carry the group flag
    await client.set_mute(dca, True)
    await _settle(lambda: mixer.values["filtergroup/ch24/mute"] == 1.0)
    assert client.is_muted(dca)
    await client.set_solo(dca, True)
    await _settle(lambda: client.any_solo)


async def test_dca_named_on_console() -> None:
    values = default_values()
    values["filtergroup/ch3/username"] = "Band"
    m = FakeMixer(values)
    await m.start()
    try:
        c = StudioLiveClient("127.0.0.1", m.port)
        await c.connect(timeout=5)
        assert c.dca_name(3) == "Band"
        assert c.dca_name(4) == "DCA 4"
        await c.close()
    finally:
        await m.stop()


# --- pan --------------------------------------------------------------------------


async def test_pan(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.get_pan("line/ch1") == 0.5
    await client.set_pan("line/ch1", 0.2)
    await _settle(lambda: mixer.values["line/ch1/pan"] == pytest.approx(0.2))
    assert client.get_pan("line/ch1") == pytest.approx(0.2)
    await client.set_pan("line/ch1", 7)
    assert client.get_pan("line/ch1") == 1.0


async def test_send_pan_uses_the_stereo_pair(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await client.set_send_pan("line/ch2", 5, 0.25)
    assert (await _received_pv(mixer, "line/ch2/aux56_pan"))[1] == pytest.approx(0.25)
    await client.set_send_pan("line/ch2", 6, 0.75)  # either side of the pair
    assert (await _received_pv(mixer, "line/ch2/aux56_pan", 2))[1] == pytest.approx(0.75)
    assert client.get_send_pan("line/ch2", 5) == pytest.approx(0.75)


async def test_send_pan_rejects_mono_aux(client: StudioLiveClient) -> None:
    with pytest.raises(ValueError, match="stereo"):
        await client.set_send_pan("line/ch2", 1, 0.5)
    with pytest.raises(ValueError, match="aux must be"):
        client.get_send_pan("line/ch2", 0)


# --- Fat Channel ------------------------------------------------------------------


async def test_fat_channel_blocks(client: StudioLiveClient, mixer: FakeMixer) -> None:
    for block, path in (
        ("gate", "gate/on"),
        ("comp", "comp/on"),
        ("eq", "eq/eqallon"),
        ("limiter", "limit/limiteron"),
    ):
        assert not client.is_fat_channel_on("line/ch3", block)
        await client.set_fat_channel("line/ch3", block, True)
        await _settle(lambda p=path: mixer.values[f"line/ch3/{p}"] == 1.0)
        assert client.is_fat_channel_on("line/ch3", block)


async def test_fat_channel_rejects_missing_blocks(client: StudioLiveClient) -> None:
    with pytest.raises(ValueError, match="no gate"):
        await client.set_fat_channel("aux/ch1", "gate", True)  # buses have no gate
    with pytest.raises(ValueError, match="block must be"):
        await client.set_fat_channel("line/ch1", "reverb", True)
    with pytest.raises(ValueError, match="high-pass"):
        await client.set_high_pass("main/ch1", 0.5)


def test_high_pass_scale() -> None:
    assert high_pass_position_to_hz(0.0) is None  # off
    assert high_pass_position_to_hz(1.0) == pytest.approx(1000.0)
    assert high_pass_position_to_hz(0.22) == pytest.approx(55.0, abs=1.0)  # as UC shows it
    assert high_pass_hz_to_position(24.0) == 0.0
    assert high_pass_hz_to_position(5000.0) == 1.0
    assert high_pass_position_to_hz(high_pass_hz_to_position(120.0)) == pytest.approx(120.0)


async def test_high_pass_hz(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.get_high_pass_hz("line/ch1") is None
    await client.set_high_pass_hz("line/ch1", 80.0)
    await _settle(lambda: mixer.values["line/ch1/filter/hpf"] > 0)
    assert client.get_high_pass_hz("line/ch1") == pytest.approx(80.0, rel=1e-3)
    await client.set_high_pass_hz("line/ch1", None)
    await _settle(lambda: mixer.values["line/ch1/filter/hpf"] == 0.0)
    assert client.get_high_pass_hz("line/ch1") is None


# --- routing ----------------------------------------------------------------------


async def test_main_and_subgroup_assign(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.is_main_assigned("line/ch4")
    await client.set_main_assign("line/ch4", False)
    await _settle(lambda: mixer.values["line/ch4/lr"] == 0.0)
    assert not client.is_main_assigned("line/ch4")
    await client.set_subgroup_assign("line/ch4", "B", True)
    await _settle(lambda: mixer.values["line/ch4/sub2"] == 1.0)
    assert client.is_subgroup_assigned("line/ch4", 2)
    assert client.is_subgroup_assigned("line/ch4", "b")
    assert not client.is_subgroup_assigned("line/ch4", "A")


async def test_routing_rejects_buses_and_bad_groups(client: StudioLiveClient) -> None:
    with pytest.raises(ValueError, match="cannot be assigned"):
        await client.set_main_assign("aux/ch1", True)
    with pytest.raises(ValueError, match="cannot be assigned"):
        client.is_subgroup_assigned("main/ch1", "A")
    for bad in ("E", 0, 5, True):
        with pytest.raises(ValueError, match="subgroup"):
            await client.set_subgroup_assign("line/ch1", bad, True)


# --- master section ---------------------------------------------------------------


async def test_master_section(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.get_monitor_level() == 0.0
    await client.set_monitor_level(0.6)
    await _settle(lambda: mixer.values["mastersection/mon_level"] == pytest.approx(0.6))
    assert client.get_solo_level() == pytest.approx(0.65625)
    await client.set_solo_level(-1)
    assert client.get_solo_level() == 0.0
    assert not client.talkback_on
    await client.set_talkback(True)
    await _settle(lambda: mixer.values["mastersection/talkpressed"] == 1.0)
    assert client.talkback_on


# --- SD recorder ------------------------------------------------------------------


async def test_recorder_transport(client: StudioLiveClient) -> None:
    assert client.recorder_status == "Ready"
    assert not client.is_recording
    await client.recorder_record()
    await _settle(lambda: client.get_float("sdrecorder/transport/running") == 1.0)
    assert client.is_recording
    assert not client.is_playing  # recording, not playing back
    await client.recorder_stop()
    await _settle(lambda: not client.is_recording)
    assert client.get_float("sdrecorder/transport/stop") == 1.0
    await client.recorder_play()
    await _settle(lambda: client.is_playing)
    await client.recorder_stop()
    await _settle(lambda: not client.is_playing)


async def test_recorder_warnings() -> None:
    values = default_values()
    values["sdrecorder/transport/diskSpaceWarning"] = 1.0
    values["sdrecorder/transport/record_error"] = "0"  # the console's "no error"
    values["sdrecorder/transport/remainingTime"] = "01:02:03"
    m = FakeMixer(values)
    await m.start()
    try:
        c = StudioLiveClient("127.0.0.1", m.port)
        await c.connect(timeout=5)
        assert c.recorder_warnings == ["diskSpaceWarning"]
        assert c.recorder_remaining_time == "01:02:03"
        assert c.recorder_record_time is None
        await m.apply("sdrecorder/transport/record_error", 0.0, exclude=None)
        await c.close()
    finally:
        await m.stop()


# --- mute all ---------------------------------------------------------------------


async def test_mute_all_and_unmute_all(client: StudioLiveClient, mixer: FakeMixer) -> None:
    channels = ["line/ch1", "line/ch8", "aux/ch3", "main/ch1", "filtergroup/ch2"]
    await client.mute_all()
    await _settle(lambda: all(client.is_muted(c) for c in channels[:4]))
    await client.unmute_all()
    await _settle(lambda: not any(client.is_muted(c) for c in channels))
    assert mixer.values["mutegroup/allon"] == 0.0  # momentary controls


# --- scenes -----------------------------------------------------------------------


async def test_store_scene_uses_first_empty_slot(client: StudioLiveClient) -> None:
    file = await client.store_scene("proj1.proj", "Late show")
    assert file == "presets/proj/proj1.proj/02.Late show.scn"
    await _settle(lambda: client.loaded_scene == "Late show")
    titles = [f["title"] for f in await client.list_scenes("proj1.proj")]
    assert "Late show" in titles


async def test_store_scene_overwrites_a_given_slot(client: StudioLiveClient) -> None:
    file = await client.store_scene("proj1.proj", "Rehearsal", slot=1)
    assert file.endswith("/01.Rehearsal.scn")
    names = [f["name"] for f in await client.list_scenes("proj1.proj")]
    assert "01.scene1.scn" not in names


async def test_store_scene_rejections(client: StudioLiveClient, mixer: FakeMixer) -> None:
    for bad in ("", "  ", "a.b", "a/b"):
        with pytest.raises(ValueError, match="scene name"):
            await client.store_scene("proj1.proj", bad, slot=3)
    with pytest.raises(ValueError, match="slot"):
        await client.store_scene("proj1.proj", "x", slot=100)
    mixer.files["presets/proj/full.proj"] = [{"name": "01.a.scn", "title": "a"}]
    with pytest.raises(StudioLiveError, match="no empty"):
        await client.store_scene("full.proj", "x")
    await mixer.apply("presets/storedisabled", 1.0, exclude=None)
    await _settle(lambda: client.get_float("presets/storedisabled") == 1.0)
    with pytest.raises(StudioLiveError, match="disabled"):
        await client.store_scene("proj1.proj", "x", slot=3)


async def test_store_scene_times_out_without_confirmation(
    client: StudioLiveClient, mixer: FakeMixer
) -> None:
    mixer.silent = True
    with pytest.raises(StudioLiveError, match="did not confirm"):
        await client.store_scene("proj1.proj", "x", slot=3, timeout=0.2)


async def test_recall_scene_and_loaded_labels(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.loaded_project == "Project 1"
    assert client.loaded_scene == "Scene 1"
    await client.recall_scene("proj1.proj", "01.scene1.scn")
    await _settle(
        lambda: any(p.code == "JM" and b"RestorePreset" in p.payload for p in mixer.received)
    )
    jm = [p for p in mixer.received if p.code == "JM" and b"RestorePreset" in p.payload][-1]
    assert b"presets/proj/proj1.proj/01.scene1.scn" in jm.payload


# --- connection health ------------------------------------------------------------


async def test_ping_and_traffic_age(client: StudioLiveClient) -> None:
    age = client.seconds_since_traffic
    assert age is not None
    assert age < 5
    assert client.last_rtt is None
    rtt = await client.ping()
    assert 0 < rtt < 2
    assert client.last_rtt == rtt


async def test_ping_times_out(client: StudioLiveClient, mixer: FakeMixer) -> None:
    mixer.silent = True
    with pytest.raises(TimeoutError):
        await client.ping(timeout=0.2)


def test_traffic_age_unknown_before_connect() -> None:
    assert StudioLiveClient("127.0.0.1").seconds_since_traffic is None


# --- firmware ---------------------------------------------------------------------


async def test_firmware(client: StudioLiveClient) -> None:
    assert client.firmware == "3.4.0.111374"
    assert client.firmware_version_tuple == (3, 4, 0, 111374)
    assert client.firmware_version_tuple > (3, 3)
    assert client.firmware_date == "Mar 24 2026"


@pytest.fixture
async def odd_firmware_client() -> AsyncIterator[StudioLiveClient]:
    values = default_values()
    values["global/mixer_version"] = "3.4-beta"
    m = FakeMixer(values)
    await m.start()
    c = StudioLiveClient("127.0.0.1", m.port)
    await c.connect(timeout=5)
    yield c
    await c.close()
    await m.stop()


async def test_firmware_tuple_unparseable(odd_firmware_client: StudioLiveClient) -> None:
    assert odd_firmware_client.firmware == "3.4-beta"
    assert odd_firmware_client.firmware_version_tuple is None
