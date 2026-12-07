from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from aiostudiolive import StudioLiveClient
from aiostudiolive.testing import FakeMixer


@pytest.fixture
async def mixer() -> AsyncIterator[FakeMixer]:
    m = FakeMixer()
    await m.start()
    yield m
    await m.stop()


@pytest.fixture
async def client(mixer: FakeMixer) -> AsyncIterator[StudioLiveClient]:
    c = StudioLiveClient("127.0.0.1", mixer.port)
    await c.connect(timeout=5)
    yield c
    await c.close()
