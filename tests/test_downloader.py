from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from missav.core.downloader import StreamingDownloader
from missav.core.models import VideoQuality


class FakeResponse:
    def __init__(self, chunks, content_length=None):
        self.chunks = chunks
        self.headers = {}
        if content_length is not None:
            self.headers["content-length"] = str(content_length)

    async def aiter_bytes(self, chunk_size):
        for chunk in self.chunks:
            yield chunk


class FakeHttp:
    def __init__(self, response):
        self.response = response
        self.request = None

    @asynccontextmanager
    async def stream(self, url, **kwargs):
        self.request = (url, kwargs)
        yield self.response


@pytest.mark.asyncio
async def test_streaming_download_writes_file_and_reports_progress(tmp_path: Path):
    http = FakeHttp(FakeResponse([b"abc", b"def"], content_length=6))
    downloader = StreamingDownloader(http, chunk_size=3)
    events = []

    result = await downloader.download(
        VideoQuality("720p", "https://neporn.com/file.mp4", headers={"Referer": "https://neporn.com/"}),
        tmp_path / "video.mp4",
        progress=events.append,
    )

    assert result.path.read_bytes() == b"abcdef"
    assert result.size_bytes == 6
    assert events[-1].downloaded_bytes == 6
    assert events[-1].percent == 100
    assert http.request[1]["headers"] == {"Referer": "https://neporn.com/"}


@pytest.mark.asyncio
async def test_failed_download_removes_partial_file(tmp_path: Path):
    http = FakeHttp(FakeResponse([b"abc"], content_length=10))
    target = tmp_path / "video.mp4"

    with pytest.raises(IOError, match="Incomplete download"):
        await StreamingDownloader(http).download(
            VideoQuality("720p", "https://neporn.com/file.mp4"), target
        )

    assert not target.exists()
    assert not (tmp_path / "video.mp4.part").exists()


@pytest.mark.asyncio
async def test_max_bytes_stops_download_and_cleans_partial_file(tmp_path: Path):
    http = FakeHttp(FakeResponse([b"abcdef"]))
    target = tmp_path / "video.mp4"

    with pytest.raises(ValueError, match="max_bytes"):
        await StreamingDownloader(http).download(
            VideoQuality("720p", "https://neporn.com/file.mp4"),
            target,
            max_bytes=4,
        )

    assert not target.exists()
    assert not (tmp_path / "video.mp4.part").exists()
