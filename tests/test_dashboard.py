import asyncio

import pytest

from missav.dashboard import _PUBLIC_URL_RE, DashboardHost


@pytest.mark.asyncio
async def test_dashboard_requires_token_and_serves_status(monkeypatch):
    monkeypatch.setenv("CLOUDFLARED_BIN", "")
    monkeypatch.setattr("missav.dashboard._resolve_cloudflared", lambda: None)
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


@pytest.mark.asyncio
async def test_dashboard_post_action_requires_token_and_calls_provider(monkeypatch):
    monkeypatch.setenv("CLOUDFLARED_BIN", "")
    monkeypatch.setattr("missav.dashboard.shutil.which", lambda _name: None)
    calls = []

    async def action_provider(path, body):
        calls.append((path, body))
        return {"message": "paused"}

    host = DashboardHost(
        port=0,
        status_provider=dict,
        on_public_url=lambda _url: None,
        action_provider=action_provider,
    )
    host.token = "test-secret"
    await host.start()
    try:
        assert host.server is not None
        reader, writer = await asyncio.open_connection("127.0.0.1", host.port)
        writer.write(
            b"POST /api/control/pause HTTP/1.1\r\n"
            b"Host: localhost\r\nContent-Length: 0\r\n\r\n"
        )
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 401 Unauthorized")
        assert calls == []

        reader, writer = await asyncio.open_connection("127.0.0.1", host.port)
        writer.write(
            b"POST /api/control/pause?token=test-secret HTTP/1.1\r\n"
            b"Host: localhost\r\nContent-Length: 0\r\n\r\n"
        )
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b'"message": "paused"' in response
        assert calls == [("/api/control/pause", b"")]
    finally:
        await host.stop()


def test_cloudflared_configured_bare_name_must_resolve(monkeypatch):
    monkeypatch.setenv("CLOUDFLARED_BIN", "cloudflared")
    monkeypatch.setattr("missav.dashboard.shutil.which", lambda _name: None)
    monkeypatch.setattr("missav.dashboard.platform.system", lambda: "Darwin")
    from missav.dashboard import _resolve_cloudflared

    assert _resolve_cloudflared() is None


def test_cloudflared_configured_bare_name_resolves_to_real_path(monkeypatch):
    monkeypatch.setenv("CLOUDFLARED_BIN", "cloudflared")
    monkeypatch.setattr("missav.dashboard.shutil.which", lambda _name: "/usr/bin/cloudflared")
    monkeypatch.setattr("missav.dashboard.os.path.isfile", lambda _path: True)
    monkeypatch.setattr("missav.dashboard.os.access", lambda _path, _mode: True)
    from missav.dashboard import _resolve_cloudflared

    assert _resolve_cloudflared() == "/usr/bin/cloudflared"
