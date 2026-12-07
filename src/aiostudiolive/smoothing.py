"""Display smoothing and write coalescing for UIs such as Home Assistant.

* :class:`MeterSmoother` turns ~20 Hz meter levels into steady display values: instant
  attack, linear-in-dB release, peak hold, a level floor, and an optional cap on how often it
  emits. It keeps one small record per path, never a history of frames.
* :class:`WriteCoalescer` sends the latest value per key at most ``max_rate_hz`` times a second
  (latest value wins) and always delivers the final value, e.g. for fader drags.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass
from typing import Any

FLOOR_DB = -120.0


@dataclass(slots=True)
class _Ballistics:
    level: float
    peak: float
    peak_at: float
    updated_at: float


class UndeliveredWritesError(Exception):
    """Raised by :meth:`WriteCoalescer.flush` when sends failed; ``keys`` were not delivered."""

    def __init__(self, keys: list[Hashable], errors: list[BaseException]) -> None:
        super().__init__(f"{len(keys)} value(s) not delivered: {errors[0]!r}")
        self.keys = keys
        self.errors = errors


class MeterSmoother:
    """Meter ballistics for display.

    ``update(levels, now)`` takes ``{path: dBFS}`` and the current monotonic time in seconds,
    and returns ``{path: (level_db, peak_db)}`` rounded to ``resolution_db``. With
    ``max_rate_hz`` set, calls inside the interval return None so callers can push to a UI at a
    bounded rate.
    """

    def __init__(
        self,
        *,
        release_db_per_s: float = 20.0,
        peak_hold_s: float = 1.5,
        floor_db: float = FLOOR_DB,
        resolution_db: float = 0.5,
        max_rate_hz: float | None = 20.0,
    ) -> None:
        if release_db_per_s <= 0 or peak_hold_s < 0 or resolution_db <= 0:
            raise ValueError("invalid smoothing parameters")
        self.release = release_db_per_s
        self.hold = peak_hold_s
        self.floor = floor_db
        self.resolution = resolution_db
        self.interval = 0.0 if not max_rate_hz else 1.0 / max_rate_hz
        self._state: dict[str, _Ballistics] = {}
        self._last_emit: float | None = None

    def update(
        self, levels: Mapping[str, float], now: float
    ) -> dict[str, tuple[float, float]] | None:
        """Feed levels; empty updates (e.g. frames with no levels) change nothing."""
        if not levels:
            return None
        for path, raw in levels.items():
            db = max(self.floor, raw)
            st = self._state.get(path)
            if st is None:
                self._state[path] = _Ballistics(db, db, now, now)
                continue
            # elapsed time is tracked per path, so partial updates don't steal release time
            dt = max(0.0, now - st.updated_at)
            st.updated_at = now
            # instant attack, linear-in-dB release
            st.level = db if db >= st.level else max(db, st.level - self.release * dt)
            if db >= st.peak or now - st.peak_at > self.hold:
                st.peak, st.peak_at = db, now
        if self._last_emit is not None and now - self._last_emit < self.interval:
            return None
        self._last_emit = now
        return {p: (self._round(s.level), self._round(s.peak)) for p, s in self._state.items()}

    def _round(self, db: float) -> float:
        return max(self.floor, round(db / self.resolution) * self.resolution)

    @property
    def size(self) -> int:
        return len(self._state)


class WriteCoalescer:
    """Latest-value-wins sender with a per-key rate limit.

    ``submit(key, value)`` never blocks. The first value for a key is sent at once; values that
    arrive within the interval replace each other and the newest is sent when it ends.

    If a send fails, the key's newest value stays pending (a later ``submit`` for that key
    retries it) and :meth:`flush` raises :class:`UndeliveredWritesError`.
    """

    def __init__(
        self,
        send: Callable[[Hashable, Any], Awaitable[None]],
        max_rate_hz: float = 40.0,
    ) -> None:
        if max_rate_hz <= 0:
            raise ValueError("max_rate_hz must be positive")
        self._send = send
        self._interval = 1.0 / max_rate_hz
        self._pending: dict[Hashable, Any] = {}
        self._tasks: dict[Hashable, asyncio.Task[None]] = {}
        self._errors: list[BaseException] = []
        self.sent = 0

    def submit(self, key: Hashable, value: Any) -> None:
        self._pending[key] = value
        if key not in self._tasks:
            self._tasks[key] = asyncio.get_running_loop().create_task(self._run(key))

    async def _run(self, key: Hashable) -> None:
        try:
            while key in self._pending:
                value = self._pending[key]
                try:
                    await self._send(key, value)
                except Exception as err:  # reported through flush()
                    self._errors.append(err)
                    return  # newest value stays pending for a retry
                if self._pending.get(key) is value:
                    del self._pending[key]
                self.sent += 1
                await asyncio.sleep(self._interval)
        finally:
            self._tasks.pop(key, None)

    @property
    def pending_keys(self) -> list[Hashable]:
        return list(self._pending)

    async def flush(self) -> None:
        """Wait until every pending value has been sent.

        Raises :class:`UndeliveredWritesError` if any send failed since the last flush.
        Cancelling or timing out ``flush()`` does not cancel the sends it waits for;
        use :meth:`close` to stop them.
        """
        while self._tasks:
            # Shielded: a cancelled flush must not cancel the workers and strand pending values.
            await asyncio.shield(
                asyncio.gather(*list(self._tasks.values()), return_exceptions=True)
            )
        if self._errors:
            errors, self._errors = self._errors, []
            raise UndeliveredWritesError(self.pending_keys, errors)

    async def close(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._pending.clear()
