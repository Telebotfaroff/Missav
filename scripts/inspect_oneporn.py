"""Inspect 1PORN listing pages without downloading any media.

This is a discovery utility: it records route patterns, pagination, card/link classes,
forms, and JSON-LD so the site's adapter can be implemented against observed markup.
"""
from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

BASE = "https://www.1porn.tv/"
SECTIONS = {
    "home": "",
    "sites": "sites/",
    "models": "models/",
    "categories": "categories/",
    "latest": "latest-updates/",
    "top_rated": "top-rated/",
    "most_popular": "most-popular/",
}
MAX_PAGES_PER_SECTION = 8
TIMEOUT = 30.0
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "1porn.tv", "www.1porn.tv"
    }:
        raise ValueError(f"Unexpected off-site URL: {url}")
    return url


def inspect_html(url: str, html: str, status: int) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    anchors = []
    for a in soup.select("a[href]"):
        href = urljoin(url, str(a.get("href", "")))
        try:
            normalize_url(href)
        except ValueError:
            continue
        text = " ".join(a.get_text(" ", strip=True).split())
        anchors.append({
            "text": text[:180],
            "href": href,
            "classes": list(a.get("class", [])),
            "title": a.get("title"),
        })

    pagination = []
    for a in soup.select(
        "a[rel~=next], .pagination a, .pager a, .pages a, "
        "a[class*=next], a[class*=page]"
    ):
        href = a.get("href")
        if not href:
            continue
        absolute = urljoin(url, str(href))
        try:
            normalize_url(absolute)
        except ValueError:
            continue
        pagination.append({
            "text": " ".join(a.get_text(" ", strip=True).split())[:80],
            "href": absolute,
            "rel": a.get("rel"),
            "class": a.get("class", []),
        })

    forms = []
    for form in soup.select("form"):
        fields = []
        for field in form.select("input,select,button"):
            fields.append({
                "tag": field.name,
                "name": field.get("name"),
                "type": field.get("type"),
                "value": field.get("value"),
                "placeholder": field.get("placeholder"),
            })
        forms.append({
            "action": urljoin(url, str(form.get("action", ""))),
            "method": form.get("method", "get").lower(),
            "class": form.get("class", []),
            "fields": fields,
        })

    class_counts = Counter()
    for node in soup.select("[class]"):
        for cls in node.get("class", []):
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,70}", cls):
                class_counts[cls] += 1

    json_ld = []
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            json_ld.append(json.loads(raw))
        except json.JSONDecodeError:
            json_ld.append({"parse_error": True, "sample": raw[:500]})

    # Inspect player/download controls on detail pages without requesting media.
    player_elements = []
    for node in soup.select(
        "video, video source, source, iframe, "
        "[class*=player], [id*=player], [class*=download], "
        "[id*=download], [class*=quality], [id*=quality], "
        "select, option, a[download], button"
    )[:100]:
        attrs = {}
        for key in ("src", "href", "type", "label", "value", "data-src",
                    "data-file", "data-quality", "data-res", "data-download",
                    "data-hash", "id", "class"):
            value = node.get(key)
            if value is not None:
                if key in {"src", "href", "data-src", "data-file", "data-download"}:
                    value = urljoin(url, str(value))
                    try:
                        parsed = urlparse(value)
                        value = parsed._replace(query="", fragment="").geturl()
                    except Exception:
                        pass
                attrs[key] = value
        label = " ".join(node.get_text(" ", strip=True).split())
        player_elements.append({"tag": node.name, "text": label[:180], "attrs": attrs})

    relevant_scripts = []
    for script in soup.select("script"):
        raw = script.string or script.get_text()
        if raw and re.search(
            r"quality|download|1080p|720p|480p|videojs|player|m3u8|mp4|sources",
            raw, re.I
        ):
            # Keep only a bounded excerpt and strip query strings to avoid recording tokens.
            excerpt = raw[:12000]
            excerpt = re.sub(r"(https?://[^\\s\\\"'<>?]+)\\?[^\\s\\\"'<>]+",
                             r"\\1?[REDACTED]", excerpt)
            relevant_scripts.append(excerpt[:6000])

    return {
        "url": url,
        "status": status,
        "title": soup.title.get_text(" ", strip=True) if soup.title else None,
        "h1": [" ".join(h.get_text(" ", strip=True).split()) for h in soup.select("h1")],
        "canonical": (
            urljoin(url, str(soup.select_one('link[rel="canonical"]').get("href")))
            if soup.select_one('link[rel="canonical"]') else None
        ),
        "meta_description": (
            soup.select_one('meta[name="description"]').get("content")
            if soup.select_one('meta[name="description"]') else None
        ),
        "anchors": anchors,
        "pagination": pagination,
        "forms": forms,
        "common_classes": class_counts.most_common(100),
        "json_ld": json_ld,
        "player_elements": player_elements,
        "relevant_scripts": relevant_scripts[:12],
    }


async def main() -> None:
    timeout = httpx.Timeout(TIMEOUT)
    limits = httpx.Limits(max_connections=8, max_keepalive_connections=4)
    results: dict[str, dict] = {}
    failures: list[dict] = []
    queue: list[tuple[str, str]] = [
        (name, urljoin(BASE, path)) for name, path in SECTIONS.items()
    ]
    seen: set[str] = set()
    pages_seen: Counter[str] = Counter()

    async with httpx.AsyncClient(
        headers=HEADERS, timeout=timeout, limits=limits, follow_redirects=True
    ) as client:
        while queue:
            section, url = queue.pop(0)
            url = normalize_url(url)
            section_limit = 5 if section == "video_detail" else MAX_PAGES_PER_SECTION
            if url in seen or pages_seen[section] >= section_limit:
                continue
            seen.add(url)
            pages_seen[section] += 1
            try:
                response = await client.get(url)
                final_url = normalize_url(str(response.url))
                report = inspect_html(final_url, response.text, response.status_code)
                results[final_url] = report
                print(
                    f"[PAGE] {section} status={response.status_code} "
                    f"title={report['title']!r} links={len(report['anchors'])} "
                    f"pagination={len(report['pagination'])}"
                )
                if response.status_code >= 400:
                    failures.append({"section": section, "url": final_url,
                                     "status": response.status_code})
                    continue

                # Discover feed/listing routes from the site's own homepage navigation.
                if section == "home":
                    for item in report["anchors"]:
                        label = (item["text"] + " " + item["href"]).lower()
                        if any(word in label for word in (
                            "latest", "recent", "newest", "top rated", "top-rated",
                            "most viewed", "most-viewed", "popular", "trending",
                        )):
                            target = item["href"]
                            if target not in seen:
                                queue.append(("feed_discovered", target))

                # Inspect a small sample of actual video detail pages as well.
                if section == "home":
                    detail_urls = []
                    for item in report["anchors"]:
                        if urlparse(item["href"]).path.startswith("/videos/"):
                            if item["href"] not in detail_urls:
                                detail_urls.append(item["href"])
                        if len(detail_urls) >= 5:
                            break
                    for target in detail_urls:
                        if target not in seen:
                            queue.append(("video_detail", target))

                # Follow only pagination links discovered on the same section page.
                for item in report["pagination"]:
                    target = item["href"]
                    if target not in seen and pages_seen[section] < MAX_PAGES_PER_SECTION:
                        queue.append((section, target))
            except Exception as exc:  # diagnostic should record and continue
                failures.append({"section": section, "url": url,
                                 "error": f"{type(exc).__name__}: {exc}"})
                print(f"[ERROR] {section} {url}: {type(exc).__name__}: {exc}")

    payload = {
        "base_url": BASE,
        "pages_inspected": len(results),
        "section_page_counts": dict(pages_seen),
        "failures": failures,
        "pages": results,
    }
    with open("oneporn-inspection.json", "w", encoding="utf-8") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
    print(f"[DONE] inspected={len(results)} failures={len(failures)}")
    print("[ARTIFACT] oneporn-inspection.json")


if __name__ == "__main__":
    asyncio.run(main())
