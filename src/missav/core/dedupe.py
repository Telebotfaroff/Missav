"""Generic identity helpers for media deduplication."""

from __future__ import annotations

import hashlib
import unicodedata


def media_identity_key(identity: str | None) -> str | None:
    """Build a stable key from an adapter-supplied, cross-source media identity.

    The core deliberately does not infer identity from titles, filenames, URLs,
    or catalogue-code patterns. Adapters may provide this value only when the
    source exposes an identifier known to represent the same media elsewhere.
    """
    if not isinstance(identity, str):
        return None
    normalized = unicodedata.normalize("NFKC", identity).strip().casefold()
    if not normalized:
        return None
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"media:{digest}"
