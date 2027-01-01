#!/usr/bin/env python3
"""Civitai API / HF から本命NSFW実写Fluxモデル(FP8)を優先調達し、形式(Checkpoint/UNET)を自動判別する。"""
import json
import os
import shutil
import struct
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMFY_MODELS = Path("/workspace/ComfyUI/models")
CKPT_DIR = COMFY_MODELS / "checkpoints"
UNET_DIR = COMFY_MODELS / "diffusion_models"
TE_DIR = COMFY_MODELS / "text_encoders"
VAE_DIR = COMFY_MODELS / "vae"
META_FILE = COMFY_MODELS / ".active_flux.json"

TARGET_CKPT = CKPT_DIR / "fluxed_up_13.1_fp8.safetensors"
TARGET_UNET = UNET_DIR / "flux_nsfw_unet_fp8.safetensors"
FALLBACK_CKPT = CKPT_DIR / "flux1-dev-fp8.safetensors"
FALLBACK_URL = "https://huggingface.co/Comfy-Org/flux1-dev/resolve/main/flux1-dev-fp8.safetensors"

SEARCH_QUERIES = [
    "Fluxed Up",
    "Stoiqo NewReality",
    "Ultrareal Fine-Tune",
]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def inspect_safetensors(path: Path) -> str | None:
    """ヘッダのみを0.01秒で読み、'checkpoint' / 'unet' / None(破損) を返す。"""
    if not path.is_file() or path.stat().st_size < 1_000_000_000:
        return None
    if Path(f"{path}.aria2").exists():
        return None
    try:
        with path.open("rb") as f:
            head = f.read(8)
            if len(head) < 8 or head[:1] in (b"<", b"{"):
                return None
            hlen = struct.unpack("<Q", head)[0]
            if hlen <= 0 or hlen > 100_000_000:
                return None
            meta = json.loads(f.read(hlen).decode("utf-8"))
    except Exception:
        return None

    keys = [k for k in meta.keys() if k != "__metadata__"]
    if not keys:
        return None
    has_vae = any(k.startswith("vae.") or ".vae." in k or k.startswith("first_stage_model.") for k in keys)
    has_te = any(
        "text_encoders" in k or "clip_l" in k or "t5xxl" in k or k.startswith("cond_stage_model.")
        for k in keys
    )
    return "checkpoint" if (has_vae and has_te) else "unet"


def aria2_download(url: str, dest: Path, headers: list[str] | None = None) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "aria2c", "-c", "-x4", "-s4", "-k1M",
        "--file-allocation=none", "--max-tries=6", "--retry-wait=8",
        "--console-log-level=warn", "--summary-interval=0",
        "-d", str(dest.parent), "-o", dest.name,
    ]
    for h in headers or []:
        cmd.append(f"--header={h}")
    cmd.append(url)
    return subprocess.run(cmd, check=False).returncode == 0


def resolve_hf_file(repo: str, filename_hint: str, hf_token: str) -> str | None:
    direct = f"https://huggingface.co/{repo}/resolve/main/{filename_hint}"
    headers = {"User-Agent": "Mozilla/5.0"}
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"
    try:
        req = urllib.request.Request(direct, headers={**headers, "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            if r.status in (200, 206):
                return direct
    except Exception:
        pass
    try:
        api = f"https://huggingface.co/api/models/{repo}"
        req = urllib.request.Request(api, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            sibs = [x.get("rfilename", "") for x in json.loads(r.read()).get("siblings", [])]
        target = filename_hint.rsplit("/", 1)[-1].lower()
        for s in sibs:
            if s.rsplit("/", 1)[-1].lower() == target:
                return f"https://huggingface.co/{repo}/resolve/main/{s}"
    except Exception:
        pass
    return None


def ensure_split_components(hf_token: str) -> tuple[str, str, str] | None:
    """UNET単体モデル用に clip_l / t5xxl_fp8 / flux_ae を確保する。"""
    TE_DIR.mkdir(parents=True, exist_ok=True)
    VAE_DIR.mkdir(parents=True, exist_ok=True)
    hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []

    clip_dest = TE_DIR / "clip_l.safetensors"
    if not clip_dest.is_file() or clip_dest.stat().st_size < 100_000_000:
        u = resolve_hf_file("comfyanonymous/flux_text_encoders", "clip_l.safetensors", hf_token)
        if not u or not aria2_download(u, clip_dest, hf_hdr):
            return None

    t5_dest = TE_DIR / "t5xxl_fp8_e4m3fn_scaled.safetensors"
    if not t5_dest.is_file() or t5_dest.stat().st_size < 2_000_000_000:
        u = (
            resolve_hf_file("comfyanonymous/flux_text_encoders", "t5xxl_fp8_e4m3fn_scaled.safetensors", hf_token)
            or resolve_hf_file("comfyanonymous/flux_text_encoders", "t5xxl_fp8_e4m3fn.safetensors", hf_token)
        )
        if not u or not aria2_download(u, t5_dest, hf_hdr):
            return None

    vae_dest = VAE_DIR / "flux_ae.safetensors"
    if not vae_dest.is_file() or vae_dest.stat().st_size < 100_000_000:
        u = (
            resolve_hf_file("black-forest-labs/FLUX.1-schnell", "ae.safetensors", hf_token)
            or resolve_hf_file("black-forest-labs/FLUX.1-dev", "ae.safetensors", hf_token)
            or resolve_hf_file("lovis93/testllm", "ae.safetensors", hf_token)
        )
        if not u or not aria2_download(u, vae_dest, hf_hdr):
            return None

    return clip_dest.name, t5_dest.name, vae_dest.name


def resolve_civitai_presigned(download_url: str, token: str) -> str | None:
    """Civitaiの302/307リダイレクト先(S3/R2署名付きURL)を先に解決し二重認証400を防ぐ。"""
    sep = "&" if "?" in download_url else "?"
    url = f"{download_url}{sep}token={urllib.parse.quote(token)}" if token else download_url
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        resp = opener.open(req, timeout=25)
        ctype = resp.headers.get("Content-Type", "")
        if "text/html" in ctype or "application/json" in ctype:
            return None
        return url
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            loc = e.headers.get("Location")
            return loc
        return None
    except Exception:
        return None


def find_civitai_candidates(token: str) -> list[tuple[int, str, str]]:
    """(優先度スコア, 表示名, ダウンロードURL) のリストを返す。"""
    cands = []
    headers = {"User-Agent": "Mozilla/5.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for q_idx, query in enumerate(SEARCH_QUERIES):
        params = urllib.parse.urlencode({"query": query, "types": "Checkpoint", "nsfw": "true", "limit": "8"})
        api_url = f"https://civitai.com/api/v1/models?{params}"
        try:
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read())
        except Exception as e:
            print(f"  ⚠ Civitai検索スキップ ({query}): {e}")
            continue

        for item in data.get("items", []):
            mname = item.get("name", "")
            for ver in item.get("modelVersions", []):
                bmodel = str(ver.get("baseModel", ""))
                if "Flux" not in bmodel and "flux" not in mname.lower():
                    continue
                vname = ver.get("name", "")
                for f in ver.get("files", []):
                    fname = str(f.get("name", ""))
                    if not fname.lower().endswith(".safetensors"):
                        continue
                    size_kb = float(f.get("sizeKB") or 0)
                    dl_url = f.get("downloadUrl") or f"https://civitai.com/api/download/models/{ver.get('id')}"
                    fp_tag = str((f.get("metadata") or {}).get("fp", "")).lower()
                    is_fp8_named = "fp8" in fname.lower() or "fp8" in vname.lower() or fp_tag == "fp8"

                    # 14.0GB〜20.5GB: All-in-One FP8 Checkpoint 最優先
                    if 14_000_000 <= size_kb <= 20_500_000:
                        score = 100 - q_idx * 10 + (5 if is_fp8_named else 0)
                        cands.append((score, f"{mname} [{vname}] ({fname})", dl_url))
                    # 10.0GB〜13.9GB: UNET-only FP8 次点
                    elif 10_000_000 <= size_kb < 14_000_000 and is_fp8_named:
                        score = 70 - q_idx * 10
                        cands.append((score, f"{mname} [{vname}] ({fname})", dl_url))

    cands.sort(key=lambda x: x[0], reverse=True)
    seen = set()
    uniq = []
    for sc, label, u in cands:
        if u not in seen:
            seen.add(u)
            uniq.append((sc, label, u))
    return uniq


def save_meta(info: dict) -> None:
    META_FILE.parent.mkdir(parents=True, exist_ok=True)
    META_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    UNET_DIR.mkdir(parents=True, exist_ok=True)
    civ_token = os.environ.get("CIVITAI_API_TOKEN", "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()

    # 既存チェック（本命モデルが既に正常配置されていればスキップ）
    if inspect_safetensors(TARGET_CKPT) == "checkpoint":
        save_meta({"mode": "checkpoint", "ckpt_name": TARGET_CKPT.name, "is_nsfw_finetune": True})
        print(f"  skip 本命NSFWモデル配置済: {TARGET_CKPT.name}")
        return 0

    if inspect_safetensors(TARGET_UNET) == "unet":
        parts = ensure_split_components(hf_token)
        if parts:
            save_meta({
                "mode": "unet", "unet_name": TARGET_UNET.name,
                "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                "is_nsfw_finetune": True,
            })
            print(f"  skip 本命NSFW UNET配置済: {TARGET_UNET.name}")
            return 0

    # Civitai API から本命NSFW実写Fluxモデルを検索・取得
    print("🔍 本命NSFW実写Fluxモデル(FP8)をCivitaiから探索中...")
    for _, label, dl_url in find_civitai_candidates(civ_token)[:5]:
        presigned = resolve_civitai_presigned(dl_url, civ_token)
        if not presigned:
            continue
        print(f"  ⬇ 本命モデル取得中: {label}")
        tmp_dest = CKPT_DIR / "_downloading_flux_nsfw.safetensors"
        if not aria2_download(presigned, tmp_dest):
            tmp_dest.unlink(missing_ok=True)
            continue
        kind = inspect_safetensors(tmp_dest)
        if kind == "checkpoint":
            shutil.move(str(tmp_dest), str(TARGET_CKPT))
            save_meta({"mode": "checkpoint", "ckpt_name": TARGET_CKPT.name, "is_nsfw_finetune": True, "label": label})
            print(f"✅ 本命NSFW Checkpoint配備完了: {label}")
            return 0
        if kind == "unet":
            print("  📦 UNET単体形式を検出。対応するCLIP/T5/VAEを自動補完します...")
            parts = ensure_split_components(hf_token)
            if parts:
                shutil.move(str(tmp_dest), str(TARGET_UNET))
                save_meta({
                    "mode": "unet", "unet_name": TARGET_UNET.name,
                    "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                    "is_nsfw_finetune": True, "label": label,
                })
                print(f"✅ 本命NSFW UNET＋分割エンコーダ配備完了: {label}")
                return 0
        tmp_dest.unlink(missing_ok=True)

    # フォールバック：公式 flux1-dev-fp8 (起動停止防止の最終保険)
    print("⚠ Civitai本命モデルが取得できなかったため、フォールバック(flux1-dev-fp8)を取得します")
    if inspect_safetensors(FALLBACK_CKPT) != "checkpoint":
        hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []
        if not aria2_download(FALLBACK_URL, FALLBACK_CKPT, hf_hdr) or inspect_safetensors(FALLBACK_CKPT) != "checkpoint":
            print("❌ 土台Fluxモデルの取得に失敗しました")
            return 1
    save_meta({"mode": "checkpoint", "ckpt_name": FALLBACK_CKPT.name, "is_nsfw_finetune": False})
    print(f"  OK フォールバック配備完了: {FALLBACK_CKPT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
