from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from missav.core.downloader import StreamingDownloader
from missav.core.models import VideoQuality


class FakeResponse:
    def __init__(self, body: bytes, status_code: int, headers: dict[str, str]):
        self.body = body
        self.status_code = status_code
        self.headers = headers

    async def aiter_bytes(self, chunk_size: int):
        for offset in range(0, len(self.body), chunk_size):
            yield self.body[offset : offset + chunk_size]


class RangeHttp:
    def __init__(self, body: bytes, *, supports_ranges: bool = True):
        self.body = body
        self.supports_ranges = supports_ranges
        self.requests: list[dict[str, str]] = []

    @asynccontextmanager
    async def stream(self, url: str, **kwargs):
        headers = kwargs.get("headers") or {}
        self.requests.append(headers)
        range_header = headers.get("Range")
        if range_header and self.supports_ranges:
            start, end = map(int, range_header.removeprefix("bytes=").split("-"))
            payload = self.body[start : end + 1]
            response = FakeResponse(
                payload,
                206,
                {"content-range": f"bytes {start}-{end}/{len(self.body)}"},
            )
        else:
            response = FakeResponse(
                self.body,
                200,
                {"content-length": str(len(self.body))},
            )
        yield response


@pytest.mark.asyncio
async def test_parallel_range_download_reassembles_file_and_reports_complete_progress(tmp_path: Path):
    body = bytes(range(100))
    http = RangeHttp(body)
    events = []
    result = await StreamingDownloader(
        http, chunk_size=3, workers=4, range_chunk_size=13
    ).download(
        VideoQuality("720p", "https://neporn.com/video.mp4"),
        tmp_path / "parallel.mp4",
        progress=events.append,
    )

    assert result.path.read_bytes() == body
    assert result.size_bytes == len(body)
    assert result.parallel is True
    assert result.workers == 4
    assert events[-1].downloaded_bytes == len(body)
    assert events[-1].percent == 100
    assert len(http.requests) > 2


@pytest.mark.asyncio
async def test_range_unsupported_falls_back_to_sequential(tmp_path: Path):
    body = b"sequential-fallback"
    http = RangeHttp(body, supports_ranges=False)
    result = await StreamingDownloader(
        http, workers=8, range_chunk_size=4
    ).download(
        VideoQuality("720p", "https://1porn.tv/video.mp4"),
        tmp_path / "fallback.mp4",
    )

    assert result.path.read_bytes() == body
    assert result.parallel is False
    assert result.workers == 1
    assert len(http.requests) == 2


@pytest.mark.asyncio
async def test_failed_parallel_download_removes_partial_file(tmp_path: Path):
    body = bytes(range(64))
    http = RangeHttp(body)
    http.body = body
    target = tmp_path / "partial.mp4"

    class BrokenRangeHttp(RangeHttp):
        @asynccontextmanager
        async def stream(self, url: str, **kwargs):
            headers = kwargs.get("headers", {})
            if headers.get("Range") == "bytes=13-25":
                raise OSError("simulated range failure")
            async with super().stream(url, **kwargs) as response:
                yield response

    broken = BrokenRangeHttp(body)
    with pytest.raises(OSError, match="Range 13-25 failed"):
        await StreamingDownloader(
            broken, chunk_size=4, workers=2, range_chunk_size=13, retries=0
        ).download(
            VideoQuality("720p", "https://neporn.com/video.mp4"), target
        )

    assert not target.exists()
    assert not target.with_name(target.name + ".part").exists()

@pytest.mark.asyncio
async def test_range_probe_http_error_falls_back_to_sequential(tmp_path: Path):
    body = b"browser-get-fallback"

    class ProbeDeniedHttp(RangeHttp):
        @asynccontextmanager
        async def stream(self, url: str, **kwargs):
            headers = kwargs.get("headers") or {}
            if headers.get("Range") == "bytes=0-0":
                raise OSError("simulated HTTP 403 on range probe")
            async with super().stream(url, **kwargs) as response:
                yield response

    http = ProbeDeniedHttp(body)
    result = await StreamingDownloader(
        http, workers=16, range_chunk_size=4
    ).download(
        VideoQuality("720p", "https://watchporn.to/get_file/video.mp4"),
        tmp_path / "probe-denied.mp4",
    )

    assert result.path.read_bytes() == body
    assert result.parallel is False
    assert result.workers == 1
    assert len(http.requests) == 1
