"""1PORN adapter: independent search, listing, detail and MP4 extraction."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from missav.core.downloader import DownloadResult, ProgressCallback, StreamingDownloader
from missav.core.models import SearchPage, Video, VideoQuality
from missav.sites.base import SiteAdapter

_ALLOWED_HOSTS = {"1porn.tv", "www.1porn.tv"}
_VIDEO_PATH = re.compile(r"/videos/([^/?#]+)", re.IGNORECASE)


def _checked_url(value: str, base: str) -> str:
    absolute = urljoin(base, value)
    parsed = urlparse(absolute)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ValueError("1PORN URL must belong to https://1porn.tv")
    return absolute


def _clean_text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


class OnePornAdapter(SiteAdapter):
    site_id = "1porn"
    base_url = "https://www.1porn.tv/"

    async def healthcheck(self) -> bool:
        response = await self.http.get(self.base_url)
        return response.status_code == 200

    def _cards(self, html: str, page_url: str) -> tuple[Video, ...]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[Video] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href*="/videos/"]'):
            if not isinstance(anchor, Tag):
                continue
            href = anchor.get("href")
            if not href:
                continue
            try:
                url = _checked_url(str(href), page_url)
            except ValueError:
                continue
            if url in seen:
                continue
            seen.add(url)
            card = anchor
            for parent in anchor.parents:
                if isinstance(parent, Tag) and parent.name in {"article", "li"}:
                    card = parent
                    break
            title = (
                str(anchor.get("title") or "").strip()
                or _clean_text(card.select_one("h2, h3, .title, .name"))
                or _clean_text(anchor)
                or "Untitled video"
            )
            image = card.select_one("img")
            thumbnail = None
            if isinstance(image, Tag):
                raw = image.get("data-src") or image.get("data-lazy-src") or image.get("src")
                if raw:
                    try:
                        thumbnail = _checked_url(str(raw), page_url)
                    except ValueError:
                        thumbnail = None
            match = _VIDEO_PATH.search(urlparse(url).path)
            results.append(Video(
                site=self.site_id,
                video_id=match.group(1) if match else url,
                title=title,
                url=url,
                thumbnail=thumbnail,
            ))
        return tuple(results)

    def _next_url(self, html: str, page_url: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        node = soup.select_one('a[rel~="next"], .pagination a.next, a.next')
        if not isinstance(node, Tag) or not node.get("href"):
            return None
        return _checked_url(str(node["href"]), page_url)

    async def search(self, query: str, page: int = 1) -> SearchPage:
        if not query.strip():
            raise ValueError("Search query cannot be empty")
        if page < 1:
            raise ValueError("Page number must be at least 1")
        home = await self.http.get(self.base_url)
        soup = BeautifulSoup(home.text, "html.parser")
        form = next(
            (
                form for form in soup.select("form")
                if form.select_one('input[type="search"], input[name*="search" i], input[name="q"]')
            ),
            None,
        )
        if form:
            field = form.select_one('input[type="search"], input[name*="search" i], input[name="q"]')
            name = str(field.get("name") or "q") if isinstance(field, Tag) else "q"
            action = _checked_url(str(form.get("action") or self.base_url), self.base_url)
            url = f"{action}?{urlencode({name: query.strip(), 'page': page})}"
        else:
            url = f"{self.base_url}?{urlencode({'q': query.strip(), 'page': page})}"
        response = await self.http.get(url)
        final_url = _checked_url(str(response.url), self.base_url)
        return SearchPage(
            site=self.site_id,
            query=query.strip(),
            items=self._cards(response.text, final_url),
            page=page,
            has_next=self._next_url(response.text, final_url) is not None,
            next_url=self._next_url(response.text, final_url),
        )

    async def list_page(self, url: str) -> SearchPage:
        checked = _checked_url(url, self.base_url)
        response = await self.http.get(checked)
        final_url = _checked_url(str(response.url), self.base_url)
        next_url = self._next_url(response.text, final_url)
        return SearchPage(
            site=self.site_id,
            query=final_url,
            items=self._cards(response.text, final_url),
            page=1,
            has_next=next_url is not None,
            next_url=next_url,
        )

    async def get_video(self, url: str) -> Video:
        checked = _checked_url(url, self.base_url)
        if not _VIDEO_PATH.search(urlparse(checked).path):
            raise ValueError("This is not a 1PORN video page")
        response = await self.http.get(checked)
        final_url = _checked_url(str(response.url), self.base_url)
        soup = BeautifulSoup(response.text, "html.parser")
        title_node = soup.select_one("h1, meta[property='og:title']")
        title = (
            str(title_node.get("content") or "").strip()
            if isinstance(title_node, Tag) and title_node.name == "meta"
            else _clean_text(title_node)
        ) or (soup.title.get_text(" ", strip=True) if soup.title else "Untitled video")
        image_node = soup.select_one('meta[property="og:image"]')
        thumbnail = None
        if isinstance(image_node, Tag) and image_node.get("content"):
            try:
                thumbnail = _checked_url(str(image_node["content"]), final_url)
            except ValueError:
                pass

        qualities: list[VideoQuality] = []
        seen: set[str] = set()
        for source in soup.select("video source[src], source[src]"):
            if not isinstance(source, Tag):
                continue
            raw = str(source.get("src") or "").strip()
            if not raw or not raw.lower().split("?")[0].endswith(".mp4"):
                continue
            media_url = _checked_url(raw, final_url)
            if media_url in seen:
                continue
            seen.add(media_url)
            label = str(source.get("label") or source.get("res") or "").strip()
            if not label:
                match = re.search(r"(\d{3,4}p)", media_url, re.IGNORECASE)
                label = match.group(1) if match else "Original"
            qualities.append(VideoQuality(label, media_url, headers={"Referer": final_url}))

        for anchor in soup.select('a[href*=".mp4"], a.info-buttons__download[href]'):
            if not isinstance(anchor, Tag) or not anchor.get("href"):
                continue
            media_url = _checked_url(str(anchor["href"]), final_url)
            if media_url in seen:
                continue
            seen.add(media_url)
            label = _clean_text(anchor) or "Download"
            qualities.append(VideoQuality(label, media_url, headers={"Referer": final_url}))

        match = _VIDEO_PATH.search(urlparse(final_url).path)
        models = tuple(dict.fromkeys(
            _clean_text(node) for node in soup.select('a[href*="/models/"]')
            if _clean_text(node)
        ))
        return Video(
            site=self.site_id,
            video_id=match.group(1) if match else final_url,
            title=title,
            url=final_url,
            thumbnail=thumbnail,
            models=models,
            qualities=tuple(qualities),
        )

    async def download_quality(
        self,
        video: Video,
        quality: VideoQuality,
        destination: str | Path,
        *,
        progress: ProgressCallback | None = None,
        max_bytes: int | None = None,
    ) -> DownloadResult:
        if video.site != self.site_id or quality not in video.qualities:
            raise ValueError("Selected quality must belong to a 1PORN video")
        _checked_url(quality.url, video.url)
        result = await StreamingDownloader(
            self.http, workers=32, range_chunk_size=2 * 1024 * 1024
        ).download(
            quality, destination, progress=progress, max_bytes=max_bytes
        )
        with result.path.open("rb") as downloaded:
            header = downloaded.read(12)
        if len(header) < 8 or header[4:8] != b"ftyp":
            result.path.unlink(missing_ok=True)
            raise ValueError("Downloaded file is not a valid MP4 (missing ftyp signature)")
        return result
