"""In-process status dashboard exposed through a free localhost.run SSH tunnel."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import shutil
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)

_DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Missav Control Center</title>
<style>
:root{color-scheme:dark;font-family:Inter,system-ui,sans-serif;background:#0b1020;color:#edf2ff}
body{margin:0;padding:24px;max-width:1100px;margin:auto}
h1{margin:0 0 6px;font-size:26px}.muted{color:#94a3b8}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:22px 0}
.card{background:#151d32;border:1px solid #26334f;border-radius:14px;padding:16px}
.value{font-size:28px;font-weight:700;margin-top:8px}
section{background:#151d32;border:1px solid #26334f;border-radius:14px;padding:16px;margin:14px 0}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:10px 8px;border-bottom:1px solid #26334f}
th{color:#94a3b8;font-weight:600}.status{font-weight:700;text-transform:uppercase}
pre{white-space:pre-wrap;overflow-wrap:anywhere;color:#cbd5e1}
@media(max-width:600px){body{padding:14px}td,th{padding:8px 4px;font-size:12px}}
</style>
</head>
<body>
<h1>Missav Control Center</h1><div class="muted" id="updated">Connecting…</div>
<div class="grid" id="counts"></div>
<section><h2>Current activity</h2><pre id="activity">Waiting for activity…</pre></section>
<section><h2>Recent jobs</h2><div style="overflow-x:auto"><table><thead><tr><th>ID</th><th>Status</th><th>Source</th><th>Updated</th></tr></thead><tbody id="jobs"></tbody></table></div></section>
<script>
const token=new URLSearchParams(location.search).get("token");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function refresh(){
 try{
  const r=await fetch("/api/status?token="+encodeURIComponent(token||""),{cache:"no-store"});
  if(!r.ok)throw new Error("Dashboard authentication failed");
  const d=await r.json();
  document.getElementById("updated").textContent="Last refreshed "+new Date().toLocaleTimeString();
  document.getElementById("counts").innerHTML=Object.entries(d.counts||{}).map(([k,v])=>'<div class="card"><div class="muted">'+esc(k)+'</div><div class="value">'+esc(v)+'</div></div>').join("");
  document.getElementById("activity").textContent=d.activity||"No active transfer";
  document.getElementById("jobs").innerHTML=(d.jobs||[]).map(j=>'<tr><td>#'+esc(j.id)+'</td><td class="status">'+esc(j.status)+'</td><td>'+esc(j.source)+'</td><td>'+esc(j.updated_at)+'</td></tr>').join("")||'<tr><td colspan="4">No jobs yet</td></tr>';
 }catch(e){document.getElementById("updated").textContent=e.message}
}
refresh();setInterval(refresh,3000);
</script>
</body></html>"""


class DashboardHost:
    """Serve a token-protected dashboard and optionally expose it via localhost.run."""

    def __init__(self, *, port: int, status_provider, on_public_url) -> None:
        self.port = port
        self.status_provider = status_provider
        self.on_public_url = on_public_url
        self.token = os.getenv("DASHBOARD_TOKEN", "").strip() or secrets.token_urlsafe(28)
        self.server: asyncio.AbstractServer | None = None
        self.tunnel: asyncio.subprocess.Process | None = None
        self._tunnel_task: asyncio.Task | None = None
        self._url_reported = False
        self._named_tunnel = False

    async def start(self) -> None:
        try:
            self.server = await asyncio.start_server(self._handle_client, "0.0.0.0", self.port)
        except OSError:
            log.exception("Could not bind dashboard server on port %s; bot will continue without dashboard", self.port)
            return
        log.info("Dashboard server listening on 0.0.0.0:%s", self.port)
        ssh = os.getenv("LOCALHOST_RUN_SSH_BIN", "").strip() or shutil.which("ssh")
        if not ssh:
            log.warning("ssh executable not found; dashboard is local-only (install openssh-client)")
            return
        command = [
            ssh,
            "-T",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ServerAliveInterval=60",
            "-o", "ServerAliveCountMax=3",
            "-R", f"80:127.0.0.1:{self.port}",
            "nokey@localhost.run",
        ]
        try:
            self.tunnel = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self._tunnel_task = asyncio.create_task(
                self._read_tunnel_output(),
                name="missav-localhost-run-tunnel",
            )
            log.info("localhost.run SSH tunnel started; waiting for public HTTPS URL")
        except Exception:
            log.exception("Could not start localhost.run SSH tunnel")

    async def _announce_url(self, public_url: str) -> None:
        if self._url_reported:
            return
        self._url_reported = True
        separator = "&" if "?" in public_url else "?"
        protected_url = f"{public_url}{separator}token={self.token}"
        log.info("Public dashboard URL is ready")
        try:
            await self.on_public_url(protected_url)
        except Exception:
            log.exception("Could not announce the public dashboard URL")

    async def _read_tunnel_output(self) -> None:
        if self.tunnel is None or self.tunnel.stdout is None:
            return
        pattern = re.compile(r"https://[a-zA-Z0-9.-]+\.localhost\.run\b")
        while True:
            line = await self.tunnel.stdout.readline()
            if not line:
                break
            message = line.decode("utf-8", "replace").strip()
            if message:
                log.info("localhost.run: %s", message[:700])
            match = pattern.search(message)
            if match:
                await self._announce_url(match.group(0))
        code = await self.tunnel.wait()
        if code:
            log.warning("localhost.run SSH tunnel exited with code %s", code)
        elif not self._url_reported:
            log.warning("localhost.run SSH tunnel stopped before a public URL was announced")

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(reader.readline(), timeout=5)
            if not request:
                return
            parts = request.decode("latin-1", "replace").strip().split()
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]
            while await reader.readline() not in (b"\r\n", b"\n", b""):
                pass
            parsed = urlsplit(target)
            params = parse_qs(parsed.query)
            supplied = (params.get("token") or [""])[0]
            if method != "GET":
                await self._respond(writer, 405, "text/plain", b"Method not allowed")
            elif not hmac.compare_digest(supplied, self.token):
                await self._respond(writer, 401, "text/plain", b"Unauthorized")
            elif parsed.path == "/":
                await self._respond(writer, 200, "text/html; charset=utf-8", _DASHBOARD_HTML.encode())
            elif parsed.path == "/api/status":
                payload = await asyncio.to_thread(self.status_provider)
                await self._respond(writer, 200, "application/json; charset=utf-8", json.dumps(payload).encode())
            else:
                await self._respond(writer, 404, "text/plain", b"Not found")
        except Exception:
            log.debug("Dashboard request failed", exc_info=True)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    async def _respond(writer: asyncio.StreamWriter, status: int, content_type: str, body: bytes) -> None:
        labels = {200: "OK", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed"}
        headers = (
            f"HTTP/1.1 {status} {labels.get(status, 'Error')}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(headers.encode("ascii") + body)
        await writer.drain()

    async def stop(self) -> None:
        if self.tunnel and self.tunnel.returncode is None:
            self.tunnel.terminate()
            try:
                await asyncio.wait_for(self.tunnel.wait(), timeout=5)
            except TimeoutError:
                self.tunnel.kill()
                await self.tunnel.wait()
        if self._tunnel_task and not self._tunnel_task.done():
            self._tunnel_task.cancel()
            await asyncio.gather(self._tunnel_task, return_exceptions=True)
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
