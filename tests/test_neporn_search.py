from missav.sites.neporn.search import NepornSearch


def test_search_url_uses_neporn_query_parameter():
    search = NepornSearch("https://neporn.com/")
    assert search.search_url("Keisha Grey") == "https://neporn.com/search/?q=Keisha+Grey"
    assert search.search_url("Keisha Grey", page=2).endswith("&page=2")


def test_search_parser_returns_normalized_video_results():
    html = """
    <div class="list-videos">
      <div class="item">
        <a href="/video/456/another-video/"><span class="title">Another Video</span></a>
        <img src="/poster.jpg">
      </div>
    </div>
    <div class="pagination np-pager"><a rel="next" href="/search/?q=test&page=2">Next</a></div>
    """
    result = NepornSearch("https://neporn.com/").parse(html, "test")

    assert result.site == "neporn"
    assert result.query == "test"
    assert len(result.items) == 1
    assert result.items[0].video_id == "456"
    assert result.has_next is True
    assert result.next_url == "https://neporn.com/search/?q=test&page=2"



def test_video_url_rejects_lookalike_external_host():
    from missav.sites.neporn.adapter import NepornAdapter

    class DummyHttp:
        async def get(self, url):
            raise AssertionError("External URL must be rejected before making a request")

    adapter = NepornAdapter(DummyHttp())
    import pytest

    with pytest.raises(ValueError, match="must belong"):
        import asyncio
        asyncio.run(adapter.get_video("https://neporn.com.evil.example/video/1/test/"))
