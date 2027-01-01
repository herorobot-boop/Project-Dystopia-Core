#!/usr/bin/env python3
"""Port 8090 スマホ完結ギャラリー＆NSFWマスク再描画スタジオ。
- MP4 Range(206)再生・カメラロール保存・採用/不採用振分
- スマホ指なぞり＆ワンタップ領域枠(胸元/股間/下半身)での局所NSFW再描画 (Inpaint)
- ターミナル不要の日本語ダイレクト新規生成＆画像アップロード
"""
import base64
import html
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path("/workspace/Project-Dystopia-Core")
BASE_OUT = ROOT / "out"
BUCKETS = {
    "raw": BASE_OUT / "raw",
    "selected": BASE_OUT / "selected",
    "rejected": BASE_OUT / "rejected",
}
EXTS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".gif", ".webm"}
MIME_MAP = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm",
}

JOB_LOCK = threading.Lock()
JOB_STATE = {"running": False, "status": "待機中", "error": "", "last_done": 0}


def find_py() -> str:
    for p in (
        Path("/workspace/ComfyUI"),
        Path("/workspace/runpod-slim"),
    ):
        if p.exists():
            for cand in p.rglob("python3"):
                if "/bin/python3" in str(cand):
                    return str(cand)
    return sys.executable


PY_BIN = find_py()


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


def _set_job(running: bool, status: str, error: str = "") -> None:
    with JOB_LOCK:
        JOB_STATE["running"] = running
        JOB_STATE["status"] = status
        JOB_STATE["error"] = error
        if not running and not error:
            JOB_STATE["last_done"] = int(time.time())


def _translate_if_needed(text: str, mode: str) -> str:
    t = text.strip()
    if not t:
        return ""
    if all(ord(c) < 128 for c in t):
        return t
    _set_job(True, "🧠 日本語を英語物理仕様へ変換中（初回のみLLM準備で1〜2分かかります）...")
    res = subprocess.run(
        [PY_BIN, str(ROOT / "scripts" / "jp_translate.py"), "--mode", mode, t],
        capture_output=True, text=True,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(res.stderr.strip()[-300:] or "日本語翻訳に失敗しました")
    return res.stdout.strip().splitlines()[-1]


def _worker_generate(prompt_jp: str, framing: str, hires: bool, fast: bool) -> None:
    try:
        eng = _translate_if_needed(prompt_jp, "t2i")
        _set_job(True, f"🔥 本命NSFW実写モデルで生成中 ({framing})...")
        cmd = [PY_BIN, str(ROOT / "scripts" / "gen_still.py"), "--raw-prompt", eng, "--framing", framing, "--n", "1"]
        if hires:
            cmd.append("--hires")
        if fast:
            cmd.append("--fast")
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError((res.stdout + "\n" + res.stderr).strip()[-350:])
        _set_job(False, "✅ 新規生成が完了しました！")
    except Exception as e:
        _set_job(False, "❌ エラー停止", str(e))


def _worker_inpaint(bucket: str, name: str, mask_b64: str, prompt_jp: str, denoise: float) -> None:
    try:
        src = BUCKETS.get(bucket, BUCKETS["raw"]) / Path(name).name
        if not src.is_file():
            raise RuntimeError("元画像が見つかりません")
        mask_file = Path("/tmp/web_drawn_mask.png")
        raw_b64 = mask_b64.split(",", 1)[-1]
        mask_file.write_bytes(base64.b64decode(raw_b64))

        eng = _translate_if_needed(prompt_jp, "inpaint")
        _set_job(True, f"🎯 マスク箇所をNSFW実写モデルで局所再描画中 (denoise={denoise})...")
        cmd = [
            PY_BIN, str(ROOT / "scripts" / "inpaint_still.py"),
            str(src), eng, "--mask", str(mask_file), "--denoise", str(denoise),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError((res.stdout + "\n" + res.stderr).strip()[-350:])
        _set_job(False, "✅ 局所マスク再描画が完了しました！")
    except Exception as e:
        _set_job(False, "❌ エラー停止", str(e))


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
        is_vid = p.suffix.lower() in (".mp4", ".webm")
        if is_vid:
            media = f'<video src="{src}" controls muted loop playsinline preload="metadata"></video>'
        else:
            media = f'<img src="{src}" loading="lazy">'

        actions = [f'<a href="{src}" target="_blank">全画面/保存</a>']
        if not is_vid:
            actions.append(f'<a class="inp" href="#" onclick="openInpaint(\'{tab}\',\'{q}\');return false;">🎯マスク再描画</a>')
        if tab == "raw":
            actions.append(f'<a class="pick" href="/act?from=raw&to=selected&name={q}">⭐採用</a>')
            actions.append(f'<a class="rej" href="/act?from=raw&to=rejected&name={q}">不採用</a>')
        else:
            actions.append(f'<a href="/act?from=selected&to=raw&name={q}">戻す</a>')

        cells.append(
            f"<figure>{media}"
            f"<figcaption><b>{q}</b><div class='act'>{' | '.join(actions)}</div></figcaption></figure>"
        )

    t_raw = "on" if tab == "raw" else ""
    t_sel = "on" if tab == "selected" else ""
    return f"""<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>Dystopia Studio ({tab})</title>
<style>
body{{background:#111;color:#eee;font:13px system-ui,sans-serif;margin:10px;padding-bottom:40px}}
.bar{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px;align-items:center}}
.bar a,.btn{{padding:7px 11px;background:#262626;color:#eee;text-decoration:none;border-radius:6px;border:1px solid #3a3a3a;font-size:12px;cursor:pointer}}
.bar a.on{{background:#2563eb;border-color:#2563eb;color:#fff;font-weight:600}}
.btn.pri{{background:#dc2626;border-color:#ef4444;color:#fff;font-weight:600}}
.panel{{background:#1c1c1c;border:1px solid #333;border-radius:8px;padding:10px;margin-bottom:12px;display:none}}
textarea,select,input[type=text]{{width:100%;box-sizing:border-box;background:#111;color:#fff;border:1px solid #444;border-radius:6px;padding:8px;font-size:14px;margin-top:4px}}
#jobBanner{{background:#1e293b;border:1px solid #3b82f6;color:#bfdbfe;padding:8px 10px;border-radius:6px;margin-bottom:10px;display:none;font-size:12px}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}}
figure{{margin:0;background:#1b1b1b;border-radius:8px;padding:6px}}
img,video{{width:100%;border-radius:6px;display:block;background:#000}}
figcaption{{font-size:11px;margin-top:6px;word-break:break-all}}
.act{{margin-top:4px;line-height:1.7}}
.act a{{color:#93c5fd;text-decoration:none}}
.act a.inp{{color:#f472b6;font-weight:600}}
.act a.pick{{color:#fde047;font-weight:600}}
.act a.rej{{color:#fca5a5}}
#modal{{position:fixed;inset:0;background:rgba(0,0,0,.93);z-index:99;display:none;overflow-y:auto;padding:10px}}
.stage{{position:relative;max-width:460px;margin:0 auto;user-select:none;-webkit-user-select:none}}
.stage img{{width:100%;display:block;border-radius:6px}}
.stage canvas{{position:absolute;inset:0;width:100%;height:100%;touch-action:none;opacity:.52;border-radius:6px}}
.tools{{max-width:460px;margin:8px auto;display:flex;flex-wrap:wrap;gap:5px}}
</style>

<div id="jobBanner"></div>

<div class="bar">
  <a class="{t_raw}" href="/?tab=raw">未選別 ({len(raw_files)})</a>
  <a class="{t_sel}" href="/?tab=selected">⭐採用済 ({len(sel_files)})</a>
  <button class="btn pri" onclick="togglePanel('genPanel')">✨ 新規NSFW生成</button>
  <button class="btn" onclick="document.getElementById('upInput').click()">📤 画像追加</button>
  <input id="upInput" type="file" accept="image/*" style="display:none" onchange="uploadImg(this)">
</div>

<div id="genPanel" class="panel">
  <b>✨ 日本語ダイレクト生成（脱・証明写真／本命NSFW Flux）</b>
  <textarea id="genPrompt" rows="3" placeholder="例: 明るいランジェリーショップの店内、壁に案内貼り紙と商品棚。無表情の女性客の試着を男性店員が背後から手伝いながらパンツを横にずらして挿入している"></textarea>
  <div style="display:flex;gap:6px;margin-top:6px">
    <select id="genFraming">
      <option value="wide">空間ワイド横長 1152x896（複数人・店舗内装・全身〜膝上）★推奨</option>
      <option value="two">2人密着ツーショット縦 896x1152（背後採寸・立ち接触）</option>
      <option value="tall">全身縦構図 896x1152（頭〜脚・背景鮮明）</option>
      <option value="close">局部・隙間クローズアップ 1024x1024</option>
    </select>
  </div>
  <div style="margin-top:8px;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
    <label><input type="checkbox" id="genHires"> 💎1.4倍高精細リファイン</label>
    <label><input type="checkbox" id="genFast"> ⚡8step高速構図テスト</label>
    <button class="btn pri" onclick="submitGen()">🔥 この内容で生成</button>
  </div>
</div>

<div class="g">{''.join(cells) if cells else '<p>まだファイルがありません。「✨ 新規NSFW生成」から作成できます。</p>'}</div>

<div id="modal">
  <div class="tools" style="justify-content:space-between;align-items:center">
    <b id="mTitle">🎯 描き換えたい場所を指で塗るか枠を選択</b>
    <button class="btn" onclick="closeModal()">✕ 閉じる</button>
  </div>
  <div class="stage">
    <img id="mImg" onload="initCanvas()">
    <canvas id="mCanvas"></canvas>
  </div>
  <div class="tools">
    <button class="btn" onclick="presetBox('chest')">ワンタップ: 胸元</button>
    <button class="btn" onclick="presetBox('groin')">ワンタップ: 股間・下腹部</button>
    <button class="btn" onclick="presetBox('both')">胸＋股間</button>
    <button class="btn" onclick="presetBox('lower')">下半身ワイド</button>
    <button class="btn" onclick="setEraser(false)" id="bDraw" style="border-color:#ef4444">🖊塗る</button>
    <button class="btn" onclick="setEraser(true)" id="bErase">消しゴム</button>
    <button class="btn" onclick="clearMask()">全消去</button>
  </div>
  <div class="tools" style="align-items:center">
    <span>太さ:</span>
    <input type="range" id="bSize" min="15" max="110" value="52" style="flex:1">
  </div>
  <div class="tools" style="display:block">
    <textarea id="inpPrompt" rows="3" placeholder="塗った箇所をどう描き換えますか？（日本語OK）&#10;例: スカートをたくし上げて下着を横にずらし、背後から挿入している結合部と白濁液"></textarea>
    <select id="inpDenoise" style="margin-top:6px">
      <option value="0.92">しっかり露出・挿入へ描き換え (denoise 0.92) ★標準</option>
      <option value="0.80">元の服の形を残してズラし・食い込み (denoise 0.80)</option>
      <option value="0.97">塗った範囲を完全新規再構築 (denoise 0.97)</option>
    </select>
    <button class="btn pri" style="width:100%;margin-top:8px;padding:11px" onclick="submitInpaint()">🔥 マスク箇所をNSFW実写モデルで再描画</button>
  </div>
</div>

<script>
let curBucket='raw', curName='', drawing=false, erasing=false, lastX=0, lastY=0;
const cv=document.getElementById('mCanvas'), ctx=cv.getContext('2d'), im=document.getElementById('mImg');

function togglePanel(id){{
  const el=document.getElementById(id);
  el.style.display=(el.style.display==='block')?'none':'block';
}}

function openInpaint(b,n){{
  curBucket=b; curName=n;
  document.getElementById('mTitle').textContent='🎯 '+n+' を局所再描画';
  document.getElementById('modal').style.display='block';
  im.src='/f/'+b+'/'+encodeURIComponent(n);
}}
function closeModal(){{ document.getElementById('modal').style.display='none'; }}

function initCanvas(){{
  cv.width=im.naturalWidth||896;
  cv.height=im.naturalHeight||1152;
  clearMask();
}}
function clearMask(){{ ctx.clearRect(0,0,cv.width,cv.height); }}
function setEraser(v){{
  erasing=v;
  document.getElementById('bDraw').style.borderColor=v?'#3a3a3a':'#ef4444';
  document.getElementById('bErase').style.borderColor=v?'#ef4444':'#3a3a3a';
}}
function presetBox(kind){{
  const w=cv.width, h=cv.height;
  ctx.globalCompositeOperation='source-over';
  ctx.fillStyle='#ff2a55';
  if(kind==='chest'||kind==='both') ctx.fillRect(w*0.20, h*0.19, w*0.60, h*0.31);
  if(kind==='groin'||kind==='both') ctx.fillRect(w*0.18, h*0.47, w*0.64, h*0.40);
  if(kind==='lower') ctx.fillRect(w*0.08, h*0.40, w*0.84, h*0.56);
}}
function pt(e){{
  const r=cv.getBoundingClientRect();
  return [(e.clientX-r.left)*(cv.width/r.width), (e.clientY-r.top)*(cv.height/r.height)];
}}
cv.addEventListener('pointerdown',e=>{{
  e.preventDefault(); cv.setPointerCapture(e.pointerId);
  drawing=true; [lastX,lastY]=pt(e); drawTo(lastX,lastY);
}});
cv.addEventListener('pointermove',e=>{{
  if(!drawing)return; e.preventDefault();
  const [x,y]=pt(e); drawTo(x,y); lastX=x; lastY=y;
}});
cv.addEventListener('pointerup',()=>{{ drawing=false; }});
cv.addEventListener('pointercancel',()=>{{ drawing=false; }});

function drawTo(x,y){{
  const sz=Number(document.getElementById('bSize').value)*(cv.width/360);
  ctx.lineCap='round'; ctx.lineJoin='round'; ctx.lineWidth=sz;
  ctx.globalCompositeOperation=erasing?'destination-out':'source-over';
  ctx.strokeStyle='#ff2a55';
  ctx.beginPath(); ctx.moveTo(lastX,lastY); ctx.lineTo(x,y); ctx.stroke();
}}

function exportBWMask(){{
  const off=document.createElement('canvas');
  off.width=cv.width; off.height=cv.height;
  const octx=off.getContext('2d');
  octx.fillStyle='#000'; octx.fillRect(0,0,off.width,off.height);
  const src=ctx.getImageData(0,0,cv.width,cv.height).data;
  const dst=octx.getImageData(0,0,off.width,off.height);
  let painted=0;
  for(let i=0;i<src.length;i+=4){{
    if(src[i+3]>20){{ dst.data[i]=255; dst.data[i+1]=255; dst.data[i+2]=255; dst.data[i+3]=255; painted++; }}
  }}
  if(painted<50) return null;
  octx.putImageData(dst,0,0);
  return off.toDataURL('image/png');
}}

async function submitInpaint(){{
  const maskData=exportBWMask();
  if(!maskData){{ alert('描き換える場所を指で塗るか、ワンタップ枠ボタンを押してください'); return; }}
  const p=document.getElementById('inpPrompt').value.trim();
  if(!p){{ alert('描き換え指示を入力してください'); return; }}
  const dn= parseFloat(document.getElementById('inpDenoise').value);
  const r=await fetch('/api/inpaint',{{method:'POST',headers:{{'Content-Type':'application/json'}},
    body:JSON.stringify({{bucket:curBucket,name:curName,mask:maskData,prompt:p,denoise:dn}})}});
  const j=await r.json();
  if(!j.ok){{ alert(j.error||'開始失敗'); return; }}
  closeModal(); watchJob();
}}

async function submitGen(){{
  const p=document.getElementById('genPrompt').value.trim();
  if(!p){{ alert('シチュエーションを入力してください'); return; }}
  const fr=document.getElementById('genFraming').value;
  const hi=document.getElementById('genHires').checked;
  const fa=document.getElementById('genFast').checked;
  const r=await fetch('/api/generate',{{method:'POST',headers:{{'Content-Type':'application/json'}},
    body:JSON.stringify({{prompt:p,framing:fr,hires:hi,fast:fa}})}});
  const j=await r.json();
  if(!j.ok){{ alert(j.error||'開始失敗'); return; }}
  watchJob();
}}

function uploadImg(inp){{
  const f=inp.files[0]; if(!f)return;
  const rd=new FileReader();
  rd.onload=async()=>{{
    const r=await fetch('/api/upload',{{method:'POST',headers:{{'Content-Type':'application/json'}},
      body:JSON.stringify({{filename:f.name,data:rd.result}})}});
    const j=await r.json();
    if(j.ok) location.reload(); else alert(j.error||'失敗');
  }};
  rd.readAsDataURL(f);
}}

let knownDone=0, polling=false;
async function watchJob(){{
  if(polling)return; polling=true;
  const b=document.getElementById('jobBanner');
  while(true){{
    try{{
      const r=await fetch('/api/job'); const j=await r.json();
      if(j.running){{
        b.style.display='block'; b.textContent='⏳ '+j.status;
      }}else if(j.error){{
        b.style.display='block'; b.textContent='❌ '+j.error; polling=false; break;
      }}else if(j.last_done && j.last_done!==knownDone){{
        if(knownDone!==0){{ location.reload(); return; }}
        knownDone=j.last_done; b.style.display='none'; polling=false; break;
      }}else{{
        b.style.display='none'; polling=false; break;
      }}
    }}catch(e){{}}
    await new Promise(s=>setTimeout(s,2000));
  }}
}}
fetch('/api/job').then(r=>r.json()).then(j=>{{ knownDone=j.last_done||0; if(j.running) watchJob(); }});
</script>"""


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

    def _send_json(self, code: int, obj: dict):
        self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _serve_file(self, path: Path):
        size = path.stat().st_size
        ext = path.suffix.lower()
        ctype = MIME_MAP.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d+)-(\d*)", rng) if rng else None
        try:
            if m:
                start = int(m.group(1))
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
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
            return self._send_bytes(200, render_page(qs.get("tab", ["raw"])[0]).encode("utf-8"))
        if u.path == "/api/job":
            with JOB_LOCK:
                return self._send_json(200, dict(JOB_STATE))
        if u.path == "/act":
            src_b = qs.get("from", ["raw"])[0]
            dst_b = qs.get("to", ["selected"])[0]
            name = Path(qs.get("name", [""])[0]).name
            if src_b in BUCKETS and dst_b in BUCKETS and name:
                s, d = BUCKETS[src_b] / name, BUCKETS[dst_b] / name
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
                target = (b_dir / Path(unquote(parts[1])).name).resolve()
                if target.parent == b_dir and target.is_file():
                    return self._serve_file(target)
        return self._send_bytes(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self):
        ensure_buckets()
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 25_000_000:
            return self._send_json(400, {"ok": False, "error": "サイズ不正"})
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return self._send_json(400, {"ok": False, "error": "JSON不正"})

        if self.path == "/api/upload":
            raw_b64 = str(body.get("data", "")).split(",", 1)[-1]
            ext = Path(str(body.get("filename", "up.png"))).suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                ext = ".png"
            seq_f = BUCKETS["raw"] / ".seq"
            n = (int(seq_f.read_text().strip() or 0) if seq_f.exists() else 0) + 1
            seq_f.write_text(str(n))
            dst = BUCKETS["raw"] / f"{n:04d}{ext}"
            dst.write_bytes(base64.b64decode(raw_b64))
            return self._send_json(200, {"ok": True, "name": dst.name})

        with JOB_LOCK:
            if JOB_STATE["running"]:
                return self._send_json(409, {"ok": False, "error": "現在別の生成ジョブが実行中です"})
            JOB_STATE["running"] = True
            JOB_STATE["status"] = "準備中..."
            JOB_STATE["error"] = ""

        if self.path == "/api/generate":
            t = threading.Thread(
                target=_worker_generate,
                args=(
                    str(body.get("prompt", "")),
                    str(body.get("framing", "wide")),
                    bool(body.get("hires", False)),
                    bool(body.get("fast", False)),
                ),
                daemon=True,
            )
            t.start()
            return self._send_json(200, {"ok": True})

        if self.path == "/api/inpaint":
            t = threading.Thread(
                target=_worker_inpaint,
                args=(
                    str(body.get("bucket", "raw")),
                    str(body.get("name", "")),
                    str(body.get("mask", "")),
                    str(body.get("prompt", "")),
                    float(body.get("denoise", 0.92)),
                ),
                daemon=True,
            )
            t.start()
            return self._send_json(200, {"ok": True})

        _set_job(False, "待機中")
        return self._send_json(404, {"ok": False, "error": "不明なAPI"})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    print(f"listening :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
