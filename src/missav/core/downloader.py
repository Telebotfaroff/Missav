"""Streaming and parallel HTTP Range downloads shared by all site adapters."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from missav.core.http import HttpClient
from missav.core.models import VideoQuality


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    downloaded_bytes: int
    total_bytes: int | None
    speed_bytes_per_second: float
    percent: float | None


@dataclass(frozen=True, slots=True)
class DownloadResult:
    path: Path
    size_bytes: int
    elapsed_seconds: float
    parallel: bool = False
    workers: int = 1


ProgressCallback = Callable[[DownloadProgress], None | Awaitable[None]]
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)", re.IGNORECASE)


class StreamingDownloader:
    """Download to a temporary file; use parallel ranges when the origin supports them."""

    def __init__(
        self,
        http: HttpClient,
        *,
        chunk_size: int = 256 * 1024,
        workers: int = 1,
        range_chunk_size: int = 8 * 1024 * 1024,
        retries: int = 2,
    ) -> None:
        if chunk_size < 1 or workers < 1 or range_chunk_size < 1 or retries < 0:
            raise ValueError("Download chunk sizes/workers must be positive and retries non-negative")
        self.http = http
        self.chunk_size = chunk_size
        self.workers = workers
        self.range_chunk_size = range_chunk_size
        self.retries = retries

    async def _notify(
        self,
        progress: ProgressCallback | None,
        downloaded: int,
        total: int | None,
        started: float,
    ) -> None:
        if progress is None:
            return
        elapsed = max(time.monotonic() - started, 1e-9)
        event = DownloadProgress(
            downloaded_bytes=downloaded,
            total_bytes=total,
            speed_bytes_per_second=downloaded / elapsed,
            percent=(downloaded * 100 / total) if total else None,
        )
        result = progress(event)
        if inspect.isawaitable(result):
            await result

    async def _probe(self, quality: VideoQuality) -> int | None:
        headers = dict(quality.headers)
        headers.update({"Range": "bytes=0-0", "Accept-Encoding": "identity"})
        async with self.http.stream(quality.url, headers=headers) as response:
            if getattr(response, "status_code", 200) != 206:
                return None
            match = _CONTENT_RANGE.fullmatch(response.headers.get("content-range", "").strip())
            if not match:
                return None
            start, end, total = map(int, match.groups())
            if start != 0 or end != 0 or total < 1:
                return None
            return total

    async def _sequential(
        self,
        quality: VideoQuality,
        temporary: Path,
        *,
        progress: ProgressCallback | None,
        max_bytes: int | None,
        started: float,
    ) -> DownloadResult:
        downloaded = 0
        async with self.http.stream(
            quality.url,
            headers=quality.headers or None,
        ) as response:
            raw_length = response.headers.get("content-length")
            total = int(raw_length) if raw_length and raw_length.isdigit() else None
            if max_bytes is not None and total is not None and total > max_bytes:
                raise ValueError(f"Download exceeds max_bytes ({max_bytes})")
            with temporary.open("wb") as output:
                async for block in response.aiter_bytes(self.chunk_size):
                    if not block:
                        continue
                    downloaded += len(block)
                    if max_bytes is not None and downloaded > max_bytes:
                        raise ValueError(f"Download exceeds max_bytes ({max_bytes})")
                    output.write(block)
                    await self._notify(progress, downloaded, total, started)
                output.flush()
                os.fsync(output.fileno())
        if total is not None and downloaded != total:
            raise OSError(f"Incomplete download: received {downloaded} of {total} bytes")
        return DownloadResult(temporary, downloaded, max(time.monotonic() - started, 0.0))

    async def _parallel(
        self,
        quality: VideoQuality,
        temporary: Path,
        total: int,
        *,
        progress: ProgressCallback | None,
        started: float,
        workers: int,
    ) -> DownloadResult:
        ranges = [
            (start, min(start + self.range_chunk_size, total) - 1)
            for start in range(0, total, self.range_chunk_size)
        ]
        fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_RDWR, 0o600)
        os.ftruncate(fd, total)
        counts = [0] * len(ranges)
        lock = asyncio.Lock()

        async def transfer(index: int, start: int, end: int) -> None:
            expected = end - start + 1
            last_error: Exception | None = None
            for attempt in range(self.retries + 1):
                received = 0
                headers = dict(quality.headers)
                headers.update({
                    "Range": f"bytes={start}-{end}",
                    "Accept-Encoding": "identity",
                })
                try:
                    async with self.http.stream(quality.url, headers=headers) as response:
                        if response.status_code != 206:
                            raise OSError(f"Range request returned HTTP {response.status_code}")
                        match = _CONTENT_RANGE.fullmatch(
                            response.headers.get("content-range", "").strip()
                        )
                        if not match or tuple(map(int, match.groups())) != (start, end, total):
                            raise OSError(f"Invalid Content-Range for bytes {start}-{end}")
                        async for block in response.aiter_bytes(self.chunk_size):
                            if not block:
                                continue
                            if received + len(block) > expected:
                                raise OSError("Range response exceeded its requested length")
                            if not hasattr(os, "pwrite"):
                                raise OSError("Parallel positional writes are unavailable")
                            await asyncio.to_thread(os.pwrite, fd, block, start + received)
                            received += len(block)
                            async with lock:
                                delta = received - counts[index]
                                counts[index] = received
                                downloaded = sum(counts)
                            if delta:
                                await self._notify(progress, downloaded, total, started)
                    if received != expected:
                        raise OSError(
                            f"Range length mismatch: expected {expected}, received {received}"
                        )
                    return
                except Exception as exc:  # noqa: BLE001 - retry individual range failures
                    last_error = exc
                    async with lock:
                        counts[index] = 0
                    if attempt < self.retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
            raise OSError(f"Range {start}-{end} failed after retries: {last_error}") from last_error

        try:
            semaphore = asyncio.Semaphore(workers)

            async def limited(index: int, start: int, end: int) -> None:
                async with semaphore:
                    await transfer(index, start, end)

            await asyncio.gather(*(
                limited(index, start, end)
                for index, (start, end) in enumerate(ranges)
            ))
            os.fsync(fd)
        finally:
            os.close(fd)
        return DownloadResult(
            temporary,
            total,
            max(time.monotonic() - started, 0.0),
            parallel=True,
            workers=min(workers, len(ranges)),
        )

    async def download(
        self,
        quality: VideoQuality,
        destination: str | Path,
        *,
        progress: ProgressCallback | None = None,
        max_bytes: int | None = None,
    ) -> DownloadResult:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".part")
        started = time.monotonic()
        try:
            total = None
            if self.workers > 1 and hasattr(os, "pwrite"):
                # A CDN may reject the one-byte Range probe even when a normal
                # browser-style GET works. Match BEGG's behavior: fall back to
                # one stream instead of failing the entire download.
                try:
                    total = await self._probe(quality)
                except Exception:  # noqa: BLE001 - probe failure is a fallback condition
                    total = None
            if max_bytes is not None and total is not None and total > max_bytes:
                raise ValueError(f"Download exceeds max_bytes ({max_bytes})")
            if total is not None and self.workers > 1:
                result = await self._parallel(
                    quality, temporary, total,
                    progress=progress, started=started, workers=self.workers,
                )
            else:
                result = await self._sequential(
                    quality, temporary,
                    progress=progress, max_bytes=max_bytes, started=started,
                )
            os.replace(temporary, target)
            return DownloadResult(
                target, result.size_bytes, result.elapsed_seconds,
                result.parallel, result.workers,
            )
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
