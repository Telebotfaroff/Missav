"""Minimal adapter contract.

This intentionally does not define a universal HTML parser or require every site to
support the same capabilities. Each adapter implements its own site-specific logic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from missav.core.http import HttpClient


class SiteAdapter(ABC):
    site_id: str
    base_url: str

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    @abstractmethod
    async def healthcheck(self) -> bool:
        """Return whether the site can currently be reached by this adapter."""
