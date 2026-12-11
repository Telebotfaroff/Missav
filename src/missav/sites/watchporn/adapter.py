"""WatchPorn adapter with site-specific listing, search and player extraction."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from missav.core.downloader import DownloadResult, ProgressCallback, StreamingDownloader
from missav.core.models import SearchPage, Video, VideoQuality
from missav.sites.base import SiteAdapter

_ALLOWED_HOSTS = {"watchporn.to", "www.watchporn.to"}
_VIDEO_PATH = re.compile(r"/video/(\d+)(?:/|$)", re.IGNORECASE)


def _checked_url(value: str, base: str) -> str:
    absolute = urljoin(base, value)
    parsed = urlparse(absolute)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ValueError("WatchPorn URL must belong to https://watchporn.to")
    return absolute


def _media_url(value: str, base: str) -> str:
    absolute = urljoin(base, value.replace("\\/", "/").strip())
    parsed = urlparse(absolute)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("WatchPorn media URL must use HTTPS")
    return absolute


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _quality_label(url: str, context: str = "") -> str:
    combined = url + " " + context
    match = re.search(r"(2160|1440|1080|960|720|540|480|360|240)\s*p?", combined, re.IGNORECASE)
    return f"{match.group(1)}p" if match else "Original"


def _player_urls(html: str) -> tuple[str | None, str | None]:
    """Read the exact player fields used by WatchPorn's page bootstrap."""
    def value(key: str) -> str | None:
        match = re.search(
            r"\b" + re.escape(key) + r"\s*:\s*['\"]([^'\"]+)",
            html,
            re.IGNORECASE,
        )
        if not match:
            return None
        return match.group(1).replace(r"\\/", "/").replace(r"\\u0026", "&")

    return value("video_url"), value("video_alt_url")


def _extract_qualities(soup: BeautifulSoup, page_url: str) -> tuple[VideoQuality, ...]:
    found: list[VideoQuality] = []
    seen: set[str] = set()

    def add(raw: str, label: str = "", context: str = "") -> None:
        raw = raw.replace("\\/", "/").replace("&amp;", "&").strip().strip("\\\"' ")
        if not raw or not re.search(r"\.mp4(?:[?#]|$)", raw, re.IGNORECASE):
            return
        try:
            absolute = _media_url(raw, page_url)
        except ValueError:
            return
        if absolute in seen:
            return
        seen.add(absolute)
        found.append(VideoQuality(
            label.strip() or _quality_label(absolute, context),
            absolute,
            headers={
                # Match the working BEGG WatchPorn provider request profile.
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": page_url,
                "Accept-Encoding": "identity",
            },
        ))

    for node in soup.select("video source, source, a[href], [data-src], [data-file], [data-video]"):
        if not isinstance(node, Tag):
            continue
        raw = node.get("src") or node.get("href") or node.get("data-src") or node.get("data-file") or node.get("data-video")
        if raw:
            label = str(node.get("label") or node.get("data-quality") or node.get("data-res") or "")
            add(str(raw), label, _text(node))

    for script in soup.select("script"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        normalized = raw.replace("\\/", "/").replace("\u0026", "&").replace("&amp;", "&")
        for match in re.finditer(r"""https?://[^\s"'<>\\]+?\.mp4(?:\?[^\s"'<>\\]*)?""", normalized, re.IGNORECASE):
            context = normalized[match.start():min(len(normalized), match.end() + 180)]
            label = re.search(r"""(?:label|quality|res|resolution)\s*[:=]\s*['"]?((?:2160|1440|1080|960|720|540|480|360|240)p?)""", context, re.IGNORECASE)
            add(match.group(0), label.group(1) if label else "", context)

    if len(found) > 1:
        unknown = [i for i, quality in enumerate(found) if quality.label.casefold() == "original"]
        for number, index in enumerate(unknown, 1):
            item = found[index]
            found[index] = VideoQuality(f"Unknown source {number}", item.url, headers=item.headers)
    return tuple(found)


class WatchPornAdapter(SiteAdapter):
    site_id = "watchporn"
    base_url = "https://watchporn.to/"

    async def healthcheck(self) -> bool:
        response = await self.http.get(self.base_url)
        return response.status_code == 200

    def _cards(self, html: str, page_url: str) -> tuple[Video, ...]:
        soup = BeautifulSoup(html, "html.parser")
        videos: list[Video] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href*="/video/"]'):
            if not isinstance(anchor, Tag) or not anchor.get("href"):
                continue
            try:
                url = _checked_url(str(anchor["href"]), page_url)
            except ValueError:
                continue
            match = _VIDEO_PATH.search(urlparse(url).path)
            if not match or url in seen:
                continue
            seen.add(url)
            card = anchor
            for parent in anchor.parents:
                if isinstance(parent, Tag) and parent.name in {"article", "li"}:
                    card = parent
                    break
                if isinstance(parent, Tag) and parent.name == "div" and any(
                    token in " ".join(parent.get("class", [])).lower()
                    for token in ("video", "item", "thumb", "card")
                ):
                    card = parent
                    break
            title = str(anchor.get("title") or "").strip()
            if not title:
                title = _text(card.select_one("h2, h3, .title, .name")) or _text(anchor)
            if not title:
                title = "Untitled video"
            image = card.select_one("img")
            thumbnail = None
            if isinstance(image, Tag):
                raw_image = image.get("data-src") or image.get("data-lazy-src") or image.get("src")
                if raw_image:
                    thumbnail = urljoin(page_url, str(raw_image))
                    if urlparse(thumbnail).scheme != "https":
                        thumbnail = None
            videos.append(Video(
                site=self.site_id,
                video_id=match.group(1),
                title=title,
                url=url,
                thumbnail=thumbnail,
            ))
        return tuple(videos)

    def _next_url(self, html: str, page_url: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        selectors = (
            'a[rel~="next"]', 'link[rel~="next"]',
            'a[aria-label*="next" i]', 'a[title*="next" i]',
            '.pagination a.next', '.pagination .next a',
            '.page-numbers.next', 'a.next', 'a.next-page',
            'li.next a', 'a[class*="next" i]',
        )
        for selector in selectors:
            node = soup.select_one(selector)
            if isinstance(node, Tag):
                href = node.get("href")
                if href:
                    try:
                        candidate = _checked_url(str(href), page_url)
                    except ValueError:
                        continue
                    if candidate != page_url:
                        return candidate

        pattern = r"(?:[?&](?:page|paged|p|pageno)=|/page/)(\d+)"
        current = re.search(pattern, page_url, re.IGNORECASE)
        current_page = int(current.group(1)) if current else 1
        candidates: list[tuple[int, str]] = []
        for node in soup.select('.pagination a[href], .page-numbers[href], nav[aria-label*="pagination" i] a[href], [class*="pagination" i] a[href]'):
            href = str(node.get("href") or "")
            match = re.search(pattern, href, re.IGNORECASE)
            label = _text(node)
            number = int(match.group(1)) if match else int(label) if label.isdigit() else 0
            if number > current_page:
                try:
                    candidates.append((number, _checked_url(href, page_url)))
                except ValueError:
                    continue
        return min(candidates, key=lambda item: item[0])[1] if candidates else None

    async def search(self, query: str, page: int = 1) -> SearchPage:
        if not query.strip():
            raise ValueError("Search query cannot be empty")
        if page < 1:
            raise ValueError("Page number must be at least 1")
        home = await self.http.get(self.base_url)
        soup = BeautifulSoup(home.text, "html.parser")
        form = next((
            item for item in soup.select("form")
            if item.select_one('input[type="search"], input[name="s"], input[name*="search" i], input[name="q"]')
        ), None)
        if form:
            field = form.select_one('input[type="search"], input[name="s"], input[name*="search" i], input[name="q"]')
            name = str(field.get("name") or "s") if isinstance(field, Tag) else "s"
            action = _checked_url(str(form.get("action") or self.base_url), self.base_url)
            params = {name: query.strip()}
            if page > 1:
                params["paged"] = str(page)
            url = f"{action}?{urlencode(params)}"
        else:
            url = f"{self.base_url}?{urlencode({'s': query.strip(), 'paged': page})}"
        response = await self.http.get(url)
        final_url = _checked_url(str(response.url), self.base_url)
        next_url = self._next_url(response.text, final_url)
        return SearchPage(
            site=self.site_id, query=query.strip(), items=self._cards(response.text, final_url),
            page=page, has_next=next_url is not None, next_url=next_url,
        )

    async def list_page(self, url: str) -> SearchPage:
        checked = _checked_url(url, self.base_url)
        response = await self.http.get(checked)
        final_url = _checked_url(str(response.url), self.base_url)
        next_url = self._next_url(response.text, final_url)
        return SearchPage(
            site=self.site_id, query=final_url, items=self._cards(response.text, final_url),
            has_next=next_url is not None, next_url=next_url,
        )

    async def get_video(self, url: str) -> Video:
        checked = _checked_url(url, self.base_url)
        match = _VIDEO_PATH.search(urlparse(checked).path)
        if not match:
            raise ValueError("This is not a WatchPorn video page")
        response = await self.http.get(checked)
        final_url = _checked_url(str(response.url), self.base_url)
        soup = BeautifulSoup(response.text, "html.parser")
        title_node = soup.select_one("h1, meta[property='og:title']")
        title = (
            str(title_node.get("content") or "").strip()
            if isinstance(title_node, Tag) and title_node.name == "meta"
            else _text(title_node)
        ) or (soup.title.get_text(" ", strip=True) if soup.title else "Untitled video")
        image_node = soup.select_one('meta[property="og:image"], meta[name="twitter:image"], meta[property="twitter:image"]')
        thumbnail = None
        if isinstance(image_node, Tag):
            raw = image_node.get("content")
            if raw:
                candidate = urljoin(final_url, str(raw))
                if urlparse(candidate).scheme == "https":
                    thumbnail = candidate
        if not thumbnail:
            poster = soup.select_one("video[poster]")
            if isinstance(poster, Tag) and poster.get("poster"):
                candidate = urljoin(final_url, str(poster["poster"]))
                if urlparse(candidate).scheme == "https":
                    thumbnail = candidate
        people = tuple(dict.fromkeys(
            _text(node) for node in soup.select('a[href*="/models/"]') if _text(node)
        ))
        categories = tuple(dict.fromkeys(
            _text(node) for node in soup.select('a[href*="/categories/"]') if _text(node)
        ))
        # WatchPorn exposes its signed MP4 URLs in these player fields.
        # Prefer them over incidental MP4 strings elsewhere in the page.
        primary_url, alternate_url = _player_urls(response.text)
        player_qualities: list[VideoQuality] = []
        for label, raw_url in (("720p", primary_url), ("1080p", alternate_url)):
            if not raw_url:
                continue
            try:
                media_url = _media_url(raw_url, final_url)
            except ValueError:
                continue
            if any(item.url == media_url for item in player_qualities):
                continue
            player_qualities.append(VideoQuality(
                label,
                media_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Referer": final_url,
                    "Accept-Encoding": "identity",
                },
            ))
        qualities = tuple(player_qualities) or _extract_qualities(soup, final_url)
        return Video(
            site=self.site_id, video_id=match.group(1), title=title, url=final_url,
            thumbnail=thumbnail, people=people, categories=categories,
            qualities=qualities,
        )

    async def download_quality(
        self, video: Video, quality: VideoQuality, destination: str | Path,
        *, progress: ProgressCallback | None = None, max_bytes: int | None = None,
    ) -> DownloadResult:
        if video.site != self.site_id or quality not in video.qualities:
            raise ValueError("Selected quality must belong to a WatchPorn video")
        _media_url(quality.url, video.url)
        # WatchPorn's CDN rate-limits aggressive range fan-out. Start with
        # only three connections and larger ranges; if any range is rejected
        # (including HTTP 429), wait briefly and retry as one normal GET.
        try:
            result = await StreamingDownloader(
                self.http, workers=3, range_chunk_size=4 * 1024 * 1024,
                retries=1,
            ).download(quality, destination, progress=progress, max_bytes=max_bytes)
        except OSError:
            await asyncio.sleep(5)
            result = await StreamingDownloader(
                self.http, workers=1, range_chunk_size=4 * 1024 * 1024,
                retries=0,
            ).download(quality, destination, progress=progress, max_bytes=max_bytes)
        with result.path.open("rb") as downloaded:
            header = downloaded.read(12)
        if len(header) < 8 or header[4:8] != b"ftyp":
            result.path.unlink(missing_ok=True)
            raise ValueError("Downloaded file is not a valid MP4 (missing ftyp signature)")
        return result
