from __future__ import annotations

import asyncio

import pytest

from aiostudiolive import MeterSmoother, UndeliveredWritesError, WriteCoalescer


def test_instant_attack_and_linear_release() -> None:
    s = MeterSmoother(release_db_per_s=20, peak_hold_s=1.0, max_rate_hz=None)
    assert s.update({"aux/ch5": -60.0}, 0.0) == {"aux/ch5": (-60.0, -60.0)}
    assert s.update({"aux/ch5": -10.0}, 0.05) == {"aux/ch5": (-10.0, -10.0)}  # attack
    out = s.update({"aux/ch5": -80.0}, 0.55)  # 0.5 s later: falls 10 dB, peak held
    assert out == {"aux/ch5": (-20.0, -10.0)}
    out = s.update({"aux/ch5": -80.0}, 2.0)  # hold expired, release reached the signal
    assert out is not None
    level, peak = out["aux/ch5"]
    assert level == pytest.approx(-49.0)
    assert peak == -80.0


def test_floor_resolution_and_rate_limit() -> None:
    s = MeterSmoother(max_rate_hz=10, resolution_db=0.5)
    first = s.update({"line/ch1": -200.0, "line/ch2": -33.26}, 0.0)
    assert first == {"line/ch1": (-120.0, -120.0), "line/ch2": (-33.5, -33.5)}
    assert s.update({"line/ch1": -50.0}, 0.05) is None  # inside the 100 ms interval
    out = s.update({"line/ch1": -50.0}, 0.11)
    assert out is not None
    assert out["line/ch1"][0] == -50.0  # state still advanced while emission was skipped
    assert s.size == 2


def test_invalid_parameters() -> None:
    with pytest.raises(ValueError, match="invalid"):
        MeterSmoother(release_db_per_s=0)


async def test_coalescer_latest_value_wins() -> None:
    sent: list[tuple[str, float]] = []

    async def send(key: object, value: object) -> None:
        sent.append((str(key), float(value)))  # type: ignore[arg-type]

    c = WriteCoalescer(send, max_rate_hz=20)
    loop = asyncio.get_running_loop()
    start = loop.time()
    for i in range(100):  # a fast drag: 100 values, faster than the rate limit
        c.submit("aux/ch7/volume", i / 100)
        await asyncio.sleep(0.001)
    elapsed = loop.time() - start
    await c.flush()
    assert sent[0] == ("aux/ch7/volume", 0.0)
    assert sent[-1] == ("aux/ch7/volume", 0.99)  # final value always delivered
    assert len(sent) <= elapsed * 20 + 2  # never faster than 20 Hz
    assert len(sent) < 100
    assert c.sent == len(sent)


async def test_coalescer_keys_are_independent_and_close() -> None:
    sent: list[str] = []

    async def send(key: object, value: object) -> None:
        sent.append(str(key))

    c = WriteCoalescer(send, max_rate_hz=1)
    c.submit("a", 1)
    c.submit("b", 1)
    await asyncio.sleep(0.05)
    assert sorted(sent) == ["a", "b"]
    c.submit("a", 2)
    await c.close()
    assert sent.count("a") == 1  # pending value dropped on close
    with pytest.raises(ValueError, match="positive"):
        WriteCoalescer(send, max_rate_hz=0)


def test_empty_and_partial_updates_keep_per_path_release() -> None:
    s = MeterSmoother(release_db_per_s=20, peak_hold_s=0, max_rate_hz=None)
    s.update({"a": -10.0, "b": -10.0}, 0.0)
    assert s.update({}, 0.25) is None  # e.g. a frame with no levels: no effect
    s.update({"a": -80.0}, 0.5)  # only "a" updated at 0.5 s
    out = s.update({"b": -80.0}, 1.0)  # "b" has its own 1.0 s of release
    assert out is not None
    assert out["a"][0] == -20.0  # 0.5 s x 20 dB/s, not consumed by the empty update
    assert out["b"][0] == -30.0  # 1.0 s x 20 dB/s


async def test_coalescer_reports_and_retries_failed_sends() -> None:
    calls: list[float] = []
    fail = True

    async def send(key: object, value: object) -> None:
        calls.append(float(value))  # type: ignore[arg-type]
        if fail:
            raise ConnectionError("console offline")

    c = WriteCoalescer(send, max_rate_hz=1000)
    c.submit("main/ch1/volume", 0.5)
    c.submit("main/ch1/volume", 0.6)
    with pytest.raises(UndeliveredWritesError) as info:
        await c.flush()
    assert info.value.keys == ["main/ch1/volume"]  # newest value still pending
    assert isinstance(info.value.errors[0], ConnectionError)
    fail = False
    c.submit("main/ch1/volume", 0.7)  # a new submit retries with the newest value
    await c.flush()  # no error now
    assert calls[-1] == 0.7
    assert c.pending_keys == []


async def test_cancelled_flush_does_not_strand_pending_values() -> None:
    gate = asyncio.Event()
    calls: list[float] = []

    async def send(key: object, value: object) -> None:
        await gate.wait()
        calls.append(float(value))  # type: ignore[arg-type]

    c = WriteCoalescer(send, max_rate_hz=1000)
    c.submit("main/ch1/volume", 0.5)
    c.submit("main/ch1/volume", 0.6)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(c.flush(), 0.05)  # caller gives up; the send keeps going
    gate.set()
    await c.flush()
    assert calls[-1] == 0.6
    assert c.pending_keys == []
