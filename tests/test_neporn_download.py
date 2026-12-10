from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from missav.core.models import Video, VideoQuality
from missav.sites.neporn.adapter import NepornAdapter


class FakeResponse:
    def __init__(self):
        self.headers = {"content-length": "16"}

    async def aiter_bytes(self, chunk_size):
        yield b"0000ftypisom0000"


class FakeHttp:
    @asynccontextmanager
    async def stream(self, url, **kwargs):
        yield FakeResponse()


def make_video(quality):
    return Video(
        site="neporn",
        video_id="45866",
        title="Sample",
        url="https://neporn.com/video/45866/sample/",
        qualities=(quality,),
    )


@pytest.mark.asyncio
async def test_neporn_download_quality_verifies_mp4(tmp_path: Path):
    quality = VideoQuality("720p", "https://neporn.com/get_file/sample.mp4")
    adapter = NepornAdapter(FakeHttp())

    result = await adapter.download_quality(
        make_video(quality), quality, tmp_path / "sample.mp4"
    )

    assert result.path.read_bytes() == b"0000ftypisom0000"
    assert result.size_bytes == 16


@pytest.mark.asyncio
async def test_neporn_download_rejects_quality_not_in_video(tmp_path: Path):
    quality = VideoQuality("720p", "https://neporn.com/get_file/sample.mp4")
    other = VideoQuality("1080p", "https://neporn.com/get_file/other.mp4")
    adapter = NepornAdapter(FakeHttp())

    with pytest.raises(ValueError, match="must belong"):
        await adapter.download_quality(
            make_video(quality), other, tmp_path / "sample.mp4"
        )


@pytest.mark.asyncio
async def test_neporn_download_rejects_non_mp4_and_removes_file(tmp_path: Path):
    class HtmlResponse:
        def __init__(self):
            self.headers = {"content-length": "20"}

        async def aiter_bytes(self, chunk_size):
            yield b"<html>blocked</html>"

    class HtmlHttp:
        @asynccontextmanager
        async def stream(self, url, **kwargs):
            yield HtmlResponse()

    quality = VideoQuality("720p", "https://neporn.com/get_file/sample.mp4")
    adapter = NepornAdapter(HtmlHttp())
    target = tmp_path / "sample.mp4"

    with pytest.raises(ValueError, match="not a valid MP4"):
        await adapter.download_quality(make_video(quality), quality, target)

    assert not target.exists()
