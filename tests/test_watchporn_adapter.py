import pytest

from missav.sites.watchporn.adapter import WatchPornAdapter


class FakeResponse:
    def __init__(self, text, url="https://watchporn.to/"):
        self.text = text
        self.url = url
        self.status_code = 200


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requested = []

    async def get(self, url, **kwargs):
        self.requested.append(url)
        return self.responses.pop(0)


def test_watchporn_cards_parse_video_links_and_posters():
    adapter = WatchPornAdapter(FakeHttp([]))
    html = """
    <article class="video-card">
      <a href="/video/172971/sample-scene/" title="Sample scene">
        <img data-src="https://images.example/poster.jpg">
      </a>
    </article>
    """
    cards = adapter._cards(html, "https://watchporn.to/models/sample/")
    assert len(cards) == 1
    assert cards[0].video_id == "172971"
    assert cards[0].title == "Sample scene"
    assert cards[0].thumbnail == "https://images.example/poster.jpg"


def test_watchporn_ignores_foreign_video_hosts():
    adapter = WatchPornAdapter(FakeHttp([]))
    cards = adapter._cards(
        '<a href="https://watchporn.to.evil.test/video/1/x/">bad</a>',
        "https://watchporn.to/",
    )
    assert cards == ()


@pytest.mark.asyncio
async def test_watchporn_search_discovers_search_form():
    home = FakeResponse('<form action="/"><input type="search" name="s"></form>')
    results = FakeResponse(
        '<article><a href="/video/12/sample/"><h3>Sample</h3></a></article>',
        "https://watchporn.to/?s=sample",
    )
    http = FakeHttp([home, results])
    page = await WatchPornAdapter(http).search("sample")
    assert page.items[0].site == "watchporn"
    assert "s=sample" in http.requested[1]


@pytest.mark.asyncio
async def test_watchporn_detail_extracts_player_sources_and_metadata():
    html = """
    <html><head>
      <meta property="og:title" content="Scene title">
      <meta property="og:image" content="https://images.example/poster.webp">
    </head><body>
      <h1>Scene title</h1>
      <a href="/models/sample-model/">Sample Model</a>
      <script>var player = { video_url: "https://watchporn.to/get_file/5/token/172000/172697/172697_720p.mp4", video_alt_url: "https://watchporn.to/get_file/5/token/172000/172697/172697_1080p.mp4" };</script>
    </body></html>
    """
    http = FakeHttp([FakeResponse(html, "https://watchporn.to/video/12/sample/")])
    video = await WatchPornAdapter(http).get_video("https://watchporn.to/video/12/sample/")
    assert video.title == "Scene title"
    assert video.thumbnail == "https://images.example/poster.webp"
    assert video.people == ("Sample Model",)
    assert [item.label for item in video.qualities] == ["720p", "1080p"]
    assert "/get_file/" in video.qualities[0].url
    assert all(item.headers["Referer"] == video.url for item in video.qualities)
    assert all(item.headers["User-Agent"] == "Mozilla/5.0" for item in video.qualities)
    assert all(item.headers["Accept-Encoding"] == "identity" for item in video.qualities)


def test_watchporn_pagination_follows_next_page():
    adapter = WatchPornAdapter(FakeHttp([]))
    html = '<nav class="pagination"><a href="/models/sample/?page=1">1</a><a class="next" href="/models/sample/?page=2">Next</a></nav>'
    assert adapter._next_url(html, "https://watchporn.to/models/sample/") == "https://watchporn.to/models/sample/?page=2"
