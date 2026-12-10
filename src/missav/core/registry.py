"""Registry for independent site adapters."""

from __future__ import annotations

from typing import TypeVar

from missav.core.errors import SiteNotFoundError
from missav.sites.base import SiteAdapter

AdapterT = TypeVar("AdapterT", bound=SiteAdapter)


class SiteRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, SiteAdapter] = {}

    def register(self, adapter: SiteAdapter) -> None:
        key = adapter.site_id.strip().lower()
        if not key:
            raise ValueError("Adapter site_id cannot be empty")
        if key in self._adapters:
            raise ValueError(f"Adapter already registered: {key}")
        self._adapters[key] = adapter

    def get(self, site_id: str) -> SiteAdapter:
        key = site_id.strip().lower()
        try:
            return self._adapters[key]
        except KeyError as exc:
            raise SiteNotFoundError(f"No site adapter registered for {key!r}") from exc

    def list_sites(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))
