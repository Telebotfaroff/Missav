"""Memory-efficient streaming downloads shared by all site adapters."""

from __future__ import annotations

import inspect
import os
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


ProgressCallback = Callable[
    [DownloadProgress], None | Awaitable[None]
]


class StreamingDownloader:
    """Stream a selected quality to disk using a temporary file and atomic rename."""

    def __init__(self, http: HttpClient, *, chunk_size: int = 256 * 1024) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        self.http = http
        self.chunk_size = chunk_size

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
        downloaded = 0

        try:
            async with self.http.stream(
                quality.url, headers=quality.headers or None
            ) as response:
                raw_length = response.headers.get("content-length")
                total = int(raw_length) if raw_length and raw_length.isdigit() else None
                if max_bytes is not None and total is not None and total > max_bytes:
                    raise ValueError(f"Download exceeds max_bytes ({max_bytes})")

                with temporary.open("wb") as output:
                    async for chunk in response.aiter_bytes(self.chunk_size):
                        if not chunk:
                            continue
                        downloaded += len(chunk)
                        if max_bytes is not None and downloaded > max_bytes:
                            raise ValueError(f"Download exceeds max_bytes ({max_bytes})")
                        output.write(chunk)
                        if progress is not None:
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

                    output.flush()
                    os.fsync(output.fileno())

            if total is not None and downloaded != total:
                raise OSError(
                    f"Incomplete download: received {downloaded} of {total} bytes"
                )

            os.replace(temporary, target)
            return DownloadResult(
                path=target,
                size_bytes=downloaded,
                elapsed_seconds=max(time.monotonic() - started, 0.0),
            )
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
