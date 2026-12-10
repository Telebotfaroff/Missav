from missav.sites.neporn.parser import (
    extract_download_qualities,
    parse_video_cards,
    parse_video_detail,
)


def test_video_cards_do_not_use_preview_as_download():
    html = """
    <div class="list-videos">
      <div class="item">
        <a href="/video/123/sample-video/"><span class="title">Sample Video</span></a>
        <img data-preview="/get_file/preview.mp4/" src="/thumb.jpg">
      </div>
    </div>
    """
    cards = parse_video_cards(html, "https://neporn.com/")

    assert len(cards) == 1
    assert cards[0]["video_id"] == "123"
    assert cards[0]["title"] == "Sample Video"
    assert cards[0]["thumbnail"] == "https://neporn.com/thumb.jpg"


def test_download_anchor_preserves_signed_url_and_filename():
    signed = (
        "https://neporn.com/get_file/9/token/45000/45866/45866_720p.mp4/"
        "?v-acctoken=abc123&download=true&download_filename=sample_720p.mp4"
    )
    html = f'<ul><li class="sort download"><a href="{signed}">720p</a></li></ul>'
    qualities = extract_download_qualities(html, "https://neporn.com/")

    assert len(qualities) == 1
    assert qualities[0].label == "720p"
    assert qualities[0].url == signed
    assert qualities[0].filename == "sample_720p.mp4"


def test_player_fallback_extracts_flashvars_mp4():
    html = """
    <script>
      var flashvars = {video_url: "https://neporn.com/get_file/a/b/1/9/9_720p.mp4/?token=x"};
    </script>
    """
    qualities = extract_download_qualities(html, "https://neporn.com/")

    assert len(qualities) == 1
    assert qualities[0].label == "720p"
    assert "token=x" in qualities[0].url


def test_video_detail_extracts_metadata_and_quality():
    html = """
    <html><head>
      <meta property="og:image" content="/poster.jpg">
      <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"VideoObject",
         "name":"JSON-LD title","contentUrl":"https://neporn.com/file.mp4"}
      </script>
    </head><body>
      <h1>Page title</h1>
      <a href="/models/sample-model/">Sample Model</a>
      <a href="/categories/drama/">Drama</a>
      <li class="sort download">
        <a href="https://neporn.com/get_file/a/b/1/9/9_1080p.mp4/?download=true&download_filename=9_1080p.mp4">1080p</a>
      </li>
    </body></html>
    """
    video = parse_video_detail(
        html,
        "https://neporn.com/video/9/sample-video/",
        "https://neporn.com/",
    )

    assert video["video_id"] == "9"
    assert video["title"] == "Page title"
    assert video["thumbnail"] == "https://neporn.com/poster.jpg"
    assert video["models"] == ("Sample Model",)
    assert video["categories"] == ("Drama",)
    assert video["qualities"][0].label == "1080p"


def test_video_detail_uses_social_image_when_open_graph_image_is_missing():
    html = """
    <html><head>
      <meta name="twitter:image" content="https://img.example/poster.jpg">
    </head><body><h1>Social poster</h1></body></html>
    """
    video = parse_video_detail(
        html,
        "https://neporn.com/video/10/social-poster/",
        "https://neporn.com/",
    )
    assert video["thumbnail"] == "https://img.example/poster.jpg"
