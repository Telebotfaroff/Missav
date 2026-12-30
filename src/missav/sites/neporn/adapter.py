"""Neporn site adapter with site-owned parsing and shared download infrastructure."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin, urlparse

from missav.core.resource_budget import env_int
from missav.core.downloader import DownloadResult, ProgressCallback, StreamingDownloader
from missav.core.http import HttpClient
from missav.core.models import SearchPage, Video, VideoQuality
from missav.sites.base import SiteAdapter
from missav.sites.neporn.parser import parse_video_cards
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

    async def list_page(self, url: str) -> SearchPage:
        absolute_url = urljoin(self.base_url, url)
        parsed = urlparse(absolute_url)
        if parsed.scheme != "https" or parsed.hostname != "neporn.com":
            raise ValueError("Neporn listing URL must belong to https://neporn.com")
        response = await self.http.get(absolute_url)
        final_url = str(response.url)
        items = tuple(
            Video(
                site=self.site_id,
                video_id=card["video_id"] or "",
                title=card["title"] or "Untitled video",
                url=card["url"] or "",
                thumbnail=card["thumbnail"],
            )
            for card in parse_video_cards(response.text, self.base_url)
            if card["url"]
        )
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(response.text, "html.parser")
        next_link = soup.select_one(
            ".pagination.np-pager a[rel='next'], .pagination.np-pager .next a"
        )
        next_url = (
            urljoin(final_url, str(next_link["href"]))
            if next_link and next_link.get("href")
            else None
        )
        return SearchPage(
            site=self.site_id,
            query=final_url,
            items=items,
            has_next=next_url is not None,
            next_url=next_url,
        )

    async def get_video(self, url: str) -> Video:
        absolute_url = urljoin(self.base_url, url)
        parsed = urlparse(absolute_url)
        if parsed.scheme != "https" or parsed.hostname != "neporn.com":
            raise ValueError("Neporn video URL must belong to https://neporn.com")
        response = await self.http.get(absolute_url)
        return self.video_parser.parse(response.text, str(response.url))

    async def download_quality(
        self,
        video: Video,
        quality: VideoQuality,
        destination: str | Path,
        *,
        progress: ProgressCallback | None = None,
        max_bytes: int | None = None,
    ) -> DownloadResult:
        """Download one extracted quality and verify that the result is an MP4."""
        if video.site != self.site_id or quality not in video.qualities:
            raise ValueError("Selected quality must belong to a Neporn video")
        parsed = urlparse(quality.url)
        if parsed.scheme != "https" or parsed.hostname != "neporn.com":
            raise ValueError("Neporn download URL must belong to https://neporn.com")

        result = await StreamingDownloader(
            self.http, workers=env_int("MISSAV_DOWNLOAD_WORKERS", 20, 1, 32), range_chunk_size=8 * 1024 * 1024
        ).download(
            quality,
            destination,
            progress=progress,
            max_bytes=max_bytes,
        )
        with result.path.open("rb") as downloaded:
            header = downloaded.read(12)
        if len(header) < 8 or header[4:8] != b"ftyp":
            result.path.unlink(missing_ok=True)
            raise ValueError("Downloaded file is not a valid MP4 (missing ftyp signature)")
        return result
