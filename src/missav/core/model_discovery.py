"""Model-profile discovery helpers shared by random-model workflows."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

_MODEL_PATH = re.compile(r"/(?:models?|performers?|people)/([^/]+)/?", re.IGNORECASE)
_IGNORED_SLUGS = {"page", "category", "tag", "search", "popular", "latest"}


def extract_model_profiles(
    html: str,
    page_url: str,
    site: str,
) -> list[tuple[str, str]]:
    """Extract canonical model-profile URLs from a model directory page."""
    if site not in {"neporn", "1porn", "watchporn"}:
        raise ValueError(f"Unsupported model directory site: {site}")
    allowed_hosts = ({"neporn.com"} if site == "neporn" else {"1porn.tv", "www.1porn.tv"} if site == "1porn" else {"watchporn.to", "www.watchporn.to"})
    soup = BeautifulSoup(html, "html.parser")
    profiles: dict[str, str] = {}
    for anchor in soup.select("a[href]"):
        if not isinstance(anchor, Tag):
            continue
        href = str(anchor.get("href") or "").strip()
        if not href:
            continue
        parsed = urlparse(urljoin(page_url, href))
        if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
            continue
        match = _MODEL_PATH.fullmatch(parsed.path)
        if not match or match.group(1).casefold() in _IGNORED_SLUGS:
            continue
        profile_url = f"https://{parsed.hostname}{parsed.path.rstrip('/')}/"
        label = " ".join(anchor.get_text(" ", strip=True).split())
        if not label:
            label = match.group(1).replace("-", " ").title()
        profiles.setdefault(profile_url, label)
    return list(profiles.items())
