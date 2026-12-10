"""Neporn search and listing requests."""

from __future__ import annotations

from urllib.parse import quote_plus, urljoin

from missav.core.models import SearchPage, Video
from missav.sites.neporn.parser import parse_video_cards


class NepornSearch:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/") + "/"

    def search_url(self, query: str, page: int = 1) -> str:
        url = urljoin(self.base_url, f"search/?q={quote_plus(query)}")
        return url if page <= 1 else f"{url}&page={page}"

    def parse(self, html: str, query: str, page: int = 1) -> SearchPage:
        cards = parse_video_cards(html, self.base_url)
        items = tuple(
            Video(
                site="neporn",
                video_id=card["video_id"] or "",
                title=card["title"] or "Untitled video",
                url=card["url"] or "",
                thumbnail=card["thumbnail"],
            )
            for card in cards
            if card["url"]
        )
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        next_link = soup.select_one(".pagination.np-pager a[rel='next'], .pagination.np-pager .next a")
        next_url = None
        if next_link and next_link.get("href"):
            next_url = urljoin(self.base_url, str(next_link["href"]))
        return SearchPage(
            site="neporn",
            query=query,
            items=items,
            page=page,
            has_next=next_url is not None,
            next_url=next_url,
        )
