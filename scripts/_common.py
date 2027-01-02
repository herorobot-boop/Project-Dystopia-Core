"""生成スクリプト共通。内部ポート(18188/8188)自動判別・本命Flux仕様読込・VRAM解放・out/raw連番管理。"""
import io
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

import requests
from PIL import Image

LLM = "http://127.0.0.1:8000"
ROOT = Path("/workspace/Project-Dystopia-Core")
RAW = ROOT / "out" / "raw"
COMFY_OUT = Path("/workspace/ComfyUI/output")
URL_FILE = Path("/workspace/.comfy_url")
META_FILE = Path("/workspace/ComfyUI/models/.active_flux.json")


def comfy_base() -> str:
    cands = []
    if os.environ.get("COMFY_URL"):
        cands.append(os.environ["COMFY_URL"].strip().rstrip("/"))
    if URL_FILE.is_file():
        u = URL_FILE.read_text(errors="ignore").strip().rstrip("/")
        if u:
            cands.append(u)
    cands.extend(["http://127.0.0.1:18188", "http://127.0.0.1:8188"])

    seen = set()
    for u in cands:
        if not u or u in seen:
            continue
        seen.add(u)
        try:
            r = requests.get(f"{u}/system_stats", timeout=2)
            if r.status_code == 200 and "devices" in r.json():
                return u
        except Exception:
            continue
    return cands[0] if cands else "http://127.0.0.1:18188"


BASE = comfy_base()


def load_flux_spec() -> dict:
    if META_FILE.is_file():
        try:
            spec = json.loads(META_FILE.read_text(encoding="utf-8"))
            if spec.get("mode") == "unet":
                if (Path("/workspace/ComfyUI/models/diffusion_models") / spec.get("unet_name", "")).is_file():
                    return spec
            elif (Path("/workspace/ComfyUI/models/checkpoints") / spec.get("ckpt_name", "")).is_file():
                return spec
        except Exception:
            pass
    ckpt_dir = Path("/workspace/ComfyUI/models/checkpoints")
    for n in ("fluxed_up_13.1_fp8.safetensors", "fluxed_up_5.1_fp8.safetensors", "flux1-dev-fp8.safetensors"):
        if (ckpt_dir / n).is_file():
            return {"mode": "checkpoint", "ckpt_name": n, "is_nsfw_finetune": "fluxed_up" in n}
    return {"mode": "checkpoint", "ckpt_name": "flux1-dev-fp8.safetensors", "is_nsfw_finetune": False}


def available_nodes() -> set[str]:
    try:
        r = requests.get(f"{comfy_base()}/object_info", timeout=15)
        if r.status_code == 200:
            return set(r.json().keys())
    except Exception:
        pass
    return set()


def ensure_dirs() -> None:
    RAW.mkdir(parents=True, exist_ok=True)


def stop_llm() -> bool:
    alive = False
    try:
        if requests.get(f"{LLM}/v1/models", timeout=2).status_code == 200:
            alive = True
    except Exception:
        pass
    if alive:
        for m in ("dystopia-llm", "local"):
            try:
                requests.post(f"{LLM}/api/generate", json={"model": m, "keep_alive": 0}, timeout=4)
            except Exception:
                pass
    subprocess.run(["pkill", "-f", "ollama serve"], check=False)
    subprocess.run(["pkill", "-f", "llama_cpp.server"], check=False)
    if not alive:
        return False
    for _ in range(12):
        time.sleep(1)
        try:
            requests.get(f"{LLM}/v1/models", timeout=1)
        except Exception:
            return True
    return True


def purge(keep_llm: bool = False) -> None:
    if not keep_llm:
        stop_llm()
    base = comfy_base()
    try:
        requests.post(
            f"{base}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=20,
        )
        time.sleep(2)
    except Exception:
        pass


def upload(path: Path) -> str:
    base = comfy_base()
    with path.open("rb") as f:
        r = requests.post(
            f"{base}/upload/image",
            files={"image": (path.name, f)},
            timeout=120,
        )
    r.raise_for_status()
    return r.json()["name"]


def run(wf: dict, timeout_s: int = 1800, poll: int = 2):
    base = comfy_base()
    r = requests.post(f"{base}/prompt", json={"prompt": wf}, timeout=30)
    if r.status_code != 200:
        return None, f"POST {r.status_code} {r.text[:500]}"
    pid = r.json()["prompt_id"]
    for _ in range(max(1, timeout_s // poll)):
        time.sleep(poll)
        try:
            h = requests.get(f"{base}/history/{pid}", timeout=10).json()
        except Exception:
            continue
        if pid in h:
            st = h[pid].get("status", {})
            if st.get("status_str") == "error":
                return None, json.dumps(st, ensure_ascii=False)[:900]
            return h[pid].get("outputs", {}), None
    return None, "タイムアウト"


def _next_index() -> int:
    ensure_dirs()
    f = RAW / ".seq"
    n = int(f.read_text().strip() or 0) if f.exists() else 0
    n += 1
    f.write_text(str(n))
    return n


def collect(outputs: dict, key: str = "images") -> list[str]:
    names = []
    for node in outputs.values():
        for name in node.get(key, []):
            names.append(name.get("filename") if isinstance(name, dict) else name)
    return [n for n in names if n]


def fetch_pil(outputs: dict) -> Image.Image | None:
    """out/raw を汚さずに ComfyUI 出力から PIL Image を読み込み、一時出力ファイルを掃除する。"""
    names = collect(outputs, "images")
    if not names:
        return None
    name = names[0]
    out_dirs = [COMFY_OUT, Path("/workspace/runpod-slim/ComfyUI/output")]
    for d in out_dirs:
        cand = d / name
        if cand.is_file():
            with Image.open(cand) as im:
                img = im.convert("RGB")
            cand.unlink(missing_ok=True)
            return img
    base = comfy_base()
    try:
        q = urlencode({"filename": name, "type": "output"})
        r = requests.get(f"{base}/view?{q}", timeout=60)
        if r.status_code == 200 and len(r.content) > 256:
            return Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception:
        pass
    return None


def save_pil_to_raw(img: Image.Image, ext: str = ".png") -> str:
    """正規の4桁連番(0001.png等)で out/raw に保存してファイル名を返す。"""
    ensure_dirs()
    suffix = ext if ext.startswith(".") else f".{ext}"
    dst = RAW / f"{_next_index():04d}{suffix}"
    img.save(dst)
    return dst.name


def stash(names: list[str]) -> list[str]:
    ensure_dirs()
    base = comfy_base()
    out_dirs = [COMFY_OUT, Path("/workspace/runpod-slim/ComfyUI/output")]
    moved = []
    for name in names:
        src = None
        for d in out_dirs:
            cand = d / name
            if cand.exists():
                src = cand
                break
        ext = Path(name).suffix or ".png"
        dst = RAW / f"{_next_index():04d}{ext}"
        if src is not None:
            shutil.move(str(src), str(dst))
            moved.append(dst.name)
            continue
        try:
            q = urlencode({"filename": name, "type": "output"})
            r = requests.get(f"{base}/view?{q}", timeout=60)
            if r.status_code == 200 and len(r.content) > 256:
                dst.write_bytes(r.content)
                moved.append(dst.name)
        except Exception:
            pass
    return moved
