"""Asyncio client for PreSonus StudioLive Series III mixers.

Not affiliated with or endorsed by PreSonus Audio Electronics or Fender.
"""

from .client import CannotConnect, StudioLiveClient, StudioLiveError
from .state import State
from .taper import db_to_position, position_to_db

__all__ = [
    "CannotConnect",
    "State",
    "StudioLiveClient",
    "StudioLiveError",
    "__version__",
    "db_to_position",
    "position_to_db",
]

try:
    from ._version import __version__
except ImportError:  # pragma: no cover - source checkout without build
    __version__ = "0.0.0"
