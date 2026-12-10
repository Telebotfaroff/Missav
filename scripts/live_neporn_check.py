"""Run a live Neporn search and detail-page smoke test.

This is separate from deterministic fixture tests because the site may block CI runners.
"""

from __future__ import annotations

import asyncio
import os

from missav.core.http import HttpClient
from missav.sites.neporn.adapter import NepornAdapter


async def main() -> None:
    query = os.getenv("NEPORN_TEST_QUERY", "audrey holiday").strip()
    async with HttpClient(timeout=30.0) as http:
        adapter = NepornAdapter(http)
        page = await adapter.search(query)

        print(f"Search query: {query}")
        print(f"Search results: {len(page.items)}")
        if not page.items:
            raise RuntimeError("Neporn search returned no videos; check query or site access")

        first = page.items[0]
        print(f"First result: {first.title}")
        print(f"Video ID: {first.video_id}")

        video = await adapter.get_video(first.url)
        print(f"Detail title: {video.title}")
        print(f"Quality options: {len(video.qualities)}")
        print(f"Models: {len(video.models)} · Categories: {len(video.categories)}")

        if not video.video_id:
            raise RuntimeError("Video detail page did not produce a video ID")
        if not video.qualities:
            print("WARNING: No direct download options were detected on the live detail page")


if __name__ == "__main__":
    asyncio.run(main())
