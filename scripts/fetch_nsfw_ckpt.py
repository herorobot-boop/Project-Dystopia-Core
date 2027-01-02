#!/usr/bin/env python3
"""config/nsfw_model.txt (または環境変数 NSFW_VERSION_ID / NSFW_HF_URL) の固定指定から本命NSFW実写Fluxモデルを配備する。
曖昧な名前検索は一切行わず、未設定時は公開 flux1-dev-fp8 にフォールバックする。
"""
import json
import os
import shutil
import struct
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path("/workspace/Project-Dystopia-Core")
CONF_FILE = ROOT / "config" / "nsfw_model.txt"
COMFY_MODELS = Path("/workspace/ComfyUI/models")
CKPT_DIR = COMFY_MODELS / "checkpoints"
UNET_DIR = COMFY_MODELS / "diffusion_models"
LORA_DIR = COMFY_MODELS / "loras"
TE_DIR = COMFY_MODELS / "text_encoders"
VAE_DIR = COMFY_MODELS / "vae"
META_FILE = COMFY_MODELS / ".active_flux.json"

TARGET_CKPT = CKPT_DIR / "fluxed_up_13.1_fp8.safetensors"
TARGET_UNET = UNET_DIR / "flux_nsfw_unet_fp8.safetensors"
TARGET_LORA = LORA_DIR / "custom_realism_flux.safetensors"
FALLBACK_CKPT = CKPT_DIR / "flux1-dev-fp8.safetensors"
FALLBACK_URL = "https://huggingface.co/Comfy-Org/flux1-dev/resolve/main/flux1-dev-fp8.safetensors"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_conf() -> dict[str, str]:
    out = {
        "version_id": os.environ.get("NSFW_VERSION_ID", "").strip(),
        "hf_url": os.environ.get("NSFW_HF_URL", "").strip(),
        "realism_lora_version_id": os.environ.get("REALISM_LORA_VERSION_ID", "").strip(),
        "realism_lora_strength": "0.40",
    }
    if CONF_FILE.is_file():
        for line in CONF_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if v and not out.get(k):
                out[k] = v
            elif k == "realism_lora_strength" and v:
                out[k] = v
    return out


def inspect_safetensors(path: Path, min_bytes: int = 1_000_000_000) -> str | None:
    if not path.is_file() or path.stat().st_size < min_bytes:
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
        "aria2c", "-c", "-x8", "-s8", "-k1M",
        "--file-allocation=none", "--max-tries=6", "--retry-wait=8",
        "--console-log-level=warn", "--summary-interval=0",
        "-d", str(dest.parent), "-o", dest.name,
    ]
    for h in headers or []:
        cmd.append(f"--header={h}")
    cmd.append(url)
    return subprocess.run(cmd, check=False).returncode == 0


def resolve_civitai_presigned(version_id: str, token: str) -> str | None:
    vid = "".join(ch for ch in version_id if ch.isdigit())
    if not vid:
        return None
    base_url = f"https://civitai.com/api/download/models/{vid}"
    url = f"{base_url}?token={urllib.parse.quote(token)}" if token else base_url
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
            return e.headers.get("Location")
        print(f"  ⚠ Civitai HTTP {e.code} (version_id={vid})。CIVITAI_API_TOKEN と Version ID を確認してください")
        return None
    except Exception as e:
        print(f"  ⚠ Civitai接続エラー: {e}")
        return None


def ensure_split_components(hf_token: str) -> tuple[str, str, str] | None:
    TE_DIR.mkdir(parents=True, exist_ok=True)
    VAE_DIR.mkdir(parents=True, exist_ok=True)
    hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []

    clip_dest = TE_DIR / "clip_l.safetensors"
    if not clip_dest.is_file() or clip_dest.stat().st_size < 100_000_000:
        if not aria2_download("https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/clip_l.safetensors", clip_dest, hf_hdr):
            return None

    t5_dest = TE_DIR / "t5xxl_fp8_e4m3fn_scaled.safetensors"
    if not t5_dest.is_file() or t5_dest.stat().st_size < 2_000_000_000:
        if not aria2_download("https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/t5xxl_fp8_e4m3fn_scaled.safetensors", t5_dest, hf_hdr):
            return None

    vae_dest = VAE_DIR / "flux_ae.safetensors"
    if not vae_dest.is_file() or vae_dest.stat().st_size < 100_000_000:
        vae_ok = False
        for v_url in (
            "https://huggingface.co/Comfy-Org/Lumina_Image_2.0_Repackaged/resolve/main/split_files/vae/ae.safetensors",
            "https://huggingface.co/black-forest-labs/FLUX.1-schnell/resolve/main/ae.safetensors",
            "https://huggingface.co/lovis93/testllm/resolve/main/ae.safetensors",
        ):
            if aria2_download(v_url, vae_dest, hf_hdr) and vae_dest.is_file() and vae_dest.stat().st_size > 100_000_000:
                vae_ok = True
                break
        if not vae_ok:
            return None

    return clip_dest.name, t5_dest.name, vae_dest.name


def maybe_fetch_realism_lora(conf: dict[str, str], civ_token: str) -> dict:
    l_vid = conf.get("realism_lora_version_id", "").strip()
    if not l_vid:
        return {}
    try:
        strength = float(conf.get("realism_lora_strength", "0.40"))
    except ValueError:
        strength = 0.40
    if inspect_safetensors(TARGET_LORA, min_bytes=5_000_000) is not None:
        return {"realism_lora": TARGET_LORA.name, "realism_lora_strength": strength}
    presigned = resolve_civitai_presigned(l_vid, civ_token)
    if presigned and aria2_download(presigned, TARGET_LORA) and inspect_safetensors(TARGET_LORA, min_bytes=5_000_000):
        print(f"  ✅ 追加リアリズムLoRA配備完了 (version_id={l_vid})")
        return {"realism_lora": TARGET_LORA.name, "realism_lora_strength": strength}
    TARGET_LORA.unlink(missing_ok=True)
    return {}


def save_meta(info: dict) -> None:
    META_FILE.parent.mkdir(parents=True, exist_ok=True)
    META_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    UNET_DIR.mkdir(parents=True, exist_ok=True)
    LORA_DIR.mkdir(parents=True, exist_ok=True)
    civ_token = os.environ.get("CIVITAI_API_TOKEN", "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    conf = read_conf()
    lora_meta = maybe_fetch_realism_lora(conf, civ_token)

    vid = conf.get("version_id", "")
    hf_url = conf.get("hf_url", "")

    if vid or hf_url:
        if inspect_safetensors(TARGET_CKPT) == "checkpoint":
            save_meta({"mode": "checkpoint", "ckpt_name": TARGET_CKPT.name, "is_nsfw_finetune": True, **lora_meta})
            print(f"  skip 本命NSFWモデル配置済: {TARGET_CKPT.name}")
            return 0
        if inspect_safetensors(TARGET_UNET) == "unet":
            parts = ensure_split_components(hf_token)
            if parts:
                save_meta({
                    "mode": "unet", "unet_name": TARGET_UNET.name,
                    "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                    "is_nsfw_finetune": True, **lora_meta,
                })
                print(f"  skip 本命NSFW UNET配置済: {TARGET_UNET.name}")
                return 0

        dl_url = None
        dl_headers: list[str] = []
        label = ""
        if vid:
            print(f"⬇ Civitai固定Version ID ({vid}) から本命NSFW実写モデルを取得中...")
            dl_url = resolve_civitai_presigned(vid, civ_token)
            label = f"civitai_v{vid}"
        elif hf_url:
            print(f"⬇ 固定HF URL から本命NSFW実写モデルを取得中...")
            dl_url = hf_url
            if hf_token:
                dl_headers = [f"Authorization: Bearer {hf_token}"]
            label = hf_url.rsplit("/", 1)[-1]

        tmp_dest = CKPT_DIR / "_downloading_fixed_flux.safetensors"
        if dl_url and aria2_download(dl_url, tmp_dest, dl_headers):
            kind = inspect_safetensors(tmp_dest)
            if kind == "checkpoint":
                shutil.move(str(tmp_dest), str(TARGET_CKPT))
                save_meta({"mode": "checkpoint", "ckpt_name": TARGET_CKPT.name, "is_nsfw_finetune": True, "source": label, **lora_meta})
                print(f"✅ 本命NSFW Checkpoint配備完了 ({label})")
                return 0
            if kind == "unet":
                print("  📦 UNET単体形式を検出。対応するCLIP/T5/VAEを自動補完中...")
                parts = ensure_split_components(hf_token)
                if parts:
                    shutil.move(str(tmp_dest), str(TARGET_UNET))
                    save_meta({
                        "mode": "unet", "unet_name": TARGET_UNET.name,
                        "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                        "is_nsfw_finetune": True, "source": label, **lora_meta,
                    })
                    print(f"✅ 本命NSFW UNET＋分割エンコーダ配備完了 ({label})")
                    return 0
        tmp_dest.unlink(missing_ok=True)
        print("⚠ 指定された固定モデルの取得に失敗したため、flux1-dev-fp8 にフォールバックします")
    else:
        print("💡 config/nsfw_model.txt が未設定のため素の flux1-dev-fp8 を配備します（本命モデル化は version_id= を記入）")

    if inspect_safetensors(FALLBACK_CKPT) != "checkpoint":
        hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []
        if not aria2_download(FALLBACK_URL, FALLBACK_CKPT, hf_hdr) or inspect_safetensors(FALLBACK_CKPT) != "checkpoint":
            print("❌ フォールバック flux1-dev-fp8 の取得に失敗しました")
            return 1
    save_meta({"mode": "checkpoint", "ckpt_name": FALLBACK_CKPT.name, "is_nsfw_finetune": False, **lora_meta})
    print(f"  OK 配備完了: {FALLBACK_CKPT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
