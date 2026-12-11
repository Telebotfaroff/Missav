"""Cross-site content identity helpers for duplicate JAV catalogue entries."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

# Catalogue IDs usually look like ABC-123, ABP_00123 or 1PON-123.
_CODE_PATTERNS = (
    re.compile(r"(?<![A-Z0-9])([A-Z0-9]{2,10})[-_ ](\d{2,6})(?!\d)", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])([A-Z]{2,8})(\d{2,6})(?!\d)", re.IGNORECASE),
)


def extract_content_code(*values: str | None) -> str | None:
    """Extract a stable catalogue code, normalized without punctuation."""
    for value in values:
        if not value:
            continue
        candidates = [value]
        parsed = urlparse(value)
        if parsed.scheme or parsed.netloc:
            candidates.insert(0, unquote(parsed.path))
        for candidate in candidates:
            for pattern in _CODE_PATTERNS:
                match = pattern.search(candidate)
                if not match:
                    continue
                prefix, number = match.groups()
                if not any(char.isalpha() for char in prefix):
                    continue
                return f"{prefix.upper()}{number}"
    return None


def content_dedupe_key(title: str | None, url: str | None) -> str | None:
    """Return a cross-site identity only when an explicit catalogue code exists."""
    code = extract_content_code(title, url)
    return f"jav:{code}" if code else None
