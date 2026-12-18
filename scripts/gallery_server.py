#!/usr/bin/env python3
"""out/raw と out/selected をスマホで閲覧・再生・保存するための軽量ギャラリーサーバ。
iOS Safari 等での動画再生に必要な HTTP Range (206 Partial Content) と MIME タイプに対応。
"""
import html
import mimetypes
import re
import shutil
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE_OUT = Path("/workspace/Project-Dystopia-Core/out")
BUCKETS = {
    "raw": BASE_OUT / "raw",
    "selected": BASE_OUT / "selected",
    "rejected": BASE_OUT / "rejected",
}
EXTS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".gif", ".webm"}
MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}


def ensure_buckets() -> None:
    for p in BUCKETS.values():
        p.mkdir(parents=True, exist_ok=True)


def list_media(bucket: str) -> list[Path]:
    ensure_buckets()
    root = BUCKETS.get(bucket, BUCKETS["raw"])
    return sorted(
        (p for p in root.iterdir() if p.is_file() and p.suffix.lower() in EXTS),
        key=lambda p: p.name,
        reverse=True,
    )


def render_page(tab: str) -> str:
    if tab not in ("raw", "selected"):
        tab = "raw"
    raw_files = list_media("raw")
    sel_files = list_media("selected")
    files = raw_files if tab == "raw" else sel_files

    cells = []
    for p in files:
        q = html.escape(p.name, quote=True)
        src = f"/f/{tab}/{q}"
        if p.suffix.lower() in (".mp4", ".webm"):
            media = f'<video src="{src}" controls muted loop playsinline preload="metadata"></video>'
        else:
            media = f'<img src="{src}" loading="lazy">'

        actions = [f'<a href="{src}" target="_blank">全画面/保存</a>']
        if tab == "raw":
            actions.append(f'<a class="pick" href="/act?from=raw&to=selected&name={q}">⭐採用</a>')
            actions.append(f'<a class="rej" href="/act?from=raw&to=rejected&name={q}">不採用</a>')
        else:
            actions.append(f'<a href="/act?from=selected&to=raw&name={q}">未選別へ戻す</a>')

        cells.append(
            f"<figure>{media}"
            f"<figcaption><b>{q}</b><div class='act'>{' | '.join(actions)}</div></figcaption></figure>"
        )

    t_raw = "on" if tab == "raw" else ""
    t_sel = "on" if tab == "selected" else ""
    return f"""<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Gallery ({tab})</title>
<style>
body{{background:#111;color:#eee;font:13px system-ui,sans-serif;margin:10px}}
.tabs{{display:flex;gap:8px;margin-bottom:12px}}
.tabs a{{padding:7px 12px;background:#262626;color:#ddd;text-decoration:none;border-radius:6px}}
.tabs a.on{{background:#2563eb;color:#fff;font-weight:600}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}}
figure{{margin:0;background:#1b1b1b;border-radius:8px;padding:6px}}
img,video{{width:100%;border-radius:6px;display:block;background:#000}}
figcaption{{font-size:11px;margin-top:6px;word-break:break-all}}
.act{{margin-top:4px;line-height:1.6}}
.act a{{color:#93c5fd;text-decoration:none}}
.act a.pick{{color:#fde047;font-weight:600}}
.act a.rej{{color:#fca5a5}}
</style>
<div class="tabs">
  <a class="{t_raw}" href="/?tab=raw">未選別 raw ({len(raw_files)})</a>
  <a class="{t_sel}" href="/?tab=selected">⭐採用済 selected ({len(sel_files)})</a>
</div>
<div class="g">{''.join(cells) if cells else '<p>まだファイルがありません</p>'}</div>"""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send_bytes(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8"):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_file(self, path: Path):
        size = path.stat().st_size
        ext = path.suffix.lower()
        ctype = MIME_MAP.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d+)-(\d*)", rng) if rng else None

        try:
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                length = end - start + 1
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Connection", "close")
                self.end_headers()
                with path.open("rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        rem -= len(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(size))
                self.send_header("Connection", "close")
                self.end_headers()
                with path.open("rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        ensure_buckets()
        u = urlparse(self.path)
        qs = parse_qs(u.query)

        if u.path == "/":
            tab = qs.get("tab", ["raw"])[0]
            return self._send_bytes(200, render_page(tab).encode("utf-8"))

        if u.path == "/act":
            src_b = qs.get("from", ["raw"])[0]
            dst_b = qs.get("to", ["selected"])[0]
            name = Path(qs.get("name", [""])[0]).name
            if src_b in BUCKETS and dst_b in BUCKETS and name:
                s = BUCKETS[src_b] / name
                d = BUCKETS[dst_b] / name
                if s.is_file() and not d.exists():
                    shutil.move(str(s), str(d))
            self.send_response(302)
            self.send_header("Location", f"/?tab={src_b if src_b in ('raw','selected') else 'raw'}")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return

        if u.path.startswith("/f/"):
            parts = u.path[3:].split("/", 1)
            if len(parts) == 2 and parts[0] in ("raw", "selected"):
                b_dir = BUCKETS[parts[0]].resolve()
                fname = Path(unquote(parts[1])).name
                target = (b_dir / fname).resolve()
                if target.parent == b_dir and target.is_file():
                    return self._serve_file(target)

        return self._send_bytes(404, b"not found", "text/plain; charset=utf-8")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    print(f"listening :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
