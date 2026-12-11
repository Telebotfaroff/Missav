"""Normalized data models shared between adapters and application services."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class VideoQuality:
    label: str
    url: str
    file_size: int | None = None
    filename: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Video:
    site: str
    video_id: str
    title: str
    url: str
    thumbnail: str | None = None
    duration_seconds: int | None = None
    people: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    qualities: tuple[VideoQuality, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    # Set only when a source supplies an identity shared across independent sites.
    content_identity: str | None = None


@dataclass(frozen=True, slots=True)
class SearchPage:
    site: str
    query: str
    items: tuple[Video, ...]
    page: int = 1
    has_next: bool = False
    next_url: str | None = None
