"""FileNext resumable uploader, ported from the BEGG upload flow."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

API_BASE = "https://openfile.one/api/v1"
SIMPLE_LIMIT = 25 * 1024 * 1024
RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504, 524}
MAX_RETRIES = 5
_TOTAL_PARTS = max(1, min(12, int(os.getenv("FILENEXT_TOTAL_PART_WORKERS", "8"))))
_PART_SEMAPHORE = asyncio.Semaphore(_TOTAL_PARTS)
ProgressCallback = Callable[[int, int], Awaitable[None] | None]


class FileNextError(RuntimeError):
    """Raised when FileNext rejects or interrupts an upload."""


class FileNextUploader:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        part_workers: int | None = None,
        simple_limit: int = SIMPLE_LIMIT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.getenv("FILENEXT_API_KEY", "")).strip()
        self.part_workers = max(
            1,
            min(12, part_workers or int(os.getenv("FILENEXT_PART_WORKERS", "8"))),
        )
        self.simple_limit = max(0, simple_limit)
        self.transport = transport

    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise FileNextError("FILENEXT_API_KEY is missing. Add your FileNext API key to Colab credentials.")
        return {"Authorization": f"Bearer {self.api_key}"}

    async def _json(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        timeout: float = 120,
    ) -> dict[str, Any]:
        response = await client.request(
            method,
            API_BASE + path,
            headers={**self._headers(), **({"Content-Type": "application/json"} if body is not None else {})},
            json=body,
            timeout=timeout,
        )
        raw = response.text
        try:
            data = response.json() if raw else {}
        except ValueError:
            data = {"error": raw[:500]}
        if not response.is_success:
            detail = data.get("error") or data.get("message") or raw
            raise FileNextError(f"FileNext {method} {path} failed ({response.status_code}): {str(detail)[:500]}")
        if not isinstance(data, dict):
            raise FileNextError("FileNext returned an unexpected response.")
        return data

    @staticmethod
    async def _progress(callback: ProgressCallback | None, current: int, total: int) -> None:
        if callback is None:
            return
        result = callback(current, total)
        if inspect.isawaitable(result):
            await result

    async def upload(
        self,
        path: str | Path,
        *,
        name: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        file_path = Path(path)
        if not file_path.is_file():
            raise FileNextError(f"FileNext source file does not exist: {file_path}")
        size = file_path.stat().st_size
        if size <= 0:
            raise FileNextError("FileNext cannot upload an empty file.")
        filename = name or file_path.name

        limits = httpx.Limits(max_connections=max(8, self.part_workers + 2), max_keepalive_connections=max(4, self.part_workers))
        timeout = httpx.Timeout(connect=30, read=900, write=900, pool=60)
        async with httpx.AsyncClient(
            limits=limits,
            timeout=timeout,
            follow_redirects=True,
            transport=self.transport,
        ) as client:
            if size <= self.simple_limit:
                result = await self._simple_or_multipart(client, file_path, filename, size, on_progress)
            else:
                result = await self._multipart(client, file_path, filename, size, on_progress)
        share_url = result.get("share_url") or result.get("url")
        if not share_url:
            raise FileNextError("FileNext completed the upload but returned no share URL.")
        result["share_url"] = str(share_url)
        return result

    async def _simple_or_multipart(
        self,
        client: httpx.AsyncClient,
        path: Path,
        filename: str,
        size: int,
        on_progress: ProgressCallback | None,
    ) -> dict[str, Any]:
        try:
            data = await asyncio.to_thread(path.read_bytes)
            response = await client.post(
                API_BASE + "/upload",
                headers=self._headers(),
                files={"file": (filename, data, "video/mp4")},
                data={"name": filename},
                timeout=900,
            )
            try:
                result = response.json()
            except ValueError:
                result = {"error": response.text[:500]}
            if response.is_success:
                await self._progress(on_progress, size, size)
                if not isinstance(result, dict):
                    raise FileNextError("FileNext returned an unexpected simple-upload response.")
                return result
            if response.status_code not in RETRYABLE_STATUSES:
                detail = result.get("error") or result.get("message") or response.text
                raise FileNextError(f"FileNext upload failed ({response.status_code}): {str(detail)[:500]}")
            log.warning("FileNext simple upload returned HTTP %s; switching to multipart.", response.status_code)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            log.warning("FileNext simple upload transport failed; switching to multipart: %s", exc)
        return await self._multipart(client, path, filename, size, on_progress)

    async def _multipart(
        self,
        client: httpx.AsyncClient,
        path: Path,
        filename: str,
        size: int,
        on_progress: ProgressCallback | None,
    ) -> dict[str, Any]:
        upload = await self._json(
            client,
            "/uploads",
            method="POST",
            body={"name": filename, "size": size, "mime": "video/mp4"},
        )
        upload_id = str(upload.get("upload_id") or "")
        part_size = int(upload.get("part_size") or 0)
        part_count = int(upload.get("part_count") or 0)
        if not upload_id or part_size <= 0 or part_count <= 0:
            raise FileNextError("FileNext returned an invalid multipart upload session.")

        stored = upload if "uploaded_parts" in upload else await self._json(
            client, "/uploads/" + quote(upload_id, safe="")
        )
        existing = stored.get("uploaded_parts") or upload.get("uploaded_parts") or []
        completed = {int(item.get("part_number", 0)) for item in existing}
        transferred = sum(int(item.get("size") or 0) for item in existing)
        await self._progress(on_progress, min(transferred, size), size)

        urls = {
            int(part.get("part_number", 0)): str(part.get("url") or "")
            for part in upload.get("parts") or []
        }
        pending = [number for number in range(1, part_count + 1) if number not in completed]
        missing = [number for number in pending if not urls.get(number)]
        for offset in range(0, len(missing), 20):
            refreshed = await self._json(
                client,
                "/uploads/" + quote(upload_id, safe="") + "/parts",
                method="POST",
                body={"part_numbers": missing[offset : offset + 20]},
            )
            for part in refreshed.get("parts") or []:
                urls[int(part["part_number"])] = str(part.get("url") or "")

        transferred_lock = asyncio.Lock()
        index_lock = asyncio.Lock()
        next_index = 0
        first_error: Exception | None = None

        async def read_part(number: int) -> bytes:
            offset = (number - 1) * part_size
            length = min(part_size, size - offset)

            def read() -> bytes:
                with path.open("rb") as handle:
                    handle.seek(offset)
                    return handle.read(length)

            payload = await asyncio.to_thread(read)
            if len(payload) != length:
                raise FileNextError(f"Could not read FileNext part {number}.")
            return payload

        async def upload_part(number: int) -> None:
            nonlocal transferred
            payload = await read_part(number)
            last_error: BaseException | None = None
            for attempt in range(MAX_RETRIES):
                try:
                    url = urls.get(number)
                    if not url:
                        refreshed = await self._json(
                            client,
                            "/uploads/" + quote(upload_id, safe="") + "/parts",
                            method="POST",
                            body={"part_numbers": [number]},
                        )
                        url = next(
                            (str(item.get("url") or "") for item in refreshed.get("parts") or []
                             if int(item.get("part_number", 0)) == number),
                            "",
                        )
                        if url:
                            urls[number] = url
                    if not url:
                        raise FileNextError(f"FileNext did not return a signed URL for part {number}.")
                    async with _PART_SEMAPHORE:
                        response = await client.put(
                            url,
                            content=payload,
                            headers={"Content-Type": "application/octet-stream"},
                            timeout=600,
                        )
                    if not response.is_success:
                        raise FileNextError(f"FileNext part {number} returned HTTP {response.status_code}.")
                    async with transferred_lock:
                        transferred = min(size, transferred + len(payload))
                        current = transferred
                    await self._progress(on_progress, current, size)
                    return
                except (httpx.HTTPError, FileNextError) as exc:
                    last_error = exc
                    urls.pop(number, None)
                    if attempt + 1 < MAX_RETRIES:
                        await asyncio.sleep(1.5 * (attempt + 1))
            raise FileNextError(
                f"FileNext upload interrupted at part {number}/{part_count} "
                f"(upload ID {upload_id}): {last_error}"
            )

        async def worker() -> None:
            nonlocal next_index, first_error
            while first_error is None:
                async with index_lock:
                    if next_index >= len(pending):
                        return
                    number = pending[next_index]
                    next_index += 1
                try:
                    await upload_part(number)
                except Exception as exc:
                    first_error = exc
                    return

        await asyncio.gather(*(worker() for _ in range(min(self.part_workers, len(pending)))))
        if first_error is not None:
            raise FileNextError(f"{first_error}. Resume ID: {upload_id}") from first_error

        return await self._json(
            client,
            "/uploads/" + quote(upload_id, safe="") + "/complete",
            method="POST",
            timeout=300,
        )
