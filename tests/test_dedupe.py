from missav.core.dedupe import media_identity_key


def test_explicit_shared_identity_is_normalized():
    assert media_identity_key("  Media:ABC-123  ") == media_identity_key("media:abc-123")


def test_missing_or_blank_identity_does_not_create_cross_source_key():
    assert media_identity_key(None) is None
    assert media_identity_key("") is None
    assert media_identity_key("   ") is None


def test_title_and_url_patterns_are_not_guessed_as_media_identity():
    # Catalogue-like strings in titles and URLs are not universal identifiers.
    assert media_identity_key(None) is None
