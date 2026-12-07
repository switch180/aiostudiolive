"""Flattened state store built from the console's ``Synchronize`` tree."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

REDACTED = "**REDACTED**"
MAX_KEYS = 200_000
MAX_KEY_LEN = 256
SENSITIVE_KEYS = frozenset({"permissions/access_code", "access_code"})


@dataclass(slots=True)
class Range:
    min: float
    max: float
    default: float | None = None
    units: str | None = None


class State:
    """Key/value view of the mixer state, keyed by ``/``-separated paths."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.ranges: dict[str, Range] = {}
        self.enums: dict[str, list[str]] = {}

    def load_tree(self, tree: dict[str, Any]) -> None:
        fresh = State()
        fresh._walk(tree, "")
        self.values, self.ranges, self.enums = fresh.values, fresh.ranges, fresh.enums

    def _walk(self, node: dict[str, Any], prefix: str) -> None:
        values = node.get("values")
        if isinstance(values, dict):
            for key, val in values.items():
                if len(self.values) < MAX_KEYS:
                    self.values[prefix + key] = val
        ranges = node.get("ranges")
        if isinstance(ranges, dict):
            for key, rng in ranges.items():
                if not isinstance(rng, dict):
                    continue
                lo, hi = rng.get("min"), rng.get("max")
                if isinstance(lo, int | float) and isinstance(hi, int | float):
                    units = rng.get("units")
                    self.ranges[prefix + key] = Range(
                        float(lo),
                        float(hi),
                        rng.get("def"),
                        units if isinstance(units, str) else None,
                    )
        strings = node.get("strings")
        if isinstance(strings, dict):
            for key, labels in strings.items():
                if isinstance(labels, list):
                    self.enums[prefix + key] = [str(x) for x in labels]
        children = node.get("children")
        if isinstance(children, dict):
            for key, child in children.items():
                if isinstance(child, dict):
                    self._walk(child, f"{prefix}{key}/")

    def get(self, path: str, default: Any = None) -> Any:
        return self.values.get(path.replace(".", "/"), default)

    def set(self, path: str, value: Any) -> bool:
        """Store ``value``; return True if it changed."""
        path = path.replace(".", "/")
        old = self.values.get(path, _MISSING)
        if old is _MISSING and (len(self.values) >= MAX_KEYS or len(path) > MAX_KEY_LEN):
            return False
        self.values[path] = value
        return bool(old is _MISSING or old != value)

    def children(self, prefix: str) -> Iterator[str]:
        """Yield the distinct next path segment under ``prefix``."""
        prefix = prefix.rstrip("/") + "/"
        seen: set[str] = set()
        for key in self.values:
            if key.startswith(prefix):
                seg = key[len(prefix) :].split("/", 1)[0]
                if seg not in seen:
                    seen.add(seg)
                    yield seg

    def redacted(self) -> dict[str, Any]:
        """Return a copy safe for logging / diagnostics."""
        return {
            k: (REDACTED if k in SENSITIVE_KEYS or k.endswith("/access_code") else v)
            for k, v in self.values.items()
        }


_MISSING = object()
