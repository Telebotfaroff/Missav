"""Benchmark Neporn byte-range support without downloading a complete video.

The benchmark transfers at most 16 MiB by default: one small capability probe,
then the same bounded sample once sequentially and once concurrently.
"""

from __future__ import annotations

import asyncio
import os
import re
import time

from missav.core.http import HttpClient
from missav.sites.neporn.adapter import NepornAdapter

_CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")
MAX_SAMPLE_MIB = 8
RANGE_WORKERS = 4


class RangeNotSupported(RuntimeError):
    """Raised when the origin ignores or rejects a byte-range request."""


async def fetch_range(
    http: HttpClient,
    url: str,
    headers: dict[str, str],
    start: int,
    end: int,
    expected_total: int | None = None,
) -> tuple[int, int]:
    request_headers = {
        **headers,
        "Accept-Encoding": "identity",
        "Range": f"bytes={start}-{end}",
    }
    async with http.stream(url, headers=request_headers) as response:
        if response.status_code != 206:
            raise RangeNotSupported(
                f"Range request bytes={start}-{end} returned HTTP "
                f"{response.status_code}, expected 206; response body was not read"
            )

        match = _CONTENT_RANGE.match(response.headers.get("Content-Range", ""))
        if not match:
            raise RangeNotSupported("Server returned 206 without a valid Content-Range")

        actual_start, actual_end = int(match.group(1)), int(match.group(2))
        total_text = match.group(3)
        if actual_start != start or actual_end != end or total_text == "*":
            raise RangeNotSupported(
                f"Unexpected Content-Range: {response.headers.get('Content-Range')}"
            )

        total = int(total_text)
        if expected_total is not None and total != expected_total:
            raise RangeNotSupported("Resource size changed between range requests")

        expected_length = end - start + 1
        received = 0
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > expected_length:
                raise RangeNotSupported("Range response exceeded the requested byte count")

        if received != expected_length:
            raise RangeNotSupported(
                f"Incomplete range: expected {expected_length} bytes, received {received}"
            )
        return received, total


async def main() -> None:
    query = os.getenv("NEPORN_TEST_QUERY", "audrey holiday").strip()
    requested_mib = int(os.getenv("NEPORN_TEST_SAMPLE_MB", "8"))
    if not 1 <= requested_mib <= MAX_SAMPLE_MIB:
        raise ValueError(f"Sample size must be between 1 and {MAX_SAMPLE_MIB} MiB")

    sample_bytes = requested_mib * 1024 * 1024

    async with HttpClient(timeout=60, max_connections=RANGE_WORKERS + 2) as http:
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
            raise RuntimeError("No downloadable qualities found in the first five results")

        quality = selected.qualities[0]
        headers = dict(quality.headers or {})

        print(f"Title: {selected.title}", flush=True)
        print(f"Video ID: {selected.video_id}", flush=True)
        print(f"Selected quality: {quality.label}", flush=True)
        print(f"Hard sample limit: {requested_mib} MiB per benchmark", flush=True)

        probe_started = time.perf_counter()
        probe_size, total_size = await fetch_range(
            http, quality.url, headers, 0, 0
        )
        probe_elapsed = max(time.perf_counter() - probe_started, 0.001)
        print(
            f"Range support: PASS (206 Partial Content, 1-byte probe, "
            f"Accept-Ranges={quality.headers.get('Accept-Ranges', 'not advertised') if quality.headers else 'not advertised'})",
            flush=True,
        )
        print(f"Remote file size: {total_size / 1048576:.1f} MiB", flush=True)

        chunk_size = (sample_bytes + RANGE_WORKERS - 1) // RANGE_WORKERS
        ranges = [
            (start, min(start + chunk_size, sample_bytes) - 1)
            for start in range(0, sample_bytes, chunk_size)
        ]

        sequential_started = time.perf_counter()
        sequential_bytes = 0
        for start, end in ranges:
            count, _ = await fetch_range(
                http, quality.url, headers, start, end, total_size
            )
            sequential_bytes += count
        sequential_elapsed = max(time.perf_counter() - sequential_started, 0.001)
        sequential_speed = sequential_bytes / sequential_elapsed / 1048576

        parallel_started = time.perf_counter()
        results_parallel = await asyncio.gather(
            *(
                fetch_range(http, quality.url, headers, start, end, total_size)
                for start, end in ranges
            )
        )
        parallel_bytes = sum(count for count, _ in results_parallel)
        parallel_elapsed = max(time.perf_counter() - parallel_started, 0.001)
        parallel_speed = parallel_bytes / parallel_elapsed / 1048576

        print(
            f"Sequential: {sequential_bytes / 1048576:.2f} MiB in "
            f"{sequential_elapsed:.2f}s ({sequential_speed:.2f} MiB/s)",
            flush=True,
        )
        print(
            f"Parallel ({len(ranges)} workers): {parallel_bytes / 1048576:.2f} MiB in "
            f"{parallel_elapsed:.2f}s ({parallel_speed:.2f} MiB/s)",
            flush=True,
        )
        print(
            f"Speed ratio: {parallel_speed / sequential_speed:.2f}x",
            flush=True,
        )
        print(
            f"PASS: only {probe_size + sequential_bytes + parallel_bytes} bytes "
            f"requested; no full video was downloaded or written to disk.",
            flush=True,
        )


if __name__ == "__main__":
    asyncio.run(main())
