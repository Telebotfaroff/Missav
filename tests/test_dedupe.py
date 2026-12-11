from missav.core.dedupe import content_dedupe_key, extract_content_code


def test_extracts_catalogue_code_from_title_and_url():
    assert extract_content_code("Some title [ABP-00123]") == "ABP00123"
    assert extract_content_code(None, "https://example.test/videos/ssis_456/") == "SSIS456"
    assert extract_content_code("No catalogue code here", "https://example.test/watch/987654") is None


def test_content_dedupe_key_is_normalized_across_site_formats():
    assert content_dedupe_key("Movie ABP-00123", None) == "jav:ABP00123"
    assert content_dedupe_key("Movie abp_00123", None) == "jav:ABP00123"
    assert content_dedupe_key("Uncoded video", "https://neporn.com/video/12345") is None
