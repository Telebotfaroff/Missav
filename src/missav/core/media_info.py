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
    except TimeoutError:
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



async def prepare_streamable_mp4(
    path: str | Path,
    *,
    timeout: float = 180.0,
) -> Path:
    """Remux an MP4 with its index at the front for progressive Telegram playback."""
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError(
            "ffmpeg was not found. Install FFmpeg and restart the bot to prepare streamable videos."
        )
    target = Path(path)
    temporary = target.with_name(f"{target.stem}.faststart.tmp.mp4")
    process = await asyncio.create_subprocess_exec(
        executable,
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(target),
        "-map", "0:v:0",
        "-map", "0:a?",
        "-c", "copy",
        "-movflags", "+faststart",
        "-f", "mp4",
        str(temporary),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        process.kill()
        await process.communicate()
        temporary.unlink(missing_ok=True)
        raise RuntimeError("FFmpeg timed out while preparing the streamable MP4.") from None
    if process.returncode != 0 or not temporary.exists() or temporary.stat().st_size == 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        temporary.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg could not prepare a streamable MP4: {detail[:400]}")
    temporary.replace(target)
    return target


async def prepare_website_thumbnail(
    image_data: bytes,
    thumbnail_path: str | Path,
    *,
    timeout: float = 30.0,
) -> Path:
    """Normalize a website post image into a Telegram-compatible JPEG thumbnail."""
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("ffmpeg was not found; cannot normalize the website thumbnail.")
    if not image_data:
        raise ValueError("Website thumbnail response was empty.")
    output = Path(thumbnail_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    for quality in (5, 8, 11, 14, 17):
        process = await asyncio.create_subprocess_exec(
            executable,
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", "pipe:0",
            "-frames:v", "1",
            "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
            "-q:v", str(quality),
            "-f", "image2",
            str(output),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(
                process.communicate(input=image_data),
                timeout=timeout,
            )
        except TimeoutError:
            process.kill()
            await process.communicate()
            output.unlink(missing_ok=True)
            raise RuntimeError("FFmpeg timed out while normalizing the website thumbnail.") from None
        if process.returncode != 0 or not output.exists() or output.stat().st_size == 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            output.unlink(missing_ok=True)
            raise RuntimeError(f"Website thumbnail could not be decoded: {detail[:300]}")
        if output.stat().st_size <= 200 * 1024:
            return output
    output.unlink(missing_ok=True)
    raise RuntimeError("Website thumbnail exceeds Telegram's 200 KiB limit after compression.")


async def prepare_filenext_thumbnail(
    image_data: bytes,
    thumbnail_path: str | Path,
    *,
    timeout: float = 30.0,
) -> Path:
    """Prepare a sharp, high-resolution poster for a FileNext Telegram link card.

    Unlike Telegram's tiny video-upload thumbnail, a photo link card can use a
    much larger image. Keep up to 1600px on the longest edge and use high JPEG
    quality so the channel post does not look soft or pixelated.
    """
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("ffmpeg was not found; cannot prepare the FileNext poster.")
    if not image_data:
        raise ValueError("Website poster response was empty.")
    output = Path(thumbnail_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    process = await asyncio.create_subprocess_exec(
        executable,
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", "pipe:0",
        "-frames:v", "1",
        "-vf", "scale=1600:1600:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-q:v", "2",
        "-qmin", "2",
        "-qmax", "3",
        "-f", "image2",
        str(output),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _stdout, stderr = await asyncio.wait_for(
            process.communicate(input=image_data),
            timeout=timeout,
        )
    except TimeoutError:
        process.kill()
        await process.communicate()
        output.unlink(missing_ok=True)
        raise RuntimeError("FFmpeg timed out while preparing the FileNext poster.") from None
    if process.returncode != 0 or not output.exists() or output.stat().st_size == 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        output.unlink(missing_ok=True)
        raise RuntimeError(f"FileNext poster could not be decoded: {detail[:300]}")
    if output.stat().st_size > 9 * 1024 * 1024:
        output.unlink(missing_ok=True)
        raise RuntimeError("FileNext poster exceeds Telegram's 9 MiB photo safety limit.")
    return output


async def generate_video_thumbnail(
    video_path: str | Path,
    thumbnail_path: str | Path,
    *,
    timeout: float = 45.0,
) -> Path:
    """Create a Telegram-compatible JPEG thumbnail (max 320px, under 200 KiB)."""
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("ffmpeg was not found; cannot generate a Telegram video thumbnail.")
    source = Path(video_path)
    output = Path(thumbnail_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    async def extract(at: str, quality: int) -> tuple[int, bytes]:
        process = await asyncio.create_subprocess_exec(
            executable,
            "-hide_banner", "-loglevel", "error", "-y",
            "-ss", at,
            "-i", str(source),
            "-frames:v", "1",
            "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
            "-q:v", str(quality),
            "-f", "image2",
            str(output),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            process.kill()
            await process.communicate()
            raise RuntimeError("FFmpeg timed out while generating the video thumbnail.") from None
        return process.returncode, stderr

    code, stderr = await extract("1", 6)
    if code != 0 or not output.exists() or output.stat().st_size == 0:
        output.unlink(missing_ok=True)
        code, stderr = await extract("0", 6)
    if code != 0 or not output.exists() or output.stat().st_size == 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        output.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg could not generate a video thumbnail: {detail[:300]}")
    # Retry with stronger JPEG compression if a detailed frame exceeds Telegram's cap.
    for quality in (8, 10, 12, 15):
        if output.stat().st_size <= 200 * 1024:
            break
        code, stderr = await extract("1", quality)
        if code != 0 or not output.exists() or output.stat().st_size == 0:
            output.unlink(missing_ok=True)
            code, stderr = await extract("0", quality)
        if code != 0 or not output.exists() or output.stat().st_size == 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            output.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg could not compress the video thumbnail: {detail[:300]}")
    if output.stat().st_size > 200 * 1024:
        output.unlink(missing_ok=True)
        raise RuntimeError("Generated Telegram thumbnail still exceeds the 200 KiB limit.")
    return output
