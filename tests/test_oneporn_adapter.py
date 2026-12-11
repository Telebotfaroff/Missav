import pytest

from missav.sites.oneporn.adapter import OnePornAdapter


class FakeResponse:
    def __init__(self, text, url="https://www.1porn.tv/"):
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


def test_oneporn_cards_extract_video_links_and_thumbnails():
    adapter = OnePornAdapter(FakeHttp([]))
    html = """
    <article class="video-item">
      <a href="/videos/sample-video/" title="Sample Video">
        <img data-src="/images/sample.jpg">
      </a>
    </article>
    """
    cards = adapter._cards(html, "https://www.1porn.tv/models/sample/")
    assert len(cards) == 1
    assert cards[0].title == "Sample Video"
    assert cards[0].url == "https://www.1porn.tv/videos/sample-video/"
    assert cards[0].thumbnail == "https://www.1porn.tv/images/sample.jpg"


@pytest.mark.asyncio
async def test_oneporn_search_discovers_search_form_and_parses_results():
    home = FakeResponse(
        '<form action="/search/"><input type="search" name="q"></form>'
    )
    results = FakeResponse(
        '<a href="/videos/test-video/" title="Test Video">Watch</a>',
        "https://www.1porn.tv/search/?q=test&page=1",
    )
    http = FakeHttp([home, results])
    page = await OnePornAdapter(http).search("test")

    assert len(page.items) == 1
    assert page.items[0].site == "1porn"
    assert "q=test" in http.requested[1]


@pytest.mark.asyncio
async def test_oneporn_detail_extracts_labeled_mp4_qualities():
    html = """
    <html><head><meta property="og:title" content="Video title"></head>
    <body><h1>Video title</h1>
    <video>
      <source src="https://www.1porn.tv/media/video_720p.mp4" label="720p" type="video/mp4">
      <source src="https://www.1porn.tv/media/video_1080p.mp4" label="1080p" type="video/mp4">
    </video>
    <a href="/models/sample-model/">Sample Model</a>
    </body></html>
    """
    http = FakeHttp([FakeResponse(html, "https://www.1porn.tv/videos/test-video/")])
    video = await OnePornAdapter(http).get_video("https://www.1porn.tv/videos/test-video/")

    assert video.title == "Video title"
    assert video.models == ("Sample Model",)
    assert [quality.label for quality in video.qualities] == ["720p", "1080p"]
    assert all(quality.headers["Referer"] == video.url for quality in video.qualities)


@pytest.mark.asyncio
async def test_oneporn_rejects_external_video_url():
    adapter = OnePornAdapter(FakeHttp([]))
    with pytest.raises(ValueError, match="1PORN URL"):
        await adapter.get_video("https://www.1porn.tv.evil.example/videos/video/")



@pytest.mark.asyncio
async def test_oneporn_detail_extracts_mp4_variants_from_embedded_player_config_and_cdn():
    html = """
    <html><body><h1>Player video</h1>
    <script>
      player.setup({sources: [
        {file: "https://cdn.example.net/path/movie_720p.mp4", label: "720p"},
        {file: "https://cdn.example.net/path/movie_1080p.mp4", label: "1080p"}
      ]});
    </script>
    </body></html>
    """
    http = FakeHttp([FakeResponse(html, "https://www.1porn.tv/videos/player-video/")])
    video = await OnePornAdapter(http).get_video("https://www.1porn.tv/videos/player-video/")

    assert [quality.label for quality in video.qualities] == ["720p", "1080p"]
    assert all("cdn.example.net" in quality.url for quality in video.qualities)
    assert all(quality.headers["Referer"] == video.url for quality in video.qualities)


@pytest.mark.asyncio
async def test_oneporn_detail_extracts_data_file_and_infers_quality():
    html = """
    <html><body><h1>Data file video</h1>
    <a data-file="https://cdn.example.net/video_720p.mp4">Download 720p</a>
    </body></html>
    """
    http = FakeHttp([FakeResponse(html, "https://www.1porn.tv/videos/data-file/")])
    video = await OnePornAdapter(http).get_video("https://www.1porn.tv/videos/data-file/")

    assert len(video.qualities) == 1
    assert video.qualities[0].label == "720p"



def test_oneporn_quality_inference_handles_numeric_and_dimension_patterns():
    from missav.sites.oneporn.adapter import _quality_label

    assert _quality_label("https://cdn.example/video_1080.mp4") == "1080p"
    assert _quality_label("https://cdn.example/video.mp4", 'resolution: "1280x720"') == "720p"


def test_oneporn_duplicate_unlabeled_sources_get_distinct_labels():
    from bs4 import BeautifulSoup

    from missav.sites.oneporn.adapter import _player_qualities

    soup = BeautifulSoup("""
      <script>
        sources = [
          "https://cdn.example/a.mp4",
          "https://cdn.example/b.mp4"
        ];
      </script>
    """, "html.parser")
    qualities = _player_qualities(soup, "https://www.1porn.tv/videos/test/")
    assert [quality.label for quality in qualities] == [
        "Unknown source 1", "Unknown source 2"
    ]



def test_oneporn_next_url_finds_rel_next_and_numbered_pagination():
    adapter = OnePornAdapter(FakeHttp([]))
    rel_next = """
      <nav class="pagination">
        <a href="/models/sample/?page=1">1</a>
        <a rel="next" href="/models/sample/?page=2">Next</a>
      </nav>
    """
    assert adapter._next_url(
        rel_next, "https://www.1porn.tv/models/sample/"
    ) == "https://www.1porn.tv/models/sample/?page=2"

    numbered = """
      <div class="pagination">
        <a href="/models/sample/?page=1">1</a>
        <a href="/models/sample/?page=2">2</a>
        <a href="/models/sample/?page=3">3</a>
      </div>
    """
    assert adapter._next_url(
        numbered, "https://www.1porn.tv/models/sample/?page=2"
    ) == "https://www.1porn.tv/models/sample/?page=3"


def test_oneporn_next_url_returns_none_on_last_page():
    adapter = OnePornAdapter(FakeHttp([]))
    html = '<div class="pagination"><a href="?page=1">1</a><span>2</span></div>'
    assert adapter._next_url(
        html, "https://www.1porn.tv/models/sample/?page=2"
    ) is None


def test_oneporn_channel_and_site_archive_pagination():
    adapter = OnePornAdapter(FakeHttp([]))
    channel_html = """
      <section class="channel-videos">
        <a href="/videos/channel-video-1/">Video 1</a>
      </section>
      <nav class="pagination">
        <a class="page-numbers" href="/channels/sample/?page=1">1</a>
        <a class="page-numbers" href="/channels/sample/?page=2">2</a>
        <a class="page-numbers next" href="/channels/sample/?page=2">Next</a>
      </nav>
    """
    assert adapter._next_url(
        channel_html, "https://www.1porn.tv/channels/sample/"
    ) == "https://www.1porn.tv/channels/sample/?page=2"

    site_html = """
      <div data-pagination>
        <a href="/sites/sample/?page=2">2</a>
      </div>
    """
    assert adapter._next_url(
        site_html, "https://www.1porn.tv/sites/sample/?page=1"
    ) == "https://www.1porn.tv/sites/sample/?page=2"


@pytest.mark.asyncio
async def test_oneporn_detail_accepts_post_thumbnail_from_external_cdn():
    html = """
    <html><head>
      <meta property="og:image" content="https://images.cdn.example/poster.webp">
    </head><body><h1>CDN thumbnail</h1></body></html>
    """
    http = FakeHttp([FakeResponse(html, "https://www.1porn.tv/videos/cdn-thumbnail/")])
    video = await OnePornAdapter(http).get_video(
        "https://www.1porn.tv/videos/cdn-thumbnail/"
    )
    assert video.thumbnail == "https://images.cdn.example/poster.webp"
