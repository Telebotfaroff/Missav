"""1PORN adapter: independent search, listing, detail and MP4 extraction."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from missav.core.resource_budget import env_int
from missav.core.downloader import DownloadResult, ProgressCallback, StreamingDownloader
from missav.core.errors import SiteRequestError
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


def _thumbnail_url(value: str, base: str) -> str:
    """Accept HTTPS post-thumbnail URLs hosted on the site's image CDN."""
    absolute = urljoin(base, value.strip())
    parsed = urlparse(absolute)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Post thumbnail must use HTTPS")
    return absolute


def _clean_text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _media_url(value: str, base: str) -> str:
    """Accept HTTPS media URLs, including off-site CDN hosts used by the player."""
    absolute = urljoin(base, value.replace("\\/", "/").strip())
    parsed = urlparse(absolute)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Video media URL must use HTTPS")
    return absolute


def _quality_label(raw: str, context: str = "") -> str:
    """Infer a resolution from URL paths, query strings, filenames or player metadata."""
    combined = (raw + " " + context).replace("\\/", "/")
    patterns = (
        r"(2160|1440|1080|960|720|540|480|360|240)\s*p",
        r"(2160|1440|1080|960|720|540|480|360|240)(?:[_-]?(?:hd|sd))?(?=[_.?&/\s]|$)",
        r"(?:^|[^0-9])(3840\s*[x×]\s*2160|2560\s*[x×]\s*1440|1920\s*[x×]\s*1080|1280\s*[x×]\s*720|854\s*[x×]\s*480|640\s*[x×]\s*360)(?:[^0-9]|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, combined, re.IGNORECASE)
        if match:
            value = re.sub(r"\s+", "", match.group(1)).lower()
            if "x" in value or "×" in value:
                value = value.replace("×", "x").split("x")[-1]
            return f"{value.rstrip('p')}p"
    return "Original"


def _player_qualities(soup: BeautifulSoup, page_url: str) -> list[VideoQuality]:
    """Read MP4 variants from HTML elements and common embedded player configs."""
    found: list[VideoQuality] = []
    seen: set[str] = set()

    def add(raw_url: str, label: str = "", context: str = "") -> None:
        raw_url = raw_url.replace("\\/", "/").replace("&amp;", "&").strip().strip("\"' ")
        if not raw_url or not re.search(r"\.mp4(?:[?#]|$)", raw_url, re.IGNORECASE):
            return
        try:
            media_url = _media_url(raw_url, page_url)
        except ValueError:
            return
        if media_url in seen:
            return
        seen.add(media_url)
        quality = label.strip() or _quality_label(media_url, context)
        found.append(VideoQuality(quality, media_url, headers={"Referer": page_url}))

    # Native video/source elements and download buttons.
    for node in soup.select("video source, source, a[href], [data-src], [data-file], [data-download]"):
        if not isinstance(node, Tag):
            continue
        raw = (
            node.get("src") or node.get("href") or node.get("data-src")
            or node.get("data-file") or node.get("data-download")
        )
        if not raw:
            continue
        label = str(
            node.get("label") or node.get("res") or node.get("data-quality")
            or node.get("data-res") or ""
        )
        add(str(raw), label, _clean_text(node))

    # Embedded JS player configs (JWPlayer, Video.js and custom player objects).
    for script in soup.select("script"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        normalized = raw.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
        for match in re.finditer(r"""https?://[^\s"'<>\\]+?\.mp4(?:\?[^\s"'<>\\]*)?""", normalized, re.IGNORECASE):
            right = min(len(normalized), match.end() + 180)
            # Start at this source URL so a previous source's quality label
            # cannot leak into the current MP4 variant.
            context = normalized[match.start():right]
            label_match = re.search(
                r"""(?:label|quality|res|resolution)\s*[:=]\s*['"]?((?:2160|1440|1080|960|720|540|480|360|240)p?)""",
                context,
                re.IGNORECASE,
            )
            add(match.group(0), label_match.group(1) if label_match else "", context)
    # Multiple unlabeled player sources should not appear as several identical
    # "Original" buttons. Keep them selectable, but make the uncertainty explicit.
    unknown_indexes = [i for i, item in enumerate(found) if item.label.casefold() == "original"]
    if len(unknown_indexes) > 1:
        for source_number, index in enumerate(unknown_indexes, 1):
            item = found[index]
            found[index] = VideoQuality(
                f"Unknown source {source_number}",
                item.url,
                headers=item.headers,
            )
    return found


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
                        thumbnail = _thumbnail_url(str(raw), page_url)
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
        """Find the next listing page across model, channel, studio and site archives."""
        soup = BeautifulSoup(html, "html.parser")
        selectors = (
            'a[rel~="next"]',
            'link[rel~="next"]',
            'a[aria-label*="next" i]',
            'a[title*="next" i]',
            '.pagination a.next',
            '.pagination .next a',
            '.pagination-next a',
            '.page-numbers.next',
            'a.next',
            'a.next-page',
            'li.next a',
            'a[class*="next" i]',
            '[data-pagination] a[rel~="next"]',
            '[data-next-page]',
        )
        for selector in selectors:
            node = soup.select_one(selector)
            if not isinstance(node, Tag):
                continue
            raw_href = node.get("href") or node.get("data-next-page")
            if not raw_href:
                continue
            try:
                candidate = _checked_url(str(raw_href), page_url)
                if candidate != page_url:
                    return candidate
            except ValueError:
                continue

        # Numbered pagers are common on channel/studio archives and may omit rel=next.
        page_pattern = r"(?:[?&](?:page|paged|p|pageno)=|/page/)(\d+)"
        current_match = re.search(page_pattern, page_url, re.IGNORECASE)
        current_page = int(current_match.group(1)) if current_match else 1
        candidates: list[tuple[int, str]] = []
        pager_selectors = (
            '.pagination a[href]',
            '.page-numbers[href]',
            'nav[aria-label*="pagination" i] a[href]',
            '.pager a[href]',
            '.pages a[href]',
            '[class*="pagination" i] a[href]',
            '[data-pagination] a[href]',
        )
        nodes: list[Tag] = []
        for selector in pager_selectors:
            nodes.extend(node for node in soup.select(selector) if isinstance(node, Tag))
        seen_hrefs: set[str] = set()
        for node in nodes:
            href = str(node.get("href") or "")
            if not href or href in seen_hrefs:
                continue
            seen_hrefs.add(href)
            number_match = re.search(page_pattern, href, re.IGNORECASE)
            if number_match:
                number = int(number_match.group(1))
            else:
                label = _clean_text(node)
                if not re.fullmatch(r"\d+", label):
                    continue
                number = int(label)
            if number > current_page:
                try:
                    candidates.append((number, _checked_url(href, page_url)))
                except ValueError:
                    continue
        if candidates:
            return min(candidates, key=lambda item: item[0])[1]
        return None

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
                thumbnail = _thumbnail_url(str(image_node["content"]), final_url)
            except ValueError:
                pass

        qualities = _player_qualities(soup, final_url)

        match = _VIDEO_PATH.search(urlparse(final_url).path)
        people = tuple(dict.fromkeys(
            _clean_text(node) for node in soup.select('a[href*="/models/"]')
            if _clean_text(node)
        ))
        return Video(
            site=self.site_id,
            video_id=match.group(1) if match else final_url,
            title=title,
            url=final_url,
            thumbnail=thumbnail,
            people=people,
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
        _media_url(quality.url, video.url)
        downloader = StreamingDownloader(
            self.http, workers=env_int("MISSAV_DOWNLOAD_WORKERS", 20, 1, 32), range_chunk_size=2 * 1024 * 1024
        )
        try:
            result = await downloader.download(
                quality, destination, progress=progress, max_bytes=max_bytes
            )
        except SiteRequestError as exc:
            # 1PORN /get_file URLs are short-lived signed links. Jobs can sit
            # in the persistent queue long enough for the original URL to
            # expire, so refresh the video page once on an expired/denied link.
            response = getattr(getattr(exc, "__cause__", None), "response", None)
            status_code = getattr(response, "status_code", None)
            if status_code not in {403, 410}:
                raise
            refreshed = await self.get_video(video.url)
            if not refreshed.qualities:
                raise SiteRequestError(
                    "1PORN download URL expired and the video page returned no media sources"
                ) from exc
            refreshed_quality = next(
                (item for item in refreshed.qualities if item.label == quality.label),
                None,
            )
            if refreshed_quality is None and len(refreshed.qualities) == 1:
                refreshed_quality = refreshed.qualities[0]
            if refreshed_quality is None:
                available = ", ".join(item.label for item in refreshed.qualities)
                raise SiteRequestError(
                    f"1PORN download URL expired; could not match quality "
                    f"{quality.label!r}. Available: {available}"
                ) from exc
            _media_url(refreshed_quality.url, refreshed.url)
            result = await downloader.download(
                refreshed_quality,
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
