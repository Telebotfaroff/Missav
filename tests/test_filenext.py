from __future__ import annotations

import json

import httpx
import pytest

from missav.core.filenext import FileNextError, FileNextUploader


@pytest.mark.asyncio
async def test_filenext_simple_upload_returns_share_url_and_progress(tmp_path):
    uploaded = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/upload"
        assert request.headers["authorization"] == "Bearer test-key"
        uploaded["body"] = await request.aread()
        return httpx.Response(200, json={"share_url": "https://openfile.one/s/abc", "file_id": "abc"})

    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video-bytes")
    progress = []
    uploader = FileNextUploader(
        "test-key",
        transport=httpx.MockTransport(handler),
    )

    result = await uploader.upload(
        path,
        name="clip.mp4",
        on_progress=lambda current, total: progress.append((current, total)),
    )

    assert result["share_url"] == "https://openfile.one/s/abc"
    assert b"video-bytes" in uploaded["body"]
    assert progress == [(len(b"video-bytes"), len(b"video-bytes"))]


@pytest.mark.asyncio
async def test_filenext_multipart_upload_sends_parts_and_completes(tmp_path):
    received = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "openfile.one" and request.url.path == "/api/v1/uploads":
            payload = json.loads((await request.aread()).decode())
            assert payload["size"] == 5
            return httpx.Response(200, json={
                "upload_id": "upload-1",
                "part_size": 3,
                "part_count": 2,
                "uploaded_parts": [],
                "parts": [
                    {"part_number": 1, "url": "https://storage.test/part-1"},
                    {"part_number": 2, "url": "https://storage.test/part-2"},
                ],
            })
        if request.method == "PUT":
            received[request.url.path] = await request.aread()
            return httpx.Response(200)
        if request.url.path == "/api/v1/uploads/upload-1/complete":
            return httpx.Response(200, json={"share_url": "https://openfile.one/s/multipart"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    path = tmp_path / "large.mp4"
    path.write_bytes(b"abcde")
    progress = []
    uploader = FileNextUploader(
        "test-key",
        part_workers=2,
        simple_limit=2,
        transport=httpx.MockTransport(handler),
    )

    result = await uploader.upload(
        path,
        name="large.mp4",
        on_progress=lambda current, total: progress.append((current, total)),
    )

    assert result["share_url"] == "https://openfile.one/s/multipart"
    assert received == {"/part-1": b"abc", "/part-2": b"de"}
    assert progress[-1] == (5, 5)


@pytest.mark.asyncio
async def test_filenext_requires_api_key(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    uploader = FileNextUploader("")

    with pytest.raises(FileNextError, match="FILENEXT_API_KEY"):
        await uploader.upload(path)
