#!/usr/bin/env python3
"""本命NSFW実写Flux（Checkpoint/UNET両対応）および Qwen-Image 20B を固定URLから安全調達する。
- HFミラー優先（/blob/ が混ざっていても自動で /resolve/ へ正規化）
- ヘッダ解析で Checkpoint / UNET / LoRA を自動判別し、UNETなら diffusion_models/ 配置＋CLIP/T5/VAEを補完
- Civitai LoRA は Authorization ヘッダ＋非追従リダイレクト＋?fileId= で狙い撃ち
- --qwen 指定時は Qwen-Image 20B FP8 をオンデマンド取得し、未認識ならComfyUIを再読込
"""
import argparse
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
TARGET_REALISM_LORA = LORA_DIR / "custom_realism_flux.safetensors"
TARGET_NSFW_LORA = LORA_DIR / "custom_nsfw_flux.safetensors"
FALLBACK_CKPT = CKPT_DIR / "flux1-dev-fp8.safetensors"
FALLBACK_URL = "https://huggingface.co/Comfy-Org/flux1-dev/resolve/main/flux1-dev-fp8.safetensors"

DEFAULT_QWEN_UNET = "qwen_image_fp8_e4m3fn.safetensors"
DEFAULT_QWEN_URL = "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/resolve/main/split_files/diffusion_models/qwen_image_fp8_e4m3fn.safetensors"
CIVITAI_HOSTS = ("https://civitai.red", "https://civitai.com")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_conf() -> dict[str, str]:
    out = {
        "hf_url": os.environ.get("NSFW_HF_URL", "").strip(),
        "hf_url_fallback": "",
        "version_id": os.environ.get("NSFW_VERSION_ID", "").strip(),
        "realism_lora_version_id": os.environ.get("REALISM_LORA_VERSION_ID", "").strip(),
        "realism_lora_file_id": os.environ.get("REALISM_LORA_FILE_ID", "").strip(),
        "realism_lora_strength": "0.30",
        "nsfw_lora_version_id": os.environ.get("NSFW_LORA_VERSION_ID", "").strip(),
        "nsfw_lora_file_id": os.environ.get("NSFW_LORA_FILE_ID", "").strip(),
        "nsfw_lora_strength": "0.50",
        "qwen_unet": DEFAULT_QWEN_UNET,
        "qwen_hf_url": DEFAULT_QWEN_URL,
        "qwen_lora": "",
        "qwen_lora_hf_url": "",
        "qwen_lora_strength": "0.65",
    }
    if CONF_FILE.is_file():
        for line in CONF_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k in ("realism_lora_strength", "nsfw_lora_strength", "qwen_lora_strength") and v:
                out[k] = v
            elif v and not out.get(k):
                out[k] = v
            elif k in ("qwen_unet", "qwen_hf_url") and v:
                out[k] = v
    return out


def normalize_hf_url(url: str) -> str:
    u = url.strip()
    if "huggingface.co/" in u and "/blob/" in u:
        u = u.replace("/blob/", "/resolve/", 1)
    return u


def inspect_safetensors(path: Path, min_bytes: int = 1_000_000) -> str | None:
    """先頭ヘッダのみ解析し 'checkpoint' / 'unet' / 'lora' / None(破損・HTML) を返す。"""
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

    keys = [k for k in meta if k != "__metadata__"]
    if not keys:
        return None
    if any("lora_down" in k or "lora_up" in k or ".lora_A." in k or ".lora_B." in k for k in keys):
        return "lora"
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


def probe_http(url: str, headers: list[str] | None = None) -> str:
    cmd = ["curl", "-sL", "-r", "0-0", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "25"]
    for h in headers or []:
        cmd.extend(["-H", h])
    cmd.append(url)
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()[-3:]


def resolve_civitai_presigned(version_id: str, file_id: str, token: str) -> str | None:
    vid = "".join(ch for ch in version_id if ch.isdigit())
    fid = "".join(ch for ch in file_id if ch.isdigit())
    if not vid:
        return None
    opener = urllib.request.build_opener(_NoRedirect)
    q = "type=Model&format=SafeTensor"
    if fid:
        q += f"&fileId={fid}"

    for host in CIVITAI_HOSTS:
        url = f"{host}/api/download/models/{vid}?{q}"
        hdrs = {"User-Agent": "Mozilla/5.0", "Referer": f"{host}/"}
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        for try_url in (url, f"{url}&token={urllib.parse.quote(token)}" if token else ""):
            if not try_url:
                continue
            req = urllib.request.Request(try_url, headers=hdrs)
            try:
                resp = opener.open(req, timeout=25)
                ctype = resp.headers.get("Content-Type", "")
                if "text/html" in ctype or "application/json" in ctype:
                    continue
                return try_url
            except urllib.error.HTTPError as e:
                if e.code in (301, 302, 303, 307, 308):
                    loc = e.headers.get("Location")
                    if loc:
                        return loc
                continue
            except Exception:
                continue
    return None


def ensure_split_components(hf_token: str) -> tuple[str, str, str] | None:
    """UNET単体Fluxモデル用に clip_l / t5xxl_fp8 / flux_ae を自動確保する。"""
    TE_DIR.mkdir(parents=True, exist_ok=True)
    VAE_DIR.mkdir(parents=True, exist_ok=True)
    hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []

    clip_dest = TE_DIR / "clip_l.safetensors"
    if not clip_dest.is_file() or clip_dest.stat().st_size < 100_000_000:
        print("  ⬇ UNET補完: clip_l.safetensors")
        if not aria2_download("https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/clip_l.safetensors", clip_dest, hf_hdr):
            return None

    t5_dest = TE_DIR / "t5xxl_fp8_e4m3fn_scaled.safetensors"
    if not t5_dest.is_file() or t5_dest.stat().st_size < 2_000_000_000:
        print("  ⬇ UNET補完: t5xxl_fp8_e4m3fn_scaled.safetensors")
        if not aria2_download("https://huggingface.co/comfyanonymous/flux_text_encoders/resolve/main/t5xxl_fp8_e4m3fn_scaled.safetensors", t5_dest, hf_hdr):
            return None

    vae_dest = VAE_DIR / "flux_ae.safetensors"
    if not vae_dest.is_file() or vae_dest.stat().st_size < 100_000_000:
        print("  ⬇ UNET補完: flux_ae.safetensors")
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


def fetch_optional_lora(vid: str, fid: str, strength_str: str, dest: Path, key: str, civ_token: str) -> dict:
    if not vid:
        return {}
    try:
        st = float(strength_str)
    except ValueError:
        st = 0.30
    if inspect_safetensors(dest, min_bytes=4_000_000) == "lora":
        print(f"  skip 追加LoRA配置済: {dest.name}")
        return {key: dest.name, f"{key}_strength": st}

    presigned = resolve_civitai_presigned(vid, fid, civ_token)
    if not presigned:
        print(f"  ⚠ 追加LoRA解決失敗 (vid={vid}, fid={fid}) → 続行")
        return {}
    tmp = dest.with_suffix(".part")
    print(f"  ⬇ 追加LoRA取得中: {dest.name} (vid={vid}, fid={fid})")
    if aria2_download(presigned, tmp) and inspect_safetensors(tmp, min_bytes=4_000_000) == "lora":
        shutil.move(str(tmp), str(dest))
        print(f"  ✅ 追加LoRA配備完了: {dest.name} (strength={st})")
        return {key: dest.name, f"{key}_strength": st}
    tmp.unlink(missing_ok=True)
    print(f"  ⚠ 追加LoRA取得/検証失敗 ({dest.name}) → 続行")
    return {}


def ensure_qwen_engine(conf: dict[str, str], hf_token: str) -> int:
    """Qwen-Image 20B FP8 UNET と任意LoRAをオンデマンド取得し、未認識ならComfyUIを再読込する。"""
    UNET_DIR.mkdir(parents=True, exist_ok=True)
    LORA_DIR.mkdir(parents=True, exist_ok=True)
    hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []

    unet_name = conf.get("qwen_unet") or DEFAULT_QWEN_UNET
    unet_url = normalize_hf_url(conf.get("qwen_hf_url") or DEFAULT_QWEN_URL)
    dest = UNET_DIR / unet_name
    downloaded = False

    if inspect_safetensors(dest, min_bytes=5_000_000_000) in ("unet", "checkpoint"):
        print(f"  skip Qwen-Image UNET配置済: {unet_name}")
    else:
        code = probe_http(unet_url, hf_hdr)
        if code not in ("200", "206"):
            print(f"❌ Qwen-Image URL応答異常 ({code}): {unet_url}")
            return 1
        print(f"📦 [オンデマンド] Qwen-Image 20B FP8 を取得中: {unet_name}")
        tmp = dest.with_suffix(".part")
        if not aria2_download(unet_url, tmp, hf_hdr) or inspect_safetensors(tmp, min_bytes=5_000_000_000) is None:
            tmp.unlink(missing_ok=True)
            print("❌ Qwen-Image 20B の取得または検証に失敗しました")
            return 1
        shutil.move(str(tmp), str(dest))
        downloaded = True
        print(f"✅ Qwen-Image 20B 配備完了: {unet_name}")

    qlora_name = conf.get("qwen_lora", "").strip()
    qlora_url = normalize_hf_url(conf.get("qwen_lora_hf_url", ""))
    if qlora_name and qlora_url:
        ldest = LORA_DIR / qlora_name
        if inspect_safetensors(ldest, min_bytes=4_000_000) != "lora":
            tmp = ldest.with_suffix(".part")
            if aria2_download(qlora_url, tmp, hf_hdr) and inspect_safetensors(tmp, min_bytes=4_000_000) == "lora":
                shutil.move(str(tmp), str(ldest))
                downloaded = True
                print(f"✅ Qwen-Image LoRA配備完了: {qlora_name}")
            else:
                tmp.unlink(missing_ok=True)

    # ComfyUIが稼働中かつ新モデル未認識なら再読込
    if downloaded:
        url_file = Path("/workspace/.comfy_url")
        comfy_url = url_file.read_text(errors="ignore").strip() if url_file.is_file() else "http://127.0.0.1:18188"
        try:
            with urllib.request.urlopen(f"{comfy_url}/object_info/UNETLoader", timeout=10) as r:
                opts = json.loads(r.read())["UNETLoader"]["input"]["required"]["unet_name"][0]
            if unet_name not in opts:
                print("🔄 追加した Qwen-Image をComfyUIに認識させるため再読込します...")
                subprocess.run(["bash", str(ROOT / "scripts" / "boot_omega.sh"), "--reload-only"], check=False)
        except Exception:
            pass
    return 0


def save_meta(info: dict) -> None:
    META_FILE.parent.mkdir(parents=True, exist_ok=True)
    META_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qwen", action="store_true", help="Qwen-Image 20B FP8 をオンデマンド確保する")
    a = ap.parse_args()

    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    UNET_DIR.mkdir(parents=True, exist_ok=True)
    LORA_DIR.mkdir(parents=True, exist_ok=True)

    civ_token = (os.environ.get("CIVITAI_API_TOKEN") or os.environ.get("CIVITAI_TOKEN") or "").strip()
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    hf_hdr = [f"Authorization: Bearer {hf_token}"] if hf_token else []
    conf = read_conf()

    if a.qwen:
        return ensure_qwen_engine(conf, hf_token)

    lora_meta: dict = {}
    lora_meta.update(fetch_optional_lora(
        conf.get("realism_lora_version_id", ""), conf.get("realism_lora_file_id", ""),
        conf.get("realism_lora_strength", "0.30"), TARGET_REALISM_LORA, "realism_lora", civ_token,
    ))
    lora_meta.update(fetch_optional_lora(
        conf.get("nsfw_lora_version_id", ""), conf.get("nsfw_lora_file_id", ""),
        conf.get("nsfw_lora_strength", "0.50"), TARGET_NSFW_LORA, "nsfw_lora", civ_token,
    ))

    # 既存チェック（本命モデルが既に配備済みならスキップ）
    if inspect_safetensors(TARGET_CKPT, min_bytes=5_000_000_000) == "checkpoint":
        save_meta({"mode": "checkpoint", "base_engine": "flux", "ckpt_name": TARGET_CKPT.name, "is_nsfw_finetune": True, **lora_meta})
        print(f"  skip 本命NSFW Checkpoint配置済: {TARGET_CKPT.name}")
        return 0
    if inspect_safetensors(TARGET_UNET, min_bytes=5_000_000_000) == "unet":
        parts = ensure_split_components(hf_token)
        if parts:
            save_meta({
                "mode": "unet", "base_engine": "flux", "unet_name": TARGET_UNET.name,
                "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                "is_nsfw_finetune": True, **lora_meta,
            })
            print(f"  skip 本命NSFW UNET配置済: {TARGET_UNET.name}")
            return 0

    # HFミラー優先 → 予備HFミラー → Civitai固定ID の順で試行
    candidates: list[tuple[str, str, list[str]]] = []
    for k in ("hf_url", "hf_url_fallback"):
        u = normalize_hf_url(conf.get(k, ""))
        if u:
            candidates.append((u.rsplit("/", 1)[-1], u, hf_hdr))
    if conf.get("version_id"):
        c_url = resolve_civitai_presigned(conf["version_id"], "", civ_token)
        if c_url:
            candidates.append((f"civitai_v{conf['version_id']}", c_url, []))

    tmp_dest = CKPT_DIR / "_downloading_nsfw_flux.part"
    for label, url, hdrs in candidates:
        code = probe_http(url, hdrs)
        if code not in ("200", "206"):
            print(f"  ✗ HTTP {code} スキップ: {label}")
            continue
        print(f"  ⬇ 本命モデル取得中: {label}")
        tmp_dest.unlink(missing_ok=True)
        if not aria2_download(url, tmp_dest, hdrs):
            tmp_dest.unlink(missing_ok=True)
            continue
        kind = inspect_safetensors(tmp_dest, min_bytes=5_000_000_000)
        if kind == "checkpoint":
            shutil.move(str(tmp_dest), str(TARGET_CKPT))
            save_meta({
                "mode": "checkpoint", "base_engine": "flux",
                "ckpt_name": TARGET_CKPT.name, "source": label,
                "is_nsfw_finetune": True, **lora_meta,
            })
            print(f"✅ 本命NSFW Checkpoint配備完了: {label}")
            return 0
        if kind == "unet":
            print(f"  📦 UNET単体形式(12GB級)を検出: {label} → CLIP/T5/VAEを自動補完します")
            parts = ensure_split_components(hf_token)
            if parts:
                shutil.move(str(tmp_dest), str(TARGET_UNET))
                save_meta({
                    "mode": "unet", "base_engine": "flux",
                    "unet_name": TARGET_UNET.name, "source": label,
                    "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                    "is_nsfw_finetune": True, **lora_meta,
                })
                print(f"✅ 本命NSFW UNET＋分割エンコーダ配備完了: {label}")
                return 0
        print(f"  ✗ ヘッダ不正(kind={kind}) スキップ: {label}")
        tmp_dest.unlink(missing_ok=True)

    # 最終フォールバック: 公開 flux1-dev-fp8
    print("⚠ 本命モデルが取得できなかったため flux1-dev-fp8 へフォールバックします")
    if inspect_safetensors(FALLBACK_CKPT, min_bytes=5_000_000_000) != "checkpoint":
        if not aria2_download(FALLBACK_URL, FALLBACK_CKPT, hf_hdr) or inspect_safetensors(FALLBACK_CKPT, min_bytes=5_000_000_000) != "checkpoint":
            print("❌ 土台Fluxモデルを確保できませんでした")
            return 1
    save_meta({
        "mode": "checkpoint", "base_engine": "flux",
        "ckpt_name": FALLBACK_CKPT.name, "is_nsfw_finetune": False, **lora_meta,
    })
    print(f"  OK フォールバック配備完了: {FALLBACK_CKPT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
