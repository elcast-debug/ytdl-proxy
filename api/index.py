#!/usr/bin/env python3
"""
SyncVR yt-dlp Relay for Vercel + VRChat (PC & Quest)
- Stateless endpoints: /watch?v=ID, /resolve?url=..., /meta?url=...
- Shared slot endpoints (/live, /slot/1..8, /meta/live): uses Upstash/Vercel KV REST API
  when KV_REST_API_URL + KV_REST_API_TOKEN (or UPSTASH_REDIS_REST_URL + UPSTASH_REDIS_REST_TOKEN)
  are set, falling back to /tmp/syncvr_slots.json for single-instance/local testing.
"""

import base64
import json
import os
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yt_dlp

CACHE_TTL_SECONDS = 1800
DEFAULT_SLOTS = {
    "live": "",
    "1": "",
    "2": "",
    "3": "",
    "4": "",
    "5": "",
    "6": "",
    "7": "",
    "8": "",
}

_cache_lock = threading.Lock()
_resolve_cache = {}
_tmp_slots_file = os.path.join(tempfile.gettempdir(), "syncvr_ytdlp_slots.json")


def _get_kv_creds():
    url = os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL") or ""
    token = os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN") or ""
    return url.rstrip("/"), token


def _kv_request(method: str, path: str, body_bytes: bytes = None):
    kv_url, kv_token = _get_kv_creds()
    if not kv_url or not kv_token:
        return None
    req = urllib.request.Request(
        f"{kv_url}{path}",
        data=body_bytes,
        method=method,
        headers={
            "Authorization": f"Bearer {kv_token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_slots() -> dict:
    slots = dict(DEFAULT_SLOTS)
    kv_url, _ = _get_kv_creds()
    if kv_url:
        try:
            res = _kv_request("GET", "/get/syncvr_ytdlp_slots")
            raw = res.get("result") if isinstance(res, dict) else None
            if raw:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict):
                    for k in slots:
                        if k in parsed:
                            slots[k] = str(parsed[k] or "")
                return slots
        except Exception:
            pass

    if os.path.exists(_tmp_slots_file):
        try:
            with open(_tmp_slots_file, "r", encoding="utf-8") as f:
                parsed = json.load(f)
            if isinstance(parsed, dict):
                for k in slots:
                    if k in parsed:
                        slots[k] = str(parsed[k] or "")
        except Exception:
            pass
    return slots


def save_slot(slot_key: str, url: str) -> dict:
    slots = load_slots()
    slots[slot_key] = url

    kv_url, _ = _get_kv_creds()
    if kv_url:
        try:
            payload = json.dumps(["SET", "syncvr_ytdlp_slots", json.dumps(slots)]).encode("utf-8")
            _kv_request("POST", "", payload)
        except Exception:
            pass

    try:
        with open(_tmp_slots_file, "w", encoding="utf-8") as f:
            json.dump(slots, f)
    except Exception:
        pass
    return slots


def _get_cookiefile():
    b64 = os.environ.get("YTDLP_COOKIES_B64", "").strip()
    if not b64:
        return None
    cookie_path = os.path.join(tempfile.gettempdir(), "ytdlp_cookies.txt")
    if not os.path.exists(cookie_path):
        with open(cookie_path, "wb") as f:
            f.write(base64.b64decode(b64))
    return cookie_path


def _detect_js_runtimes() -> dict:
    runtimes = {}
    deno = shutil.which("deno")
    if deno:
        runtimes["deno"] = {"path": deno}

    node = shutil.which("node")
    if not node:
        try:
            import nodejs_wheel  # type: ignore
            candidate = os.path.join(os.path.dirname(nodejs_wheel.__file__), "bin", "node")
            if os.path.isfile(candidate):
                node = candidate
        except Exception:
            pass
    if not node:
        for p in ("/usr/local/bin/node", "/usr/bin/node", "/var/lang/bin/node"):
            if os.path.isfile(p):
                node = p
                break
    if node:
        runtimes["node"] = {"path": node}
    return runtimes


def resolve_video(url: str, max_res: int = 1080) -> dict:
    now = time.time()
    cache_key = (url, max_res)
    with _cache_lock:
        entry = _resolve_cache.get(cache_key)
        if entry and entry[0] > now:
            return entry[1]

    fmt = (
        f"best[height<={max_res}][ext=mp4][vcodec^=avc1][acodec!=none][vcodec!=none]/"
        f"best[height<={max_res}][ext=mp4][acodec!=none][vcodec!=none]/"
        f"best[height<={max_res}][acodec!=none][vcodec!=none]/"
        f"best[acodec!=none][vcodec!=none]/"
        f"best[height<={max_res}][vcodec!=none]/"
        f"best[vcodec!=none]/best"
    )

    base_opts = {
        "format": fmt,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extract_flat": False,
        "skip_download": True,
        "cachedir": os.path.join(tempfile.gettempdir(), "ytdlp_cache"),
        "remote_components": ["ejs:github"],
    }

    js_runtimes = _detect_js_runtimes()
    if js_runtimes:
        base_opts["js_runtimes"] = js_runtimes

    cookiefile = _get_cookiefile()
    if cookiefile:
        base_opts["cookiefile"] = cookiefile

    attempts = [
        base_opts,
        {**base_opts, "extractor_args": {"youtube": {"player_client": ["tv", "web"]}}},
        {**base_opts, "extractor_args": {"youtube": {"player_client": ["android_vr", "web"]}}},
    ]

    info = None
    last_err = None
    for opts in attempts:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if info:
                break
        except Exception as exc:
            last_err = exc

    if not info:
        raise RuntimeError(str(last_err) if last_err else "yt-dlp failed to extract video info.")

    if "entries" in info and info["entries"]:
        info = info["entries"][0]

    stream_url = info.get("url")
    if not stream_url and info.get("requested_formats"):
        stream_url = info["requested_formats"][0].get("url")

    if not stream_url:
        raise RuntimeError("No playable stream URL returned by yt-dlp.")

    result = {
        "stream_url": stream_url,
        "title": info.get("title") or "Untitled Video",
        "duration": float(info.get("duration") or 0),
        "uploader": info.get("uploader") or "",
        "ext": info.get("ext") or "mp4",
        "source_url": url,
    }

    with _cache_lock:
        _resolve_cache[cache_key] = (now + CACHE_TTL_SECONDS, result)

    return result


def render_dashboard_html(slots: dict, kv_enabled: bool) -> str:
    slots_json = json.dumps(slots)
    storage_note = (
        "Shared KV storage enabled (multi-instance safe)."
        if kv_enabled
        else "Using temporary /tmp storage (add Upstash/Vercel KV env vars for multi-instance /live sync)."
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>SyncVR yt-dlp Relay (Vercel)</title>
<style>
  body {{ font-family: system-ui, sans-serif; background:#0f1218; color:#eef2f7; margin:0; padding:24px; }}
  .card {{ max-width:720px; margin:0 auto; background:#171c26; border-radius:12px; padding:22px; box-shadow:0 10px 30px rgba(0,0,0,.35); }}
  h1 {{ margin:0 0 6px; font-size:20px; }}
  p.sub {{ color:#95a3b8; font-size:13px; margin:0 0 8px; }}
  p.kv {{ color:#7ee787; font-size:12px; margin:0 0 16px; }}
  .row {{ display:flex; gap:8px; margin-bottom:12px; }}
  select, input {{ background:#0d1016; color:#fff; border:1px solid #2b3446; border-radius:8px; padding:10px 12px; font-size:14px; }}
  input {{ flex:1; }}
  button {{ background:#2b82f6; color:#fff; border:0; border-radius:8px; padding:10px 16px; font-weight:600; cursor:pointer; }}
  button:hover {{ background:#1f6ed8; }}
  .msg {{ font-size:13px; color:#8ec5ff; min-height:20px; margin-bottom:14px; }}
  .slots {{ display:grid; gap:8px; font-size:13px; }}
  .slot {{ background:#11151d; padding:10px 12px; border-radius:8px; display:flex; justify-content:space-between; gap:10px; }}
  .slot b {{ color:#6cb6ff; min-width:56px; }}
  .slot span {{ color:#c2ccd9; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
</style>
</head>
<body>
<div class="card">
  <h1>SyncVR yt-dlp VRChat Relay</h1>
  <p class="sub">Paste any YouTube / yt-dlp URL below, then click <b>LOAD LIVE</b> inside VRChat, or pass <code>/watch?v=VIDEO_ID</code> directly.</p>
  <p class="kv">{storage_note}</p>
  <div class="row">
    <select id="slot">
      <option value="live">LIVE (/live)</option>
      <option value="1">Slot 1</option><option value="2">Slot 2</option>
      <option value="3">Slot 3</option><option value="4">Slot 4</option>
    </select>
    <input id="url" placeholder="https://www.youtube.com/watch?v=..." />
    <button onclick="send()">Set & Resolve</button>
  </div>
  <div class="msg" id="msg"></div>
  <div class="slots" id="slots"></div>
</div>
<script>
const slots = {slots_json};
function draw() {{
  const el = document.getElementById('slots');
  el.innerHTML = Object.entries(slots).map(([k,v]) =>
    `<div class="slot"><b>/${{k === 'live' ? 'live' : 'slot/' + k}}</b><span>${{v || '(empty)'}}</span></div>`
  ).join('');
}}
async function send() {{
  const slot = document.getElementById('slot').value;
  const url = document.getElementById('url').value.trim();
  const msg = document.getElementById('msg');
  msg.textContent = 'Resolving with yt-dlp...';
  const res = await fetch('/api/set', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{slot, url}})
  }});
  const data = await res.json();
  if (data.ok) {{
    slots[slot] = url;
    msg.textContent = 'Ready: ' + (data.title || 'OK');
    draw();
  }} else {{
    msg.textContent = 'Error: ' + (data.error || 'Failed');
  }}
}}
draw();
</script>
</body>
</html>"""


class handler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_html(self, code: int, html: str):
        data = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect_stream(self, target_url: str, max_res: int):
        if not target_url:
            self._send_json(404, {"error": "No URL set for this slot yet."})
            return
        try:
            info = resolve_video(target_url, max_res)
        except Exception as exc:
            self._send_json(502, {"error": str(exc)})
            return

        self.send_response(302)
        self.send_header("Location", info["stream_url"])
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        path = qs.pop("__path", [parsed.path])[0]
        if not path.startswith("/"):
            path = "/" + path
        if path == "/api/index":
            path = "/watch" if "v" in qs else ("/resolve" if "url" in qs else "/")

        try:
            max_res = int(qs.get("max_res", ["1080"])[0])
        except ValueError:
            max_res = 1080

        if path == "/":
            kv_url, _ = _get_kv_creds()
            self._send_html(200, render_dashboard_html(load_slots(), bool(kv_url)))
            return

        if path == "/health":
            self._send_json(200, {"ok": True, "slots": load_slots()})
            return

        if path == "/live":
            self._redirect_stream(load_slots().get("live", ""), max_res)
            return

        if path.startswith("/slot/"):
            slot_id = path[len("/slot/"):].strip("/")
            self._redirect_stream(load_slots().get(slot_id, ""), max_res)
            return

        if path == "/watch":
            vid = qs.get("v", [""])[0].strip()
            if not vid:
                self._send_json(400, {"error": "Missing ?v=VIDEO_ID"})
                return
            self._redirect_stream(f"https://www.youtube.com/watch?v={vid}", max_res)
            return

        if path == "/resolve":
            target = qs.get("url", [""])[0].strip()
            if not target:
                self._send_json(400, {"error": "Missing ?url=..."})
                return
            self._redirect_stream(target, max_res)
            return

        if path == "/meta" or path == "/meta/live" or path.startswith("/meta/slot/"):
            if path == "/meta/live":
                target = load_slots().get("live", "")
            elif path.startswith("/meta/slot/"):
                slot_id = path[len("/meta/slot/"):].strip("/")
                target = load_slots().get(slot_id, "")
            else:
                target = qs.get("url", [""])[0].strip()

            if not target:
                self._send_json(200, {"title": "No Video Queued", "duration": 0, "uploader": "", "url": ""})
                return
            try:
                info = resolve_video(target, max_res)
                self._send_json(
                    200,
                    {
                        "title": info["title"],
                        "duration": info["duration"],
                        "uploader": info["uploader"],
                        "url": info["source_url"],
                    },
                )
            except Exception as exc:
                self._send_json(502, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Unknown endpoint"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        path = qs.pop("__path", [parsed.path])[0]
        if not path.startswith("/"):
            path = "/" + path
        if path != "/api/set":
            self._send_json(404, {"error": "Unknown endpoint"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        slot = str(body.get("slot", "live")).strip()
        url = str(body.get("url", "")).strip()
        if slot not in DEFAULT_SLOTS:
            self._send_json(400, {"error": "Invalid slot"})
            return

        save_slot(slot, url)

        if url:
            try:
                info = resolve_video(url, 1080)
                self._send_json(200, {"ok": True, "slot": slot, "title": info["title"], "duration": info["duration"]})
                return
            except Exception as exc:
                self._send_json(502, {"ok": False, "error": str(exc)})
                return

        self._send_json(200, {"ok": True, "slot": slot, "title": "Cleared"})


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", 8787), handler)
    print("Local test server running at http://localhost:8787/")
    srv.serve_forever()
