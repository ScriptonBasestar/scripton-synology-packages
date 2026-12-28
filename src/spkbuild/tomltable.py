"""Strict typed access to manifest TOML tables, and the patterns they share."""

from __future__ import annotations

import re
from typing import Any

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
FPR_RE = re.compile(r"^[0-9A-F]{40}$")
HTTPS_RE = re.compile(r"^https://[^\s]+$")


class ManifestError(Exception):
    """A package manifest is missing, malformed or inconsistent."""


class Table:
    """Typed accessor over one TOML table that tracks consumed keys."""

    def __init__(self, data: Any, ctx: str) -> None:
        if not isinstance(data, dict):
            raise ManifestError(f"{ctx}: expected a table")
        self._data = data
        self.ctx = ctx
        self._seen: set[str] = set()

    def _get(self, key: str, kind: type, required: bool) -> Any:
        self._seen.add(key)
        if key not in self._data:
            if required:
                raise ManifestError(f"{self.ctx}: missing required key '{key}'")
            return None
        value = self._data[key]
        # bool is a subclass of int; reject it where an int is expected.
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise ManifestError(f"{self.ctx}.{key}: expected {kind.__name__}")
        return value

    def get_str(self, key: str, pattern: re.Pattern[str] | None = None) -> str:
        value = self._get(key, str, required=True)
        if not value:
            raise ManifestError(f"{self.ctx}.{key}: must not be empty")
        if pattern is not None and not pattern.fullmatch(value):
            raise ManifestError(f"{self.ctx}.{key}: '{value}' does not match {pattern.pattern}")
        return value

    def get_bool(self, key: str) -> bool:
        return self._get(key, bool, required=True)

    def get_int(self, key: str) -> int:
        return self._get(key, int, required=True)

    def get_list(self, key: str) -> list[Any]:
        return self._get(key, list, required=True)

    def get_table(self, key: str) -> Table:
        return Table(self._get(key, dict, required=True), f"{self.ctx}.{key}")

    def get_str_list(
        self, key: str, pattern: re.Pattern[str] | None = None, *, allow_empty: bool = False
    ) -> tuple[str, ...]:
        values = self.get_list(key)
        if allow_empty and not values:
            return ()
        if not values or not all(isinstance(v, str) and v for v in values):
            raise ManifestError(f"{self.ctx}.{key}: expected a non-empty list of strings")
        if len(set(values)) != len(values):
            raise ManifestError(f"{self.ctx}.{key}: must not contain duplicates")
        for value in values:
            if pattern is not None and not pattern.fullmatch(value):
                raise ManifestError(f"{self.ctx}.{key}: '{value}' does not match {pattern.pattern}")
        return tuple(values)

    def has(self, key: str) -> bool:
        return key in self._data

    def raw(self) -> dict[str, Any]:
        return self._data

    def finish(self) -> None:
        unknown = sorted(set(self._data) - self._seen)
        if unknown:
            raise ManifestError(f"{self.ctx}: unknown key(s) {', '.join(unknown)}")
