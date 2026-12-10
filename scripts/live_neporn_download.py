"""Run a real Neporn search, resolve a quality, download it, and validate MP4 bytes."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from pathlib import Path

from missav.core.http import HttpClient
from missav.sites.neporn.adapter import NepornAdapter


async def main() -> None:
    query = os.getenv("NEPORN_TEST_QUERY", "audrey holiday").strip()
    max_mb = int(os.getenv("NEPORN_TEST_MAX_MB", "4096"))
    max_bytes = max_mb * 1024 * 1024

    async with HttpClient(timeout=120) as http:
        adapter = NepornAdapter(http)
        results = await adapter.search(query)
        if not results.items:
            raise RuntimeError(f"Neporn returned no search results for: {query}")

        selected = None
        for item in results.items[:5]:
            detail = await adapter.get_video(item.url)
            if detail.qualities:
                selected = detail
                break

        if selected is None:
            raise RuntimeError("No downloadable qualities found in the first five search results")

        quality = selected.qualities[0]
        safe_title = re.sub(r"[^A-Za-z0-9._-]+", "_", selected.title).strip("._")
        filename = quality.filename or f"{safe_title or selected.video_id}_{quality.label}.mp4"
        filename = Path(filename).name
        target = Path(tempfile.gettempdir()) / "neporn-live-download" / filename
        updates = 0
        last_report = 0.0

        def report(progress) -> None:
            nonlocal updates, last_report
            updates += 1
            now = time.monotonic()
            if now - last_report >= 5 or progress.percent == 100:
                total = progress.total_bytes or 0
                percent = f"{progress.percent:.1f}%" if progress.percent is not None else "unknown"
                print(
                    f"Progress: {progress.downloaded_bytes / 1048576:.1f} MiB / "
                    f"{total / 1048576:.1f} MiB ({percent}), "
                    f"{progress.speed_bytes_per_second / 1048576:.2f} MiB/s",
                    flush=True,
                )
                last_report = now

        print(f"Title: {selected.title}", flush=True)
        print(f"Video ID: {selected.video_id}", flush=True)
        print(f"Selected quality: {quality.label}", flush=True)
        print(f"Maximum allowed download: {max_mb} MiB", flush=True)

        started = time.monotonic()
        result = await adapter.download_quality(
            selected,
            quality,
            target,
            progress=report,
            max_bytes=max_bytes,
        )
        elapsed = max(time.monotonic() - started, 0.001)
        with result.path.open("rb") as downloaded:
            signature = downloaded.read(12)
        if len(signature) < 8 or signature[4:8] != b"ftyp":
            raise RuntimeError("MP4 signature validation failed after download")
        print(
            f"PASS: downloaded {result.size_bytes} bytes in {elapsed:.1f}s "
            f"({result.size_bytes / elapsed / 1048576:.2f} MiB/s); "
            f"MP4 ftyp signature verified; progress callbacks={updates}",
            flush=True,
        )
        result.path.unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
