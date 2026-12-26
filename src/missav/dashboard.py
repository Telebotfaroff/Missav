"""In-process status dashboard exposed through a Cloudflare Quick Tunnel."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import platform
import re
import secrets
import shutil
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)
_PUBLIC_URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com\b")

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
input{width:100%;box-sizing:border-box;background:#0b1020;color:#edf2ff;border:1px solid #34425f;border-radius:10px;padding:13px;font-size:15px}button{background:#263b63;color:#fff;border:1px solid #41577f;border-radius:9px;padding:9px 12px;cursor:pointer;margin:4px 4px 4px 0}button:disabled{opacity:.5;cursor:wait}.result{padding:12px 0;border-bottom:1px solid #26334f}.result small{display:block;color:#94a3b8;overflow-wrap:anywhere}section{background:#151d32;border:1px solid #26334f;border-radius:14px;padding:16px;margin:14px 0}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:10px 8px;border-bottom:1px solid #26334f}
th{color:#94a3b8;font-weight:600}.status{font-weight:700;text-transform:uppercase}
pre{white-space:pre-wrap;overflow-wrap:anywhere;color:#cbd5e1}
@media(max-width:600px){body{padding:14px}td,th{padding:8px 4px;font-size:12px}}
</style>
</head>
<body>
<h1>Missav Control Center</h1><div class="muted" id="updated">Connecting…</div>
<div class="grid" id="counts"></div>
<section><h2>Submit command or link</h2><form id="submit-form"><input id="submit-input" autocomplete="off" placeholder="Search phrase, supported video/listing URL, or /command" maxlength="2000"><p><button id="submit-button" type="submit">Submit</button></p></form><div id="submit-results" role="status" aria-live="polite"></div></section>
<section><h2>Download controls</h2><div id="control" class="muted">Loading…</div><p><button id="global-toggle" type="button" onclick="toggleGlobal()">Pause all downloads</button></p><div id="notice" class="muted" role="status"></div></section>
<section><h2>Current activity</h2><pre id="activity">Waiting for activity…</pre></section>
<section><h2>Recent jobs</h2><div style="overflow-x:auto"><table><thead><tr><th>ID</th><th>Status</th><th>Source</th><th>Updated</th><th>Action</th></tr></thead><tbody id="jobs"></tbody></table></div></section>
<script>
const token=new URLSearchParams(location.search).get("token");
let paused=false;
async function action(path){const r=await fetch(path+"?token="+encodeURIComponent(token||""),{method:"POST",cache:"no-store"});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||"Action failed");document.getElementById("notice").textContent=d.message||"Updated";await refresh()}
async function jobAction(id,verb){try{await action("/api/jobs/"+id+"/"+verb)}catch(e){document.getElementById("notice").textContent=e.message}}
async function toggleGlobal(){try{await action(paused?"/api/control/resume":"/api/control/pause")}catch(e){document.getElementById("notice").textContent=e.message}}
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function apiPost(path,payload={}){const r=await fetch(path+"?token="+encodeURIComponent(token||""),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload),cache:"no-store"});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||"Request failed");return d}
function showResult(d){const root=document.getElementById("submit-results");if(d.type==="results"){root.innerHTML='<p>'+esc(d.message)+'</p>'+(d.videos||[]).map(v=>'<div class="result"><strong>'+esc(v.site.toUpperCase()+' · '+v.title)+'</strong><small>'+esc(v.url)+'</small><button type="button" onclick="loadQualities(\''+esc(v.token)+'\')">Load qualities</button></div>').join("");return}if(d.type==="qualities"){root.innerHTML='<p><strong>'+esc(d.title)+'</strong> · '+esc(d.site)+'</p>'+(d.qualities||[]).map(q=>'<button type="button" onclick="chooseQuality(\''+esc(d.token)+'\','+Number(q.index)+')">'+esc(q.label)+(q.size?' · '+esc(q.size):'')+'</button>').join("");return}root.textContent=d.message||"Submitted."}
async function loadQualities(token){const root=document.getElementById("submit-results");root.textContent="Loading available qualities…";try{showResult(await apiPost("/api/video/"+token))}catch(e){root.textContent=e.message}}
async function chooseQuality(token,index){const root=document.getElementById("submit-results");root.textContent="Adding to the shared queue…";try{showResult(await apiPost("/api/quality/"+token+"/"+index));await refresh()}catch(e){root.textContent=e.message}}
document.getElementById("submit-form").addEventListener("submit",async e=>{e.preventDefault();const input=document.getElementById("submit-input"),button=document.getElementById("submit-button"),root=document.getElementById("submit-results");const value=input.value.trim();if(!value)return;button.disabled=true;root.textContent="Processing…";try{showResult(await apiPost("/api/submit",{text:value}))}catch(err){root.textContent="Error: "+err.message}finally{button.disabled=false}});
async function refresh(){
 try{
  const r=await fetch("/api/status?token="+encodeURIComponent(token||""),{cache:"no-store"});
  if(!r.ok)throw new Error("Dashboard authentication failed");
  const d=await r.json();
  document.getElementById("updated").textContent="Last refreshed "+new Date().toLocaleTimeString();
  document.getElementById("counts").innerHTML=Object.entries(d.counts||{}).map(([k,v])=>'<div class="card"><div class="muted">'+esc(k)+'</div><div class="value">'+esc(v)+'</div></div>').join("");
  document.getElementById("activity").textContent=d.activity||"No active transfer";
  paused=!!d.paused;document.getElementById("control").textContent=paused?"Downloads paused":"Downloads running";document.getElementById("global-toggle").textContent=paused?"Resume all downloads":"Pause all downloads";
  document.getElementById("jobs").innerHTML=(d.jobs||[]).map(j=>{const action=(j.status==="queued"||j.status==="running")?'<button type="button" onclick="jobAction('+Number(j.id)+',&#39;cancel&#39;)">Stop</button>':j.status==="failed"?'<button type="button" onclick="jobAction('+Number(j.id)+',&#39;retry&#39;)">Retry</button>':"";return '<tr><td>#'+esc(j.id)+'</td><td class="status">'+esc(j.status)+'</td><td>'+esc(j.source)+'</td><td>'+esc(j.updated_at)+'</td><td>'+action+'</td></tr>'}).join("")||'<tr><td colspan="5">No jobs yet</td></tr>';
 }catch(e){document.getElementById("updated").textContent=e.message}
}
refresh();setInterval(refresh,3000);
</script>
</body></html>"""


def _resolve_cloudflared() -> str | None:
    """Find cloudflared or download the official Linux binary into the temp cache."""
    configured = os.getenv("CLOUDFLARED_BIN", "").strip()
    if configured:
        # A hosting panel may populate this with the bare command name even
        # when the executable is not installed. Never pass an unresolved name
        # straight to create_subprocess_exec.
        configured_path = shutil.which(configured) if not os.path.isabs(configured) and os.sep not in configured else configured
        if configured_path and os.path.isfile(configured_path) and os.access(configured_path, os.X_OK):
            return configured_path
        log.warning("CLOUDFLARED_BIN=%r is not an executable path; trying automatic installation", configured)
    found = shutil.which("cloudflared")
    if found:
        return found
    if platform.system() != "Linux":
        return None

    asset_by_arch = {
        "x86_64": "cloudflared-linux-amd64",
        "amd64": "cloudflared-linux-amd64",
        "aarch64": "cloudflared-linux-arm64",
        "arm64": "cloudflared-linux-arm64",
        "armv7l": "cloudflared-linux-arm",
    }
    asset = asset_by_arch.get(platform.machine().lower())
    if not asset:
        log.warning("No automatic cloudflared download is available for architecture %s", platform.machine())
        return None

    target = Path(tempfile.gettempdir()) / "missav-bin" / "cloudflared"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file() or target.stat().st_size < 1_000_000:
            url = f"https://github.com/cloudflare/cloudflared/releases/latest/download/{asset}"
            log.info("cloudflared is missing; downloading the official Linux binary")
            request = urllib.request.Request(url, headers={"User-Agent": "Missav-dashboard"})
            with urllib.request.urlopen(request, timeout=45) as response, target.open("wb") as output:
                shutil.copyfileobj(response, output)
        target.chmod(0o755)
        if target.stat().st_size < 1_000_000:
            target.unlink(missing_ok=True)
            raise RuntimeError("Downloaded cloudflared file is unexpectedly small")
        log.info("Using automatically downloaded cloudflared binary: %s", target)
        return str(target)
    except Exception:
        target.unlink(missing_ok=True)
        log.exception("Could not automatically install cloudflared; dashboard will remain local-only")
        return None


class DashboardHost:
    """Serve a token-protected dashboard and expose it through cloudflared."""

    def __init__(self, *, port: int, status_provider, on_public_url, action_provider=None) -> None:
        self.port = port
        self.status_provider = status_provider
        self.on_public_url = on_public_url
        self.action_provider = action_provider
        self.token = os.getenv("DASHBOARD_TOKEN", "").strip() or secrets.token_urlsafe(28)
        self.server: asyncio.AbstractServer | None = None
        self.tunnel: asyncio.subprocess.Process | None = None
        self._tunnel_task: asyncio.Task | None = None
        self._stopping = False

    async def start(self) -> None:
        try:
            self.server = await asyncio.start_server(
                self._handle_client, "127.0.0.1", self.port
            )
        except OSError:
            log.exception(
                "Could not bind dashboard server on 127.0.0.1:%s; bot will continue without dashboard",
                self.port,
            )
            return

        if self.server.sockets:
            self.port = int(self.server.sockets[0].getsockname()[1])
        log.info("Dashboard server listening on 127.0.0.1:%s", self.port)

        binary = await asyncio.to_thread(_resolve_cloudflared)
        if not binary:
            log.warning(
                "cloudflared is unavailable; dashboard is local-only. "
                "Install cloudflared or set CLOUDFLARED_BIN."
            )
            return
        self._tunnel_task = asyncio.create_task(
            self._run_tunnel(binary), name="missav-cloudflare-quick-tunnel"
        )

    async def _announce_url(self, public_url: str) -> None:
        separator = "&" if "?" in public_url else "?"
        protected_url = f"{public_url}{separator}token={self.token}"
        try:
            await self.on_public_url(protected_url)
        except Exception:
            log.exception("Could not announce the Cloudflare dashboard URL")

    async def _run_tunnel(self, binary: str) -> None:
        delay = 5
        while not self._stopping:
            try:
                self.tunnel = await asyncio.create_subprocess_exec(
                    binary, "tunnel", "--no-autoupdate", "--url",
                    f"http://127.0.0.1:{self.port}",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                log.info("Cloudflare Quick Tunnel process started")
                if self.tunnel.stdout is not None:
                    while not self._stopping:
                        line = await self.tunnel.stdout.readline()
                        if not line:
                            break
                        message = line.decode("utf-8", "replace").strip()
                        if message:
                            log.info("cloudflared: %s", message[:700])
                        match = _PUBLIC_URL_RE.search(message)
                        if match:
                            await self._announce_url(match.group(0))
                            delay = 5
                code = await self.tunnel.wait()
                self.tunnel = None
                if not self._stopping:
                    log.warning("Cloudflare Quick Tunnel exited with code %s", code)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.tunnel = None
                log.exception("Could not run Cloudflare Quick Tunnel")

            if not self._stopping:
                log.info("Retrying Cloudflare Quick Tunnel in %s seconds", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request = await asyncio.wait_for(reader.readline(), timeout=5)
            if not request or len(request) > 8192:
                return
            parts = request.decode("latin-1", "replace").strip().split()
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]

            header_bytes = 0
            content_length = 0
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                header_bytes += len(line)
                if header_bytes > 32768:
                    await self._respond(writer, 431, "text/plain", b"Headers too large")
                    return
                if line in (b"\r\n", b"\n", b""):
                    break
                if line.lower().startswith(b"content-length:"):
                    try:
                        content_length = int(line.split(b":", 1)[1].strip())
                    except ValueError:
                        content_length = -1
            if content_length < 0 or content_length > 4096:
                await self._respond(writer, 431, "text/plain", b"Invalid request body size")
                return
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout=5) if content_length else b""
            parsed = urlsplit(target)
            params = parse_qs(parsed.query)
            supplied = (params.get("token") or [""])[0]
            if not hmac.compare_digest(supplied, self.token):
                await self._respond(writer, 401, "text/plain", b"Unauthorized")
            elif method == "GET" and parsed.path == "/":
                await self._respond(
                    writer, 200, "text/html; charset=utf-8", _DASHBOARD_HTML.encode()
                )
            elif method == "GET" and parsed.path == "/api/status":
                payload = await asyncio.to_thread(self.status_provider)
                await self._respond(
                    writer, 200, "application/json; charset=utf-8",
                    json.dumps(payload).encode(),
                )
            elif method == "POST" and parsed.path.startswith("/api/") and self.action_provider is not None:
                try:
                    result = await self.action_provider(parsed.path, body)
                    await self._respond(writer, 200, "application/json; charset=utf-8", json.dumps(result).encode())
                except (ValueError, KeyError) as exc:
                    await self._respond(writer, 400, "application/json; charset=utf-8", json.dumps({"error": str(exc)}).encode())
                except Exception as exc:
                    log.exception("Dashboard action failed: %s", parsed.path)
                    await self._respond(writer, 500, "application/json; charset=utf-8", json.dumps({"error": f"{type(exc).__name__}: {str(exc)[:400]}"}).encode())
            elif method not in {"GET", "POST"}:
                await self._respond(writer, 405, "text/plain", b"Method not allowed")
            else:
                await self._respond(writer, 404, "text/plain", b"Not found")
        except (TimeoutError, asyncio.LimitOverrunError):
            log.debug("Dashboard request timed out or exceeded limits")
        except Exception:
            log.debug("Dashboard request failed", exc_info=True)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                log.debug("Dashboard client disconnected while closing its response")

    @staticmethod
    async def _respond(
        writer: asyncio.StreamWriter, status: int, content_type: str, body: bytes
    ) -> None:
        labels = {
            200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
            405: "Method Not Allowed", 431: "Request Header Fields Too Large",
        }
        headers = (
            f"HTTP/1.1 {status} {labels.get(status, 'Error')}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Referrer-Policy: no-referrer\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(headers.encode("ascii") + body)
        await writer.drain()

    async def stop(self) -> None:
        self._stopping = True
        if self._tunnel_task and not self._tunnel_task.done():
            self._tunnel_task.cancel()
            await asyncio.gather(self._tunnel_task, return_exceptions=True)
        if self.tunnel and self.tunnel.returncode is None:
            self.tunnel.terminate()
            try:
                await asyncio.wait_for(self.tunnel.wait(), timeout=5)
            except TimeoutError:
                self.tunnel.kill()
                await self.tunnel.wait()
        self.tunnel = None
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None