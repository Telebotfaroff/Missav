import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from missav.core.filenext import FileNextUploader
from missav.core.http import HttpClient
from missav.core.errors import SiteRequestError
from missav.core.resource_budget import BoundedCache, MemoryBudget, MIB


class ResourceTests(unittest.TestCase):
    def test_cache_limit_and_expiry(self):
        with patch("missav.core.resource_budget.time.monotonic", return_value=1) as clock:
            cache = BoundedCache(2, ttl=10)
            cache["a"] = 1
            cache["b"] = 2
            self.assertEqual(cache["a"], 1)
            cache["c"] = 3
            self.assertNotIn("b", cache)
            clock.return_value = 12
            self.assertEqual(len(cache), 0)
            self.assertIsNone(cache.get("a"))

    def test_ram_guard_pauses_and_resumes(self):
        with patch.dict("os.environ", {"MISSAV_MIN_FREE_RAM_MIB": "384"}):
            with patch("missav.core.resource_budget.time.monotonic", return_value=10) as clock:
                with patch("missav.core.resource_budget.available_memory_bytes", return_value=200*MIB) as mem:
                    budget = MemoryBudget()
                    self.assertFalse(budget.can_start())
                    mem.return_value = 800*MIB
                    clock.return_value = 13
                    self.assertTrue(budget.can_start())


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_limit(self):
        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(17):
                    yield b"x" * MIB
        client = HttpClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=Body())))
        try:
            with self.assertRaises(SiteRequestError):
                await client.get("https://example.test")
        finally:
            await client.aclose()

    async def test_parts_have_content_length_and_bounded_chunks(self):
        size = 600 * 1024
        class Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                if request.url.path == "/api/v1/uploads":
                    return httpx.Response(200, json={
                        "upload_id": "sample", "part_size": size, "part_count": 1,
                        "uploaded_parts": [], "parts": [{"part_number": 1, "url": "https://storage.test/1"}]})
                if request.method == "PUT":
                    assert request.headers["content-length"] == str(size)
                    count = 0
                    async for chunk in request.stream:
                        assert len(chunk) <= 256 * 1024
                        assert chunk == b"a" * len(chunk)
                        count += len(chunk)
                    assert count == size
                    return httpx.Response(200)
                return httpx.Response(200, json={"share_url": "https://example.test/s/1"})
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sample.mp4"
            path.write_bytes(b"a" * size)
            result = await FileNextUploader("test", simple_limit=0, transport=Transport()).upload(path)
            self.assertEqual(result["share_url"], "https://example.test/s/1")
