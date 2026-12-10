#!/usr/bin/env python3
"""Fetch public page HTML and produce a structural inspection report.

This first pass records page HTML and publicly exposed page metadata only.
It does not log in, solve challenges, fetch media segments, or download videos.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "audit-output"
HTML_DIR = OUT / "html"
UA = "MissavSiteAudit/0.1 (+GitHub Actions; public HTML structure inspection)"
TIMEOUT = 25
MAX_BYTES = 8 * 1024 * 1024

def read_targets():
    return json.loads((ROOT / "sites.json").read_text(encoding="utf-8"))

def fetch_one(target):
    url = target["url"]
    name = target["name"]
    req = Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
    })
    started = time.time()
    record = {"name": name, "requested_url": url, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        with urlopen(req, timeout=TIMEOUT) as response:
            body = response.read(MAX_BYTES + 1)
            truncated = len(body) > MAX_BYTES
            body = body[:MAX_BYTES]
            content_type = response.headers.get("Content-Type", "")
            charset = response.headers.get_content_charset() or "utf-8"
            html = body.decode(charset, errors="replace")
            status = response.status
            final_url = response.geturl()
            headers = {k: v for k, v in response.headers.items()
                       if k.lower() in {"content-type", "content-length", "server", "location", "cache-control"}}
        filename = f"{name}.html"
        (HTML_DIR / filename).write_text(html, encoding="utf-8")
        record.update({
            "status": status, "final_url": final_url, "content_type": content_type,
            "response_headers": headers, "html_file": f"html/{filename}",
            "html_bytes": len(body), "html_sha256": hashlib.sha256(body).hexdigest(),
            "truncated": truncated, "elapsed_seconds": round(time.time() - started, 2),
            "analysis": analyse_html(html, final_url),
        })
    except HTTPError as e:
        record.update({"status": e.code, "error": str(e), "elapsed_seconds": round(time.time() - started, 2)})
        try:
            payload = e.read(MAX_BYTES).decode("utf-8", errors="replace")
            (HTML_DIR / f"{name}-error.html").write_text(payload, encoding="utf-8")
            record["html_file"] = f"html/{name}-error.html"
        except Exception:
            pass
    except (URLError, TimeoutError, Exception) as e:
        record.update({"error": f"{type(e).__name__}: {e}", "elapsed_seconds": round(time.time() - started, 2)})
    return record

def analyse_html(html, base_url):
    from html.parser import HTMLParser

    class Inspector(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.title = False
            self.title_text = []
            self.forms = []
            self.links = []
            self.videos = []
            self.iframes = []
            self.scripts = []
            self.inputs = []
            self.meta = []
            self.current_form = None
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "title":
                self.title = True
            elif tag == "form":
                self.current_form = {"action": urljoin(base_url, a.get("action", "")),
                                     "method": a.get("method", "get").lower(), "inputs": []}
                self.forms.append(self.current_form)
            elif tag == "input":
                item = {k: a.get(k) for k in ("type", "name", "placeholder", "value", "id") if a.get(k) is not None}
                self.inputs.append(item)
                if self.current_form is not None:
                    self.current_form["inputs"].append(item)
            elif tag == "a" and a.get("href"):
                self.links.append({"text": "", "href": urljoin(base_url, a["href"]), "class": a.get("class", "")})
            elif tag == "video":
                self.videos.append({k: a.get(k) for k in ("src", "poster", "controls", "data-src") if a.get(k) is not None})
            elif tag == "source":
                self.videos.append({k: a.get(k) for k in ("src", "type", "data-src") if a.get(k) is not None})
            elif tag == "iframe" and a.get("src"):
                self.iframes.append(urljoin(base_url, a["src"]))
            elif tag == "script" and a.get("src"):
                self.scripts.append(urljoin(base_url, a["src"]))
            elif tag == "meta":
                self.meta.append({k: a.get(k) for k in ("name", "property", "content") if a.get(k) is not None})
        def handle_data(self, data):
            if self.title:
                self.title_text.append(data.strip())
        def handle_endtag(self, tag):
            if tag == "title":
                self.title = False
            elif tag == "form":
                self.current_form = None

    p = Inspector()
    p.feed(html)
    # Preserve only a useful sample while retaining totals.
    links = p.links
    parsed = urlparse(base_url)
    internal = [x for x in links if urlparse(x["href"]).netloc == parsed.netloc]
    external = [x for x in links if x not in internal]
    media_pattern = re.compile(r"""https?://[^\s"'<>\\]+?\.(?:m3u8|mp4|mpd|m4v)(?:\?[^\s"'<>\\]*)?""", re.I)
    media_urls = sorted(set(media_pattern.findall(html)))
    return {
        "title": " ".join(x for x in p.title_text if x),
        "forms": p.forms[:30],
        "inputs": p.inputs[:80],
        "link_count": len(links),
        "internal_link_count": len(internal),
        "internal_links_sample": internal[:100],
        "external_links_sample": external[:30],
        "video_and_source_tags": p.videos[:60],
        "iframe_urls": p.iframes[:40],
        "script_urls": p.scripts[:60],
        "meta_tags": p.meta[:80],
        "literal_media_url_candidates": media_urls[:100],
        "notes": [
            "A missing media URL in static HTML may mean the player is initialized by JavaScript.",
            "Literal media URL candidates are observations only; signed URLs may expire.",
            "No media URL is requested or downloaded during this audit."
        ]
    }

def main():
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    targets = read_targets()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(fetch_one, targets))
    report = {
        "project": "Missav site structure audit",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target_count": len(targets),
        "results": results,
    }
    (OUT / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps([{"name": r["name"], "status": r.get("status"), "error": r.get("error")} for r in results], indent=2))

if __name__ == "__main__":
    main()
