"""Neporn video detail retrieval and normalization."""

from __future__ import annotations

from urllib.parse import urljoin

from missav.core.models import Video
from missav.sites.neporn.parser import parse_video_detail


class NepornVideo:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/") + "/"

    def parse(self, html: str, page_url: str) -> Video:
        data = parse_video_detail(html, page_url, self.base_url)
        return Video(
            site="neporn",
            video_id=data["video_id"],
            title=data["title"],
            url=data["url"],
            thumbnail=data["thumbnail"],
            models=data["models"],
            categories=data["categories"],
            qualities=data["qualities"],
            metadata=data["metadata"] | {"duration": data["duration"]},
        )

    def resolve_url(self, path_or_url: str) -> str:
        return urljoin(self.base_url, path_or_url)
