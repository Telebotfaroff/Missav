"""Neporn-only HTML parsing helpers.

These selectors and extraction rules are intentionally isolated from other sites.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from missav.core.models import VideoQuality

_VIDEO_PATH = re.compile(r"/video/(\d+)/([^/?#]+)", re.IGNORECASE)
_QUALITY = re.compile(r"(\d{3,4})p", re.IGNORECASE)
_FLASHVARS_URL = re.compile(
    r"""(?:video_url|video_alt_url\d*)\s*[:=]\s*["']([^"']+\.mp4[^"']*)["']""",
    re.IGNORECASE,
)


def _absolute(base_url: str, value: str | None) -> str | None:
    if not value:
        return None
    return urljoin(base_url, value.strip())


def _text(node: Tag | None) -> str | None:
    if node is None:
        return None
    value = " ".join(node.get_text(" ", strip=True).split())
    return value or None


def parse_video_id(url: str) -> str | None:
    match = _VIDEO_PATH.search(urlparse(url).path)
    return match.group(1) if match else None


def parse_video_cards(html: str, base_url: str) -> list[dict[str, str | None]]:
    """Parse Neporn's .list-videos .item cards; never treat data-preview as a source."""
    soup = BeautifulSoup(html, "html.parser")
    cards: list[dict[str, str | None]] = []
    seen: set[str] = set()

    for card in soup.select(".list-videos .item"):
        anchor = card.select_one('a[href*="/video/"]')
        if not isinstance(anchor, Tag):
            continue
        video_url = _absolute(base_url, str(anchor.get("href", "")))
        if not video_url or video_url in seen:
            continue
        seen.add(video_url)

        title_node = card.select_one(".title, .video-title, .name")
        title = _text(title_node) or str(anchor.get("title", "")).strip() or _text(anchor)
        image = card.select_one("img")
        thumbnail = None
        if isinstance(image, Tag):
            thumbnail = (
                image.get("data-webp")
                or image.get("data-src")
                or image.get("src")
            )
        cards.append({
            "video_id": parse_video_id(video_url),
            "title": title or None,
            "url": video_url,
            "thumbnail": _absolute(base_url, str(thumbnail)) if thumbnail else None,
        })
    return cards


def _json_ld_video(soup: BeautifulSoup) -> dict:
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            continue
        queue = payload if isinstance(payload, list) else [payload]
        while queue:
            item = queue.pop(0)
            if isinstance(item, list):
                queue.extend(item)
            elif isinstance(item, dict):
                if item.get("@type") == "VideoObject":
                    return item
                graph = item.get("@graph")
                if isinstance(graph, list):
                    queue.extend(graph)
    return {}


def _quality_from_url(url: str, filename: str | None = None) -> str:
    match = _QUALITY.search(filename or "") or _QUALITY.search(url)
    return f"{match.group(1)}p" if match else "Original"


def _quality_from_anchor(anchor: Tag, base_url: str) -> VideoQuality | None:
    href = str(anchor.get("href", "")).strip()
    if not href:
        return None
    absolute = urljoin(base_url, href)
    parsed = urlparse(absolute)
    params = parse_qs(parsed.query)
    filename = params.get("download_filename", [None])[0]
    if "/get_file/" not in parsed.path and params.get("download", [""])[0] != "true":
        return None
    size = None
    size_text = anchor.get("data-size") or anchor.get("data-filesize")
    if size_text:
        digits = re.sub(r"[^0-9]", "", str(size_text))
        size = int(digits) if digits else None
    return VideoQuality(
        label=_quality_from_url(absolute, filename),
        url=absolute,
        file_size=size,
        filename=filename,
        headers={"Referer": base_url},
    )


def extract_download_qualities(html: str, base_url: str) -> tuple[VideoQuality, ...]:
    """Extract Neporn download options, preferring the explicit download list.

    Complete URLs are retained verbatim after HTML parsing, including signed query values.
    Preview attributes are deliberately ignored.
    """
    soup = BeautifulSoup(html, "html.parser")
    found: list[VideoQuality] = []
    seen: set[str] = set()

    anchors = soup.select("li.sort.download a[href]")
    if not anchors:
        anchors = soup.select('a[href*="/get_file/"], a[href*="download=true"]')

    for anchor in anchors:
        if not isinstance(anchor, Tag):
            continue
        quality = _quality_from_anchor(anchor, base_url)
        if quality and quality.url not in seen:
            found.append(quality)
            seen.add(quality.url)

    if found:
        return tuple(found)

    # Site-specific fallback: player flashvars, then VideoObject contentUrl.
    for match in _FLASHVARS_URL.finditer(html):
        url = match.group(1).replace(r"\/", "/").replace("&amp;", "&")
        absolute = urljoin(base_url, url)
        if absolute not in seen:
            found.append(VideoQuality(label=_quality_from_url(absolute), url=absolute, headers={"Referer": base_url}))
            seen.add(absolute)

    if not found:
        content_url = _json_ld_video(soup).get("contentUrl")
        if isinstance(content_url, str) and content_url:
            absolute = urljoin(base_url, content_url)
            found.append(VideoQuality(label=_quality_from_url(absolute), url=absolute))

    return tuple(found)


def parse_video_detail(html: str, page_url: str, base_url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    video_object = _json_ld_video(soup)

    title = None
    for selector in ("h1", ".video-title", "meta[property='og:title']"):
        node = soup.select_one(selector)
        if isinstance(node, Tag):
            title = node.get("content") if node.name == "meta" else _text(node)
            if title:
                break
    title = title or video_object.get("name") or "Untitled video"

    thumbnail = None
    for selector in (
        'meta[property="og:image"]',
        'meta[name="twitter:image"]',
        'meta[property="twitter:image"]',
        'link[rel="image_src"]',
    ):
        image_node = soup.select_one(selector)
        if isinstance(image_node, Tag):
            thumbnail = image_node.get("content") or image_node.get("href")
            if thumbnail:
                break
    thumbnail = thumbnail or video_object.get("thumbnailUrl")
    if not thumbnail:
        poster = soup.select_one("video[poster], video source[poster]")
        if isinstance(poster, Tag):
            thumbnail = poster.get("poster")
    if isinstance(thumbnail, list):
        thumbnail = thumbnail[0] if thumbnail else None

    duration = video_object.get("duration")
    video_id = parse_video_id(page_url)
    if not video_id and video_object.get("url"):
        video_id = parse_video_id(str(video_object["url"]))

    people_names = tuple(
        dict.fromkeys(
            text for node in soup.select('a[href*="/models/"]')
            if (text := _text(node))
        )
    )
    category_names = tuple(
        dict.fromkeys(
            text for node in soup.select('a[href*="/categories/"]')
            if (text := _text(node))
        )
    )

    return {
        "video_id": video_id or "",
        "title": str(title),
        "url": page_url,
        "thumbnail": _absolute(base_url, str(thumbnail)) if thumbnail else None,
        "duration": duration,
        "people": people_names,
        "categories": category_names,
        "qualities": extract_download_qualities(html, base_url),
        "metadata": {"json_ld": video_object} if video_object else {},
    }
