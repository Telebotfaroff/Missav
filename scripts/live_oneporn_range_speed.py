"""Bounded 1PORN MP4 range-speed test; never downloads a complete video."""
# Benchmark is intentionally capped at 64 MiB per transfer.
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

DETAIL_URL = "https://www.1porn.tv/videos/mistaken-broadcast/"
BASE_HOST = "www.1porn.tv"
SAMPLE_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 2 * 1024 * 1024
WORKERS = 32
TIMEOUT = httpx.Timeout(connect=20.0, read=45.0, write=20.0, pool=20.0)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
}


def check_host(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"1porn.tv", "www.1porn.tv"}:
        raise RuntimeError("Refusing a media URL outside 1porn.tv")


def content_range(response: httpx.Response) -> tuple[int, int, int]:
    value = response.headers.get("content-range", "")
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", value.strip())
    if not match:
        raise RuntimeError(f"Missing/invalid Content-Range (HTTP {response.status_code})")
    return tuple(map(int, match.groups()))


async def transfer(client: httpx.AsyncClient, url: str, start: int, end: int) -> int:
    check_host(url)
    headers = {"Range": f"bytes={start}-{end}", "Referer": DETAIL_URL}
    received = 0
    async with client.stream("GET", url, headers=headers) as response:
        if response.status_code != 206:
            # Exit without consuming a possible full-file HTTP 200 response.
            raise RuntimeError(f"Range request returned HTTP {response.status_code}, expected 206")
        actual_start, actual_end, _ = content_range(response)
        if (actual_start, actual_end) != (start, end):
            raise RuntimeError(
                f"Wrong Content-Range: expected {start}-{end}, got {actual_start}-{actual_end}"
            )
        async for block in response.aiter_bytes(256 * 1024):
            received += len(block)
    expected = end - start + 1
    if received != expected:
        raise RuntimeError(f"Range length mismatch: expected {expected}, received {received}")
    return received


async def main() -> None:
    limits = httpx.Limits(max_connections=WORKERS, max_keepalive_connections=WORKERS)
    async with httpx.AsyncClient(
        headers=HEADERS, timeout=TIMEOUT, limits=limits, follow_redirects=True
    ) as client:
        page = await client.get(DETAIL_URL)
        page.raise_for_status()
        final_page = str(page.url)
        if urlparse(final_page).hostname not in {"1porn.tv", "www.1porn.tv"}:
            raise RuntimeError("Detail page redirected outside 1porn.tv")
        soup = BeautifulSoup(page.text, "html.parser")
        candidates = []
        for node in soup.select("video source[src], source[src]"):
            if (node.get("label") or "").strip().lower() == "720p":
                candidates.append(node.get("src"))
        if not candidates:
            raise RuntimeError("No 720p MP4 source found on the selected detail page")
        media_url = candidates[0]
        check_host(media_url)
        print("[VIDEO] Detail page parsed; selected 720p MP4 source (URL hidden).")

        # One-byte probe confirms Range support and discovers the true object size.
        async with client.stream(
            "GET", media_url,
            headers={"Range": "bytes=0-0", "Referer": final_page},
        ) as probe:
            if probe.status_code != 206:
                raise RuntimeError(
                    f"Range probe returned HTTP {probe.status_code}; expected 206. "
                    "Probe closed without reading a full response."
                )
            start, end, total = content_range(probe)
            if (start, end) != (0, 0):
                raise RuntimeError("Range probe returned an unexpected byte interval")
            first_byte = await probe.aread()
            if len(first_byte) != 1:
                raise RuntimeError("Range probe did not return exactly one byte")
        sample = min(SAMPLE_BYTES, total)
        if sample < CHUNK_BYTES * 2:
            raise RuntimeError(f"Media object too small for benchmark: {total} bytes")
        print(
            f"[RANGE] PASS · HTTP 206 · total={total / 1048576:.1f} MiB · "
            f"bounded sample={sample / 1048576:.1f} MiB per run"
        )

        # Sequential baseline: one bounded range only.
        started = time.perf_counter()
        count = await transfer(client, media_url, 0, sample - 1)
        elapsed = time.perf_counter() - started
        print(
            f"[SEQUENTIAL] PASS · {count / 1048576:.1f} MiB · {elapsed:.2f}s · "
            f"{count / 1048576 / elapsed:.2f} MiB/s"
        )

        # Parallel test: same bytes, split into fixed 2 MiB ranges.
        ranges = [
            (start, min(start + CHUNK_BYTES - 1, sample - 1))
            for start in range(0, sample, CHUNK_BYTES)
        ]
        semaphore = asyncio.Semaphore(WORKERS)

        async def bounded_range(start: int, end: int) -> int:
            async with semaphore:
                return await transfer(client, media_url, start, end)

        started = time.perf_counter()
        counts = await asyncio.gather(*(bounded_range(a, b) for a, b in ranges))
        elapsed = time.perf_counter() - started
        count = sum(counts)
        if count != sample:
            raise RuntimeError(f"Parallel byte total mismatch: {count} != {sample}")
        print(
            f"[PARALLEL] PASS · {len(ranges)} ranges · {WORKERS} workers · "
            f"{count / 1048576:.1f} MiB · {elapsed:.2f}s · "
            f"{count / 1048576 / elapsed:.2f} MiB/s"
        )
        print(
            f"[DONE] transferred={1 + sample * 2:,} bytes including 1-byte probe; "
            "no media file saved and no full video downloaded."
        )


if __name__ == "__main__":
    asyncio.run(main())
