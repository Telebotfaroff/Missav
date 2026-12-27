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
<meta name="theme-color" content="#090d18"><title>MISSAV · Operations</title>
<style>
:root{color-scheme:dark;--bg:#090d18;--panel:#101827;--panel2:#131f31;--line:#233249;--text:#edf4ff;--muted:#8495ad;--cyan:#59d7e8;--blue:#6d8cff;--green:#45d6a0;--red:#ff7185;--amber:#f4bd63;--radius:18px;font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(900px 500px at 75% -10%,#1a2a48 0%,transparent 65%),var(--bg);color:var(--text);min-height:100vh}button,input{font:inherit}button{cursor:pointer}.app{display:grid;grid-template-columns:238px minmax(0,1fr);min-height:100vh}.sidebar{border-right:1px solid var(--line);background:#0b1220d9;padding:25px 16px;display:flex;flex-direction:column;gap:26px;position:sticky;top:0;height:100vh}.brand{display:flex;align-items:center;gap:12px;padding:0 8px}.brand-mark{width:39px;height:39px;border-radius:13px;background:linear-gradient(145deg,var(--cyan),#5278f6);display:grid;place-items:center;color:#06111c;font-weight:900;font-size:18px;box-shadow:0 8px 24px #59d7e833}.brand strong{display:block;letter-spacing:.12em;font-size:14px}.brand small{color:var(--muted);font-size:10px;letter-spacing:.16em}.nav-label{font-size:10px;color:#65758e;letter-spacing:.16em;padding:0 12px;margin-bottom:8px}.nav{display:grid;gap:6px}.nav a{color:#9aabc2;text-decoration:none;padding:11px 12px;border-radius:11px;font-size:13px;display:flex;gap:12px;align-items:center}.nav a.active,.nav a:hover{background:#1a2940;color:#eaf7ff}.nav-icon{width:19px;text-align:center;color:var(--cyan);font-size:15px}.side-foot{margin-top:auto;border:1px solid var(--line);background:#101a2a;border-radius:14px;padding:13px}.live-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--green);box-shadow:0 0 0 4px #45d6a018;margin-right:8px}.side-foot small{color:var(--muted);font-size:11px}.main{min-width:0;padding:30px clamp(16px,3vw,42px) 42px;max-width:1600px;width:100%;margin:0 auto}.topbar{display:flex;justify-content:space-between;align-items:center;gap:18px;margin-bottom:26px}.eyebrow{color:var(--cyan);font-size:10px;letter-spacing:.18em;text-transform:uppercase;font-weight:800}.topbar h1{font-size:clamp(23px,3vw,32px);margin:6px 0 5px;letter-spacing:-.04em}.sub{color:var(--muted);font-size:12px}.top-actions{display:flex;align-items:center;gap:9px}.pill{border:1px solid var(--line);background:#101a2a;border-radius:999px;padding:8px 12px;color:#a9bad0;font-size:11px;white-space:nowrap}.pill strong{color:var(--green);font-weight:700}.icon-btn,.btn{border:1px solid var(--line);background:#17243a;color:#eaf4ff;border-radius:11px;padding:10px 14px;font-size:12px;transition:.18s}.btn.primary{background:linear-gradient(120deg,#3b94ad,#526fe0);border-color:transparent;color:white;font-weight:750}.btn.danger{color:#ff9cab;background:#351d2a;border-color:#623040}.btn:hover,.icon-btn:hover{filter:brightness(1.18);transform:translateY(-1px)}button:disabled{opacity:.5;cursor:wait;transform:none}.stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:22px 0}.stat{background:linear-gradient(145deg,#142137,#101827 75%);border:1px solid var(--line);border-radius:16px;padding:16px;position:relative;overflow:hidden}.stat:after{content:"";position:absolute;width:80px;height:80px;border-radius:50%;background:#59d7e80a;right:-28px;top:-30px}.stat-top{display:flex;justify-content:space-between;color:var(--muted);font-size:11px}.stat-num{font-size:29px;font-weight:800;letter-spacing:-.05em;margin:12px 0 3px;font-variant-numeric:tabular-nums}.stat-foot{font-size:10px;color:#71839c}.stat.queue .stat-num{color:var(--amber)}.stat.running .stat-num{color:var(--cyan)}.stat.done .stat-num{color:var(--green)}.stat.failed .stat-num{color:var(--red)}.layout{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(280px,.75fr);gap:14px;align-items:start}.panel{background:linear-gradient(145deg,#121d2e,#0f1725);border:1px solid var(--line);border-radius:var(--radius);padding:19px;min-width:0;box-shadow:0 12px 36px #00000012}.panel-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:16px}.panel h2{font-size:15px;margin:0 0 5px;letter-spacing:-.02em}.panel-desc{color:var(--muted);font-size:11px}.section-tag{font-size:10px;color:var(--cyan);border:1px solid #285263;background:#102b37;padding:5px 8px;border-radius:7px;white-space:nowrap}.submit-box{border:1px solid #2b4560;background:#0b1422;border-radius:14px;padding:7px;display:flex;gap:8px}.submit-box input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:var(--text);padding:11px;font-size:13px}.submit-box input::placeholder{color:#63748c}.submit-help{display:flex;justify-content:space-between;gap:10px;color:#73859e;font-size:10px;margin:10px 2px 0}.result-area{margin-top:14px;max-height:330px;overflow:auto}.result{padding:13px;border:1px solid var(--line);border-radius:12px;background:#111d2c;margin-top:9px}.result strong{font-size:12px}.result small{display:block;color:var(--muted);font-size:10px;overflow-wrap:anywhere;margin:7px 0}.quality-actions{display:flex;flex-wrap:wrap;gap:7px;margin-top:10px}.quality-actions button,.result button{font-size:11px}.empty{color:var(--muted);font-size:12px;padding:18px;text-align:center;border:1px dashed #2a3b53;border-radius:12px}.control-card{display:flex;justify-content:space-between;align-items:center;gap:12px;background:#0d1827;border:1px solid var(--line);border-radius:13px;padding:14px}.control-state{display:flex;align-items:center;gap:10px}.state-orb{width:34px;height:34px;border-radius:11px;background:#12382f;color:var(--green);display:grid;place-items:center}.state-orb.paused{background:#3a2d1a;color:var(--amber)}.control-state strong{display:block;font-size:12px}.control-state small{color:var(--muted);font-size:10px}.activity{margin-top:12px;padding:13px;border-radius:12px;background:#0a1320;border:1px solid #1d2b40;min-height:100px;white-space:pre-wrap;overflow-wrap:anywhere;font:11px/1.6 ui-monospace,SFMono-Regular,monospace;color:#b8c9dc}.activity-label{font-size:10px;color:#6f839e;letter-spacing:.12em;margin-bottom:7px}.queue-panel{margin-top:14px}.queue-toolbar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}.search{flex:1;min-width:180px;background:#0b1422;border:1px solid var(--line);border-radius:10px;padding:10px 12px;color:var(--text);font-size:12px;outline:none}.filter{background:#0b1422;border:1px solid var(--line);color:#9fb0c6;border-radius:10px;padding:9px 10px;font-size:11px}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:660px}th{text-align:left;color:#73859e;font-size:9px;letter-spacing:.12em;text-transform:uppercase;padding:10px;border-bottom:1px solid var(--line)}td{padding:12px 10px;border-bottom:1px solid #1d2a3d;font-size:11px;color:#bdcce0}tbody tr:hover{background:#16233755}.job-id{color:#7186a2;font-variant-numeric:tabular-nums}.source{max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#dce8f6}.status{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:5px 8px;font-size:9px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;background:#1b293b;color:#9db0c9}.status.running{background:#103440;color:#72dcec}.status.queued{background:#382d1a;color:#f4c777}.status.completed{background:#12372e;color:#69dfb2}.status.failed{background:#3b202b;color:#ff91a4}.status.cancelled{background:#252b36;color:#9aa8ba}.row-actions{white-space:nowrap}.row-actions button{padding:6px 9px;font-size:10px;border-radius:8px}.footerline{display:flex;justify-content:space-between;gap:12px;margin-top:13px;color:#6e8098;font-size:10px}.toast{position:fixed;right:22px;bottom:22px;z-index:9;background:#15243a;border:1px solid #344b68;border-radius:12px;padding:12px 16px;max-width:min(380px,calc(100vw - 32px));font-size:12px;box-shadow:0 15px 40px #0008;opacity:0;transform:translateY(10px);pointer-events:none;transition:.2s}.toast.show{opacity:1;transform:translateY(0)}.settings-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px}.settings-grid label{display:grid;gap:7px;color:#9fb0c6;font-size:11px}.settings-grid input,.settings-grid select{width:100%;min-width:0;background:#0b1422;border:1px solid var(--line);border-radius:10px;padding:11px;color:var(--text);font:inherit}.settings-grid .checkline{display:flex;align-items:center;gap:9px}.settings-grid .checkline input{width:auto}.settings-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:15px}.watch-row{display:flex;justify-content:space-between;gap:12px;align-items:center;padding:12px;border:1px solid var(--line);border-radius:11px;margin-top:8px;background:#0c1726}.watch-row small{display:block;color:var(--muted);overflow-wrap:anywhere;margin-top:4px}.watch-row button{flex-shrink:0}@media(max-width:700px){.settings-grid{grid-template-columns:1fr}.settings-actions>*{max-width:100%}.watch-row{align-items:flex-start}}
@media(max-width:1100px){.stats{grid-template-columns:repeat(3,minmax(0,1fr))}.layout{grid-template-columns:1fr}.side-foot{display:none}}
@media(max-width:700px){.app{display:block}.sidebar{position:static;height:auto;padding:12px 14px;border-right:0;border-bottom:1px solid var(--line);display:flex;flex-direction:row;align-items:center;justify-content:space-between}.brand{padding:0}.brand-mark{width:34px;height:34px}.nav-label,.nav,.side-foot{display:none}.main{padding:20px 13px 30px}.topbar{align-items:flex-start;margin-bottom:18px}.top-actions{flex-direction:column;align-items:flex-end}.pill{font-size:9px;padding:7px 9px}.icon-btn{padding:8px 10px}.stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:15px 0}.stat{padding:13px}.stat-num{font-size:25px}.stat:last-child{grid-column:span 2}.panel{padding:15px;border-radius:15px}.submit-box{flex-wrap:wrap}.submit-box input{flex-basis:100%;padding:10px}.submit-box .btn{width:100%}.submit-help{font-size:9px}.queue-toolbar{display:grid;grid-template-columns:1fr 1fr}.search{grid-column:span 2;min-width:0}.footerline{font-size:9px}.panel-head{margin-bottom:12px}}

/* App-style navigation and focused page layouts */
.app{height:100vh;min-height:0;overflow:hidden;grid-template-columns:238px minmax(0,1fr)}
.sidebar{position:relative;top:auto;height:100vh;min-height:0;overflow-y:auto}
.main{height:100vh;min-height:0;overflow-y:auto;overscroll-behavior:contain}
.main>.queue-panel{display:none}
.app[data-page="overview"] .main>.queue-panel{display:none}
.app[data-page="submit"] .main>.layout{display:block}
.app[data-page="submit"] .main>.layout #activity-panel{display:none}
.app[data-page="queue"] .main>.queue-panel#queue,
.app[data-page="upload-settings"] .main>.queue-panel#upload-settings,
.app[data-page="automation"] .main>.queue-panel#automation,
.app[data-page="watch-sources"] .main>.queue-panel#watch-sources,
.app[data-page="bot-settings"] .main>.queue-panel#bot-settings,
.app[data-page="diagnostics"] .main>.queue-panel#diagnostics{display:block}
.app:not([data-page="overview"]) .main>.topbar,
.app:not([data-page="overview"]) .main>#counts,
.app:not([data-page="overview"]) .main>.layout{display:none}
.nav a{cursor:pointer}
.brand{justify-content:space-between}
.nav-toggle{border:1px solid var(--line);background:#142238;color:var(--text);border-radius:9px;width:34px;height:34px;flex:0 0 34px}
.app.sidebar-collapsed{grid-template-columns:76px minmax(0,1fr)}
.sidebar-collapsed .sidebar{padding-inline:12px}
.sidebar-collapsed .brand>div:nth-child(2),.sidebar-collapsed .nav-label,.sidebar-collapsed .side-foot{display:none}
.sidebar-collapsed .nav a{justify-content:center;font-size:0;padding:12px 6px}
.sidebar-collapsed .nav-icon{font-size:17px}
.page-heading{margin-bottom:20px}
@media(max-width:700px){
 .app{display:block;height:100dvh;overflow:hidden}
 .sidebar{position:fixed;left:0;top:0;bottom:0;width:min(290px,84vw);height:100dvh;z-index:20;transform:translateX(-105%);transition:transform .22s ease;background:#0b1220;box-shadow:18px 0 50px #0008;padding:18px 15px;display:flex;flex-direction:column;align-items:stretch;justify-content:flex-start;border-right:1px solid var(--line);border-bottom:0}
 .sidebar.open{transform:translateX(0)}
 .sidebar .nav-label{display:block}.sidebar .nav{display:grid}.sidebar .side-foot{display:block;margin-top:auto}
 .sidebar .brand{justify-content:space-between}.sidebar .brand>div:nth-child(2){display:block}
 .main{height:100dvh;overflow-y:auto;padding:16px 12px 26px}
 .nav-toggle{display:inline-grid;place-items:center}
 .app.sidebar-collapsed{grid-template-columns:1fr}
 .sidebar-collapsed .sidebar{padding:18px 15px}
}
.app[data-page="submit"] .main>.layout{display:grid}
</style>
</head>
<body>
<div class="app">
<aside class="sidebar">
 <div class="brand"><div style="display:flex;align-items:center;gap:12px"><div class="brand-mark">M</div><div><strong>MISSAV</strong><small>OPS CONTROL</small></div></div></div>
 <div><div class="nav-label">WORKSPACE</div><nav class="nav"><a class="active" data-page="overview" href="#overview"><span class="nav-icon">◈</span>Overview</a><a data-page="submit" href="#submit"><span class="nav-icon">＋</span>New task</a><a data-page="queue" href="#queue"><span class="nav-icon">▤</span>Queue manager</a><a data-page="upload-settings" href="#upload-settings"><span class="nav-icon">⇧</span>Upload center</a><a data-page="automation" href="#automation"><span class="nav-icon">⌁</span>Automation</a><a data-page="watch-sources" href="#watch-sources"><span class="nav-icon">◉</span>Watch sources</a><a data-page="bot-settings" href="#bot-settings"><span class="nav-icon">⚙</span>Bot settings</a><a data-page="diagnostics" href="#diagnostics"><span class="nav-icon">▥</span>Diagnostics</a></nav></div>
 <div class="side-foot"><div><span class="live-dot"></span><small>Dashboard service online</small></div><small id="side-updated">Waiting for status…</small></div>
</aside>
<main class="main" id="overview">
 <header class="topbar"><div style="display:flex;align-items:center;gap:12px"><button class="nav-toggle" id="nav-toggle" type="button" aria-label="Toggle navigation" onclick="toggleSidebar()">☰</button><div><div class="eyebrow">OPERATIONS / OVERVIEW</div><h1>Control center</h1><div class="sub" id="updated">Connecting to your bot…</div></div></div><div class="top-actions"><div class="pill"><span class="live-dot"></span><strong id="connection">CONNECTING</strong></div><button class="icon-btn" type="button" onclick="refresh()">↻ Refresh</button></div></header>
 <section class="stats" id="counts">
  <div class="stat queue"><div class="stat-top"><span>Queued</span><span>◷</span></div><div class="stat-num">—</div><div class="stat-foot">Waiting for worker</div></div>
  <div class="stat running"><div class="stat-top"><span>Running</span><span>↗</span></div><div class="stat-num">—</div><div class="stat-foot">Active jobs</div></div>
  <div class="stat done"><div class="stat-top"><span>Completed</span><span>✓</span></div><div class="stat-num">—</div><div class="stat-foot">Successful jobs</div></div>
  <div class="stat failed"><div class="stat-top"><span>Failed</span><span>!</span></div><div class="stat-num">—</div><div class="stat-foot">Need attention</div></div>
  <div class="stat"><div class="stat-top"><span>Cancelled</span><span>⊘</span></div><div class="stat-num">—</div><div class="stat-foot">Stopped jobs</div></div>
 </section>
 <div class="layout">
  <section class="panel" id="submit"><div class="panel-head"><div><h2>New task</h2><div class="panel-desc">Search a title, paste a supported URL, or run a dashboard command.</div></div><span class="section-tag">INPUT CENTER</span></div>
   <form id="submit-form"><div class="submit-box"><input id="submit-input" autocomplete="off" placeholder="Paste a video URL, listing URL, search phrase, or /command" maxlength="2000"><button class="btn primary" id="submit-button" type="submit">＋ Submit task</button></div></form>
   <div class="submit-help"><span>Video URLs reveal available qualities before queueing.</span><span id="submit-hint">Ready</span></div><div class="result-area" id="submit-results"><div class="empty">Your search results and quality choices will appear here.</div></div>
  </section>
  <section class="panel" id="activity-panel"><div class="panel-head"><div><h2>Queue controls</h2><div class="panel-desc">Manage the shared Telegram and dashboard queue.</div></div><span class="section-tag">LIVE CONTROL</span></div>
   <div class="control-card"><div class="control-state"><div class="state-orb" id="state-orb">▶</div><div><strong id="control">Loading queue state…</strong><small id="control-sub">Global processing state</small></div></div><button class="btn" id="global-toggle" type="button" onclick="toggleGlobal()">Pause all</button></div>
   <div class="activity-label" style="margin-top:18px">CURRENT ACTIVITY</div><pre class="activity" id="activity">Waiting for activity…</pre>
   <div class="footerline"><span>Shared queue · Telegram compatible</span><span id="activity-state">Monitoring</span></div>
  </section>
 </div>
 <section class="panel queue-panel" id="queue"><div class="panel-head"><div><h2>Queue manager</h2><div class="panel-desc">Recent jobs, status, and quick actions.</div></div><span class="section-tag">LATEST 50 JOBS</span></div>
  <div class="queue-toolbar"><input class="search" id="job-search" placeholder="Search jobs by title, URL, or ID…"><select class="filter" id="job-filter"><option value="active" selected>Active jobs</option><option value="history">History</option><option value="all">All statuses</option><option value="queued">Queued</option><option value="running">Running</option><option value="completed">Completed</option><option value="failed">Failed</option><option value="cancelled">Cancelled</option></select><button class="btn" type="button" onclick="refresh()">↻ Update queue</button></div>
  <div class="table-wrap"><table><thead><tr><th>Task</th><th>Status</th><th>Source</th><th>Last update</th><th>Action</th></tr></thead><tbody id="jobs"><tr><td colspan="5" class="empty">Loading jobs…</td></tr></tbody></table></div>
  <div class="footerline"><span id="job-total">Showing recent jobs</span><span>Auto-refresh every 3 seconds</span></div>
 </section>
 <section class="panel queue-panel" id="upload-settings"><div class="panel-head"><div><h2>Upload & delivery center</h2><div class="panel-desc">Manage the same delivery settings used by Telegram commands.</div></div><span class="section-tag">DELIVERY</span></div>
  <div class="settings-grid"><label>Default destination<select id="upload-destination" class="filter"><option value="telegram">Telegram</option><option value="filenext">FileNext</option><option value="both">Both</option></select></label>
   <label>Telegram video channel<input id="telegram-channel" class="search" placeholder="-100… or @channelname"></label><label>FileNext link channel<input id="filenext-channel" class="search" placeholder="-100… or @channelname"></label>
   <label>FileNext API key<input id="filenext-key" class="search" type="password" autocomplete="new-password" placeholder="Leave blank to keep current key"></label>
   <label class="checkline"><input id="clear-filenext-key" type="checkbox"> Clear saved FileNext key (environment fallback remains)</label><label class="checkline"><input id="progress-notifications" type="checkbox"> Progress notifications enabled</label></div>
  <div class="settings-actions"><button class="btn primary" type="button" onclick="saveUpload()">Save delivery settings</button><span class="panel-desc">API key is never returned to the browser.</span></div>
 </section>
 <section class="panel queue-panel" id="automation"><div class="panel-head"><div><h2>Automation & model runs</h2><div class="panel-desc">Control scheduled watch scanning and random-model workflows.</div></div><span class="section-tag">AUTOMATION</span></div>
  <div class="control-card"><div class="control-state"><div class="state-orb" id="auto-orb">◉</div><div><strong id="auto-state">Loading…</strong><small>Saved listing pages use the existing 15-minute scan schedule.</small></div></div><button class="btn" id="auto-toggle" type="button" onclick="toggleAuto()">Enable scanning</button></div>
  <div class="settings-actions"><label>Random model site<select id="model-site" class="filter"><option value="neporn">Neporn</option><option value="1porn">1PORN</option></select></label><button class="btn primary" type="button" onclick="startModel()">Start random-model run</button><button class="btn danger" type="button" onclick="stopModel()">Stop after current model</button><span id="model-state" class="panel-desc">No run status yet.</span></div>
 </section>
 <section class="panel queue-panel" id="watch-sources"><div class="panel-head"><div><h2>Watch sources</h2><div class="panel-desc">Add and remove Neporn or 1PORN listing pages monitored by automation.</div></div><span class="section-tag">SAVED SOURCES</span></div>
  <form class="submit-box" id="watch-form"><input id="watch-url" placeholder="https://neporn.com/… or https://1porn.tv/…" autocomplete="url"><button class="btn primary" type="submit">Add source</button></form><div id="watch-list" class="result-area"><div class="empty">Loading saved sources…</div></div>
 </section>
 <section class="panel queue-panel" id="bot-settings"><div class="panel-head"><div><h2>Bot settings & access</h2><div class="panel-desc">Review active bot configuration. Owner IDs are sourced from OWNER_IDS at startup.</div></div><span class="section-tag">ACCESS</span></div>
  <div class="settings-grid"><label>Default search site<select id="search-site" class="filter"><option value="both">All enabled sites</option><option value="neporn">Neporn</option><option value="1porn">1PORN</option></select></label><div><div class="panel-desc">Configured owners</div><div id="owner-list" class="activity">Loading…</div></div><div><div class="panel-desc">Backup system</div><div id="backup-state" class="activity">Loading…</div></div></div>
  <div class="settings-actions"><button class="btn primary" type="button" onclick="saveSite()">Save search preference</button><button class="btn" type="button" onclick="createBackup()">Create backup now</button><button class="btn danger" type="button" onclick="cancelAll()">Cancel all jobs & stop automation</button><span class="panel-desc">Admin IDs are read-only; update OWNER_IDS in deployment secrets and restart.</span></div>
 </section>
 <section class="panel queue-panel" id="diagnostics"><div class="panel-head"><div><h2>Runtime diagnostics</h2><div class="panel-desc">Live process memory and download-volume storage information.</div></div><span class="section-tag">HEALTH</span></div>
  <div class="settings-grid"><div><div class="panel-desc">Process memory</div><div id="memory-state" class="activity">Waiting…</div></div><div><div class="panel-desc">Download storage</div><div id="disk-state" class="activity">Waiting…</div></div><div><div class="panel-desc">Runtime</div><div id="runtime-state" class="activity">Connected dashboard</div></div></div>
 </section>
</main>
</div><div class="toast" id="toast" role="status" aria-live="polite"></div>
<script>
const token=new URLSearchParams(location.search).get("token");let paused=false,lastJobs=[];let toastTimer;
function setPage(page){const app=document.querySelector(".app");const valid=["overview","submit","queue","upload-settings","automation","watch-sources","bot-settings","diagnostics"];if(!valid.includes(page))page="overview";app.dataset.page=page;document.querySelectorAll(".nav a").forEach(a=>a.classList.toggle("active",a.dataset.page===page));const heading=document.querySelector(".eyebrow");const title=document.querySelector(".topbar h1");const names={overview:"Overview",submit:"New task",queue:"Queue manager","upload-settings":"Upload center",automation:"Automation","watch-sources":"Watch sources","bot-settings":"Bot settings",diagnostics:"Diagnostics"};if(heading)heading.textContent="OPERATIONS / "+names[page].toUpperCase();if(title)title.textContent=names[page];if(innerWidth<=700)document.querySelector(".sidebar").classList.remove("open");}
function toggleSidebar(){if(innerWidth<=700)document.querySelector(".sidebar").classList.toggle("open");else document.querySelector(".app").classList.toggle("sidebar-collapsed");}
document.querySelectorAll(".nav a").forEach(a=>a.addEventListener("click",e=>{e.preventDefault();setPage(a.dataset.page);}));
setPage("overview");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function notify(message){const t=document.getElementById("toast");t.textContent=message;t.classList.add("show");clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.classList.remove("show"),2800)}
async function action(path){const r=await fetch(path+"?token="+encodeURIComponent(token||""),{method:"POST",cache:"no-store"});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||"Action failed");notify(d.message||"Action completed");await refresh()}
async function jobAction(id,verb){try{await action("/api/jobs/"+id+"/"+verb)}catch(e){notify(e.message)}}
async function toggleGlobal(){try{await action(paused?"/api/control/resume":"/api/control/pause")}catch(e){notify(e.message)}}
async function apiPost(path,payload={}){const r=await fetch(path+"?token="+encodeURIComponent(token||""),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload),cache:"no-store"});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||"Request failed");return d}
function showResult(d){const root=document.getElementById("submit-results");if(d.type==="results"){root.innerHTML='<div class="panel-desc">'+esc(d.message)+'</div>'+(d.videos||[]).map(v=>'<div class="result"><strong>'+esc(v.site.toUpperCase()+' · '+v.title)+'</strong><small>'+esc(v.url)+'</small><button class="btn" type="button" onclick="loadQualities(\''+esc(v.token)+'\')">View qualities →</button></div>').join("")||'<div class="empty">No matching videos found.</div>';return}if(d.type==="qualities"){root.innerHTML='<div class="panel-desc">Choose a quality for <strong>'+esc(d.title)+'</strong> · '+esc(d.site)+'</div><div class="quality-actions">'+(d.qualities||[]).map(q=>'<button class="btn" type="button" onclick="chooseQuality(\''+esc(d.token)+'\','+Number(q.index)+')">'+esc(q.label)+(q.size?' · '+esc(q.size):'')+'</button>').join("")+'</div>';return}root.innerHTML='<div class="result">'+esc(d.message||"Submitted.")+'</div>'}
async function loadQualities(key){const root=document.getElementById("submit-results");root.innerHTML='<div class="empty">Loading available qualities…</div>';try{showResult(await apiPost("/api/video/"+key))}catch(e){root.innerHTML='<div class="empty">'+esc(e.message)+'</div>'}}
async function chooseQuality(key,index){const root=document.getElementById("submit-results");root.innerHTML='<div class="empty">Adding to the shared queue…</div>';try{showResult(await apiPost("/api/quality/"+key+"/"+index));notify("Added to shared queue");await refresh()}catch(e){root.innerHTML='<div class="empty">'+esc(e.message)+'</div>'}}
document.getElementById("submit-form").addEventListener("submit",async e=>{e.preventDefault();const input=document.getElementById("submit-input"),button=document.getElementById("submit-button"),hint=document.getElementById("submit-hint"),root=document.getElementById("submit-results"),value=input.value.trim();if(!value)return;button.disabled=true;hint.textContent="Processing…";root.innerHTML='<div class="empty">Working on your request…</div>';try{showResult(await apiPost("/api/submit",{text:value}));hint.textContent="Request processed"}catch(err){root.innerHTML='<div class="empty">Error: '+esc(err.message)+'</div>';hint.textContent="Request failed"}finally{button.disabled=false}});
function renderJobs(){const query=document.getElementById("job-search").value.toLowerCase(),filter=document.getElementById("job-filter").value;const rows=lastJobs.filter(j=>((filter==="active"?(j.status==="queued"||j.status==="running"):filter==="history"?["completed","failed","cancelled"].includes(j.status):filter==="all"||j.status===filter))&&(!query||String(j.id).includes(query)||(j.source||"").toLowerCase().includes(query)));document.getElementById("job-total").textContent=(filter==="active"?"Active jobs":filter==="history"?"History":"Filtered jobs")+": showing "+rows.length+" of "+lastJobs.length+" loaded";document.getElementById("jobs").innerHTML=rows.map(j=>{const status=String(j.status||"unknown").toLowerCase(),act=(status==="queued"||status==="running")?'<button class="btn danger" type="button" onclick="jobAction('+Number(j.id)+',\'cancel\')">Stop</button>':status==="failed"?'<button class="btn" type="button" onclick="jobAction('+Number(j.id)+',\'retry\')">Retry</button>':'—';return '<tr><td class="job-id">#'+esc(j.id)+'</td><td><span class="status '+esc(status)+'">'+esc(status)+'</span></td><td class="source" title="'+esc(j.source)+'">'+esc(j.source)+'</td><td>'+esc(j.updated_at)+'</td><td class="row-actions">'+act+'</td></tr>'}).join("")||'<tr><td colspan="5"><div class="empty">No jobs match this filter.</div></td></tr>'}
document.getElementById("job-search").addEventListener("input",renderJobs);document.getElementById("job-filter").addEventListener("change",renderJobs);
async function refresh(){try{const r=await fetch("/api/status?token="+encodeURIComponent(token||""),{cache:"no-store"});if(!r.ok)throw new Error("Dashboard authentication failed");const d=await r.json();const now=new Date().toLocaleTimeString();document.getElementById("updated").textContent="Live bot status · Updated "+now;document.getElementById("side-updated").textContent="Last sync "+now;document.getElementById("connection").textContent="CONNECTED";const counts=d.counts||{},keys=["Queued","Running","Completed","Failed","Cancelled"],classes=["queue","running","done","failed",""];document.getElementById("counts").innerHTML=keys.map((k,i)=>'<div class="stat '+classes[i]+'"><div class="stat-top"><span>'+k+'</span><span>'+["◷","↗","✓","!","⊘"][i]+'</span></div><div class="stat-num">'+esc(counts[k]??0)+'</div><div class="stat-foot">'+["Waiting for worker","Active jobs","Successful jobs","Need attention","Stopped jobs"][i]+'</div></div>').join("");paused=!!d.paused;document.getElementById("control").textContent=paused?"Queue is paused":"Queue is running";document.getElementById("control-sub").textContent=paused?"New jobs will wait until resumed":"Workers can process queued jobs";document.getElementById("state-orb").textContent=paused?"Ⅱ":"▶";document.getElementById("state-orb").classList.toggle("paused",paused);document.getElementById("global-toggle").textContent=paused?"Resume all":"Pause all";document.getElementById("activity").textContent=d.activity||"No active transfer";document.getElementById("activity-state").textContent=paused?"Paused":"Monitoring";lastJobs=d.jobs||[];renderJobs()}catch(e){document.getElementById("updated").textContent=e.message;document.getElementById("connection").textContent="OFFLINE"}}
async function loadControl(){try{const r=await fetch("/api/status?token="+encodeURIComponent(token||""),{cache:"no-store"});if(!r.ok)throw new Error("Status unavailable");const d=await r.json(),c=d.control||{};document.getElementById("upload-destination").value=c.upload_destination||"telegram";if(document.activeElement!==document.getElementById("telegram-channel"))document.getElementById("telegram-channel").value=c.telegram_channel||"";if(document.activeElement!==document.getElementById("filenext-channel"))document.getElementById("filenext-channel").value=c.filenext_channel||"";document.getElementById("progress-notifications").checked=!!c.progress_notifications;document.getElementById("auto-state").textContent=c.automation_enabled?"Automatic scanning is ON":"Automatic scanning is OFF";document.getElementById("auto-toggle").textContent=c.automation_enabled?"Disable scanning":"Enable scanning";document.getElementById("auto-orb").classList.toggle("paused",!c.automation_enabled);document.getElementById("model-state").textContent="Random-model run: "+(c.model_run||"unknown");document.getElementById("search-site").value=c.search_site||"both";document.getElementById("owner-list").textContent=(c.owners||[]).length?(c.owners||[]).join(", "):"No OWNER_IDS configured";document.getElementById("backup-state").textContent=c.backup_enabled?"Telegram backups enabled · "+(c.backup_files||0)+" local backup files":"Telegram backup channel not configured";document.getElementById("memory-state").textContent=Object.entries(c.memory||{}).map(([k,v])=>k+": "+v).join("\n")||"Not available";const disk=c.disk||{};const fmt=n=>{n=Number(n||0);return n>=1073741824?(n/1073741824).toFixed(2)+" GiB":(n/1048576).toFixed(1)+" MiB"};document.getElementById("disk-state").textContent="Used "+fmt(disk.used)+"\nFree "+fmt(disk.free)+"\nTotal "+fmt(disk.total);document.getElementById("runtime-state").textContent="Dashboard URL: "+(c.dashboard_url?"Ready":"Waiting")+"\nFileNext: "+(c.filenext_configured?"Configured":"Not configured");document.getElementById("watch-list").innerHTML=(c.watches||[]).map(w=>'<div class="watch-row"><div><strong>#'+esc(w.id)+' · '+esc(String(w.site).toUpperCase())+'</strong><small>'+esc(w.url)+'<br>Last scan: '+esc(w.last_scanned_at||"Not scanned yet")+'</small></div><button class="btn danger" onclick="removeWatch('+Number(w.id)+')">Remove</button></div>').join("")||'<div class="empty">No saved watch sources.</div>'}catch(e){document.getElementById("runtime-state").textContent=e.message}}
async function saveUpload(){try{const payload={destination:document.getElementById("upload-destination").value,telegram_channel:document.getElementById("telegram-channel").value.trim(),filenext_channel:document.getElementById("filenext-channel").value.trim(),filenext_api_key:document.getElementById("filenext-key").value.trim(),clear_filenext_key:document.getElementById("clear-filenext-key").checked,progress_notifications:document.getElementById("progress-notifications").checked};const d=await apiPost("/api/settings/upload",payload);document.getElementById("filenext-key").value="";document.getElementById("clear-filenext-key").checked=false;notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function saveSite(){try{const d=await apiPost("/api/settings/site",{site:document.getElementById("search-site").value});notify(d.message)}catch(e){notify(e.message)}}
async function toggleAuto(){try{const current=document.getElementById("auto-toggle").textContent.includes("Disable");const d=await apiPost("/api/settings/automation",{enabled:!current});notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function startModel(){try{const d=await apiPost("/api/model/start",{site:document.getElementById("model-site").value});notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function stopModel(){try{const d=await apiPost("/api/model/stop");notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function removeWatch(id){try{const d=await apiPost("/api/watch/"+id+"/remove");notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function createBackup(){try{const d=await apiPost("/api/backup/create");notify(d.message);await loadControl()}catch(e){notify(e.message)}}
async function cancelAll(){if(!confirm("Cancel all queued/running jobs, stop random-model work, and disable automatic scanning?"))return;try{const d=await apiPost("/api/control/cancel-all");notify(d.message);await refresh();await loadControl()}catch(e){notify(e.message)}}
document.getElementById("watch-form").addEventListener("submit",async e=>{e.preventDefault();const input=document.getElementById("watch-url"),url=input.value.trim();if(!url)return;try{const d=await apiPost("/api/watch/add",{url});notify(d.message);input.value="";await loadControl()}catch(err){notify(err.message)}});
refresh();loadControl();setInterval(refresh,3000);setInterval(loadControl,10000);
</script>
</body></html>
"""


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