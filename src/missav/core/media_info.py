"""Read authoritative media metadata from a completed file using ffprobe."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any


async def probe_video(path: str | Path, *, timeout: float = 30.0) -> dict[str, Any]:
    """Return duration, dimensions, codecs, bitrate and file size for a video."""
    executable = shutil.which("ffprobe")
    if not executable:
        raise RuntimeError(
            "ffprobe was not found. Install FFmpeg (which includes ffprobe) and restart the bot."
        )
    target = Path(path)
    process = await asyncio.create_subprocess_exec(
        executable,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "format=duration,size,bit_rate,format_name:stream=codec_name,width,height,avg_frame_rate",
        "-of", "json",
        str(target),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        raise RuntimeError("ffprobe timed out while reading the downloaded video.") from None
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffprobe could not read the downloaded video: {detail[:400]}")
    try:
        payload = json.loads(stdout.decode("utf-8"))
        stream = next(item for item in payload.get("streams", []) if item.get("codec_type", "video") == "video")
        container = payload.get("format", {})
        duration = float(container.get("duration") or 0)
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        size_bytes = int(container.get("size") or target.stat().st_size)
        if duration <= 0 or width <= 0 or height <= 0:
            raise ValueError("duration or dimensions are missing")
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"ffprobe returned incomplete video metadata: {exc}") from exc
    return {
        "duration_seconds": round(duration),
        "width": width,
        "height": height,
        "size_bytes": size_bytes,
        "bit_rate": int(container.get("bit_rate") or 0),
        "video_codec": stream.get("codec_name"),
        "frame_rate": stream.get("avg_frame_rate"),
        "format_name": container.get("format_name"),
    }
