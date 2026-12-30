"""Shared asynchronous HTTP transport; parsing stays inside each site adapter."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Self

import httpx

from missav.core.errors import SiteRequestError


class HttpClient:
    def __init__(
        self,
        *,
        timeout: float = 25.0,
        user_agent: str = "Mozilla/5.0 (compatible; MissavBot/0.1)",
        max_connections: int = 20,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=min(8, max_connections),
        )
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            limits=limits,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        )

    async def get(self, url: str, **kwargs: object) -> httpx.Response:
        try:
            async with self._client.stream("GET", url, **kwargs) as response:
                response.raise_for_status()
                # Metadata/posters only; large media uses stream().
                body = bytearray()
                async for block in response.aiter_bytes(256 * 1024):
                    if len(body) + len(block) > 16 * 1024 * 1024:
                        raise SiteRequestError("Metadata response exceeds 16 MiB.")
                    body.extend(block)
                headers = httpx.Headers(response.headers)
                for name in ("content-encoding", "content-length", "transfer-encoding"):
                    headers.pop(name, None)
                return httpx.Response(
                    response.status_code, headers=headers, content=bytes(body),
                    request=response.request, extensions=response.extensions,
                    history=response.history,
                )
        except httpx.HTTPError as exc:
            raise SiteRequestError(f"GET request failed for {url}: {exc}") from exc

    @asynccontextmanager
    async def stream(
        self, url: str, **kwargs: object
    ) -> AsyncIterator[httpx.Response]:
        """Open a streaming GET response without buffering its body in memory."""
        try:
            async with self._client.stream("GET", url, **kwargs) as response:
                response.raise_for_status()
                yield response
        except httpx.HTTPError as exc:
            raise SiteRequestError(f"Streaming GET failed for {url}: {exc}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
