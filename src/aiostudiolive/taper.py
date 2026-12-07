"""Fader taper: convert between fader position (0..1) and dB.

Piecewise-linear in dB through calibration points. Initial points come from
measurements published in featherbear/presonus-studiolive-api PR #64; they are
re-checked against a StudioLive 24R (see docs/protocol.md).
"""

from __future__ import annotations

import math
from itertools import pairwise

MIN_DB = -84.0
MAX_DB = 10.0

# (position 0..1, dB)
CURVE: tuple[tuple[float, float], ...] = (
    (0.0, -84.0),
    (0.06, -60.0),
    (0.146, -40.0),
    (0.492, -10.0),
    (1.0, 10.0),
)


def position_to_db(position: float) -> float:
    """Fader position (0..1) to dB. Position 0 is -inf, reported as ``MIN_DB``."""
    position = min(1.0, max(0.0, position))
    for (p0, d0), (p1, d1) in pairwise(CURVE):
        if position <= p1:
            return d0 + (d1 - d0) * (position - p0) / (p1 - p0)
    return MAX_DB


def db_to_position(db: float) -> float:
    """dB to fader position (0..1); values below ``MIN_DB`` map to 0."""
    if math.isnan(db) or db <= MIN_DB:
        return 0.0
    if db >= MAX_DB:
        return 1.0
    for (p0, d0), (p1, d1) in pairwise(CURVE):
        if db <= d1:
            return p0 + (p1 - p0) * (db - d0) / (d1 - d0)
    return 1.0
