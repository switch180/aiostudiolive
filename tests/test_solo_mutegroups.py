from __future__ import annotations

import asyncio

import pytest

from aiostudiolive import StudioLiveClient
from aiostudiolive.testing import FakeMixer


async def _settle(cond, timeout: float = 2.0) -> None:  # type: ignore[no-untyped-def]
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def test_solo_sets_console_indicator(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.any_solo is False
    await client.set_solo("line/ch2", True)
    await _settle(lambda: client.any_solo)
    assert mixer.values["line/ch2/solo"] == 1.0
    await client.toggle_solo("line/ch2")
    await _settle(lambda: not client.any_solo)
    assert not client.is_soloed("line/ch2")


async def test_solo_follows_linked_aux_pair(client: StudioLiveClient, mixer: FakeMixer) -> None:
    await client.set_solo("aux/ch5", True)
    await _settle(lambda: client.is_soloed("aux/ch6"))
    await client.set_solo("aux/ch6", False)
    await _settle(lambda: not client.is_soloed("aux/ch5"))


@pytest.mark.parametrize("channel", ["main/ch1", "fxbus/ch1", "talkback/ch1"])
async def test_solo_rejected_where_unsupported(client: StudioLiveClient, channel: str) -> None:
    with pytest.raises(ValueError, match="no solo"):
        await client.set_solo(channel, True)


async def test_mute_groups(client: StudioLiveClient, mixer: FakeMixer) -> None:
    assert client.mute_group_name(3) == "Mute group 3"
    await client.set_mute_group(3, True)
    await _settle(lambda: mixer.values.get("mutegroup/mutegroup3") == 1.0)
    assert client.is_mute_group_active(3)
    await client.set_mute_group(3, False)
    await _settle(lambda: mixer.values.get("mutegroup/mutegroup3") == 0.0)
    with pytest.raises(ValueError, match="1-8"):
        await client.set_mute_group(9, True)


async def test_mute_group_named_on_console() -> None:
    from aiostudiolive.testing import default_values

    values = default_values()
    values["mutegroup/mutegroup1username"] = "Speakers"
    m = FakeMixer(values)
    await m.start()
    c = StudioLiveClient("127.0.0.1", m.port)
    try:
        await c.connect(timeout=5)
        assert c.mute_group_name(1) == "Speakers"
    finally:
        await c.close()
        await m.stop()


async def test_linked_input_pair_mirrors_mute() -> None:
    from aiostudiolive.testing import default_values

    values = default_values()
    values["line/ch1/link"] = values["line/ch2/link"] = 1.0
    m = FakeMixer(values)
    await m.start()
    c = StudioLiveClient("127.0.0.1", m.port)
    try:
        await c.connect(timeout=5)
        await c.set_mute("line/ch2", True)
        await _settle(lambda: c.is_muted("line/ch1"))
    finally:
        await c.close()
        await m.stop()


async def test_integer_solo_value_keeps_indicator_on() -> None:
    from aiostudiolive.testing import default_values

    values = default_values()
    values["line/ch1/solo"] = 1  # integer, as a loaded console state can carry
    values["mastersection/anysolo"] = 1.0
    m = FakeMixer(values)
    await m.start()
    c = StudioLiveClient("127.0.0.1", m.port)
    try:
        await c.connect(timeout=5)
        await c.set_solo("line/ch2", True)
        await _settle(lambda: c.is_soloed("line/ch2"))
        await c.set_solo("line/ch2", False)
        # Barrier: the console handles one client's changes in order, so once this mute
        # lands, the solo-off before it has been applied.
        await c.set_mute("line/ch3", True)
        await _settle(lambda: m.values.get("line/ch3/mute") == 1.0)
        assert m.values["line/ch2/solo"] == 0.0
        assert m.values["mastersection/anysolo"] == 1.0  # line/ch1 is still soloed
        assert c.any_solo
    finally:
        await c.close()
        await m.stop()
