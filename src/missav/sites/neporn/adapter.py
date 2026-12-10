"""Neporn site adapter.

Neporn-specific search, card parsing, detail parsing and download extraction live in
this package. Other site adapters should not inherit these parsing rules.
"""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

from missav.core.http import HttpClient
from missav.core.models import SearchPage, Video
from missav.sites.base import SiteAdapter
from missav.sites.neporn.search import NepornSearch
from missav.sites.neporn.video import NepornVideo


class NepornAdapter(SiteAdapter):
    site_id = "neporn"
    base_url = "https://neporn.com/"

    def __init__(self, http: HttpClient) -> None:
        super().__init__(http)
        self.search_parser = NepornSearch(self.base_url)
        self.video_parser = NepornVideo(self.base_url)

    async def healthcheck(self) -> bool:
        response = await self.http.get(self.base_url)
        return response.status_code == 200

    async def search(self, query: str, page: int = 1) -> SearchPage:
        if not query.strip():
            raise ValueError("Search query cannot be empty")
        if page < 1:
            raise ValueError("Page number must be at least 1")
        url = self.search_parser.search_url(query.strip(), page)
        response = await self.http.get(url)
        return self.search_parser.parse(response.text, query.strip(), page)

    async def get_video(self, url: str) -> Video:
        absolute_url = urljoin(self.base_url, url)
        parsed = urlparse(absolute_url)
        if parsed.scheme != "https" or parsed.hostname != "neporn.com":
            raise ValueError("Neporn video URL must belong to https://neporn.com")
        response = await self.http.get(absolute_url)
        return self.video_parser.parse(response.text, str(response.url))
