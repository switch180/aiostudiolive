"""Flattened state store built from the console's ``Synchronize`` tree."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

REDACTED = "**REDACTED**"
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
        self.values.clear()
        self.ranges.clear()
        self.enums.clear()
        self._walk(tree, "")

    def _walk(self, node: dict[str, Any], prefix: str) -> None:
        for key, val in (node.get("values") or {}).items():
            self.values[prefix + key] = val
        for key, rng in (node.get("ranges") or {}).items():
            if isinstance(rng, dict) and "min" in rng and "max" in rng:
                self.ranges[prefix + key] = Range(
                    float(rng["min"]), float(rng["max"]), rng.get("def"), rng.get("units")
                )
        for key, labels in (node.get("strings") or {}).items():
            if isinstance(labels, list):
                self.enums[prefix + key] = [str(x) for x in labels]
        for key, child in (node.get("children") or {}).items():
            if isinstance(child, dict):
                self._walk(child, f"{prefix}{key}/")

    def get(self, path: str, default: Any = None) -> Any:
        return self.values.get(path.replace(".", "/"), default)

    def set(self, path: str, value: Any) -> bool:
        """Store ``value``; return True if it changed."""
        path = path.replace(".", "/")
        old = self.values.get(path, _MISSING)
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
