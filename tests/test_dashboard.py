import asyncio

import pytest

from missav.dashboard import DashboardHost, _PUBLIC_URL_RE


@pytest.mark.asyncio
async def test_dashboard_requires_token_and_serves_status(monkeypatch):
    monkeypatch.setenv("CLOUDFLARED_BIN", "")
    monkeypatch.setattr("missav.dashboard.shutil.which", lambda _name: None)
    host = DashboardHost(
        port=0,
        status_provider=lambda: {"counts": {"Queued": 2}, "activity": "Downloading"},
        on_public_url=lambda _url: None,
    )
    host.token = "test-secret"
    await host.start()
    try:
        assert host.server is not None
        reader, writer = await asyncio.open_connection("127.0.0.1", host.port)
        writer.write(b"GET /api/status HTTP/1.1\r\nHost: localhost\r\n\r\n")
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 401 Unauthorized")

        reader, writer = await asyncio.open_connection("127.0.0.1", host.port)
        writer.write(
            b"GET /api/status?token=test-secret HTTP/1.1\r\n"
            b"Host: localhost\r\n\r\n"
        )
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b'"Queued": 2' in response
    finally:
        await host.stop()


def test_cloudflare_quick_tunnel_url_detection():
    line = "INF | https://quiet-marble-otter.trycloudflare.com"
    match = _PUBLIC_URL_RE.search(line)
    assert match is not None
    assert match.group(0) == "https://quiet-marble-otter.trycloudflare.com"
