#!/usr/bin/env python3
"""config/nsfw_model.txt の固定IDから本命NSFW実写Fluxモデル(.safetensors)と補助LoRAを配備する。
- civitai.red / civitai.com の両ドメインで自動フェイルオーバー
- バージョン内のファイル一覧から GGUF / NF4 / INT8 を除外し .safetensors のみを厳密選択
- 万一 version_id に Model ID が入力された場合も該当モデルの対応 .safetensors バージョンを自動解決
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
TARGET_REALISM_LORA = LORA_DIR / "custom_realism_flux.safetensors"
TARGET_NSFW_LORA = LORA_DIR / "custom_nsfw_flux.safetensors"
FALLBACK_CKPT = CKPT_DIR / "flux1-dev-fp8.safetensors"
FALLBACK_URL = "https://huggingface.co/Comfy-Org/flux1-dev/resolve/main/flux1-dev-fp8.safetensors"

CIVITAI_HOSTS = ("https://civitai.red", "https://civitai.com")
BAD_QUANT_TOKENS = ("gguf", "nf4", "int8", "svdquant", "4bit", ".zip")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_conf() -> dict[str, str]:
    out = {
        "version_id": os.environ.get("NSFW_VERSION_ID", "").strip(),
        "hf_url": os.environ.get("NSFW_HF_URL", "").strip(),
        "realism_lora_version_id": os.environ.get("REALISM_LORA_VERSION_ID", "").strip(),
        "realism_lora_strength": "0.38",
        "nsfw_lora_version_id": os.environ.get("NSFW_LORA_VERSION_ID", "").strip(),
        "nsfw_lora_strength": "0.50",
    }
    if CONF_FILE.is_file():
        for line in CONF_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k in ("realism_lora_strength", "nsfw_lora_strength") and v:
                out[k] = v
            elif v and not out.get(k):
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


def _api_json(path: str, token: str) -> dict | None:
    headers = {"User-Agent": "Mozilla/5.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for host in CIVITAI_HOSTS:
        try:
            req = urllib.request.Request(f"{host}{path}", headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except Exception:
            continue
    return None


def _pick_safetensor_file(files: list[dict], is_lora: bool = False) -> tuple[str, str] | None:
    """(downloadUrl, fileName) を返す。GGUF / NF4 / INT8 は除外する。"""
    good: list[tuple[int, str, str]] = []
    for f in files:
        fname = str(f.get("name") or "")
        low = fname.lower()
        if not low.endswith(".safetensors"):
            continue
        if any(bad in low for bad in BAD_QUANT_TOKENS):
            continue
        dl = str(f.get("downloadUrl") or "")
        if not dl:
            continue
        size_kb = float(f.get("sizeKB") or 0)
        if not is_lora and size_kb < 5_000_000:
            continue
        # FP8 表記または Primary 指定を優先しつつ FP16/BF16 も許可
        score = 10
        if "fp8" in low:
            score += 5
        if f.get("primary"):
            score += 3
        good.append((score, dl, fname))
    if not good:
        return None
    good.sort(key=lambda x: x[0], reverse=True)
    return good[0][1], good[0][2]


def _resolve_redirect(raw_dl_url: str, token: str) -> str | None:
    parsed = urllib.parse.urlparse(raw_dl_url)
    path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    opener = urllib.request.build_opener(_NoRedirect)

    for host in CIVITAI_HOSTS:
        candidate = f"{host}{path_q}"
        if token and "token=" not in candidate:
            sep = "&" if "?" in candidate else "?"
            candidate = f"{candidate}{sep}token={urllib.parse.quote(token)}"
        req = urllib.request.Request(candidate, headers={"User-Agent": "Mozilla/5.0"})
        try:
            resp = opener.open(req, timeout=25)
            ctype = resp.headers.get("Content-Type", "")
            if "text/html" in ctype or "application/json" in ctype:
                continue
            return candidate
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                if loc:
                    return loc
            continue
        except Exception:
            continue
    return None


def resolve_civitai_asset(raw_id: str, token: str, is_lora: bool = False) -> tuple[str, str] | None:
    """(署名付き実ダウンロードURL, 識別ラベル) を返す。"""
    num_id = "".join(ch for ch in raw_id if ch.isdigit())
    if not num_id:
        return None

    # 1. 正規の modelVersionId として照会
    v_data = _api_json(f"/api/v1/model-versions/{num_id}", token)
    if v_data and v_data.get("files"):
        picked = _pick_safetensor_file(v_data["files"], is_lora=is_lora)
        if picked:
            presigned = _resolve_redirect(picked[0], token)
            if presigned:
                return presigned, f"{picked[1]} (v_id={num_id})"
        print(f"  ⚠ Version ID {num_id} 内に互換 .safetensors が見つかりません（GGUF/INT8のみの可能性があります）")

    # 2. うっかり Model ID が指定されていた場合の自動解決
    m_data = _api_json(f"/api/v1/models/{num_id}", token)
    if m_data and m_data.get("modelVersions"):
        versions = m_data["modelVersions"]
        # SFW専用表記でないバージョンを優先走査
        ordered = sorted(
            versions,
            key=lambda v: (1 if "sfw" in str(v.get("name", "")).lower() else 0),
        )
        for ver in ordered:
            bmodel = str(ver.get("baseModel") or "")
            if "Flux" not in bmodel and "flux" not in str(m_data.get("name", "")).lower():
                continue
            picked = _pick_safetensor_file(ver.get("files") or [], is_lora=is_lora)
            if picked:
                presigned = _resolve_redirect(picked[0], token)
                if presigned:
                    vid_resolved = ver.get("id")
                    print(f"  💡 Model ID {num_id} から互換バージョン version_id={vid_resolved} ({picked[1]}) を自動選択しました")
                    return presigned, f"{picked[1]} (v_id={vid_resolved})"

    # 3. APIメタデータ非公開時の直接ダウンロードエンドポイント試行
    direct = _resolve_redirect(f"https://civitai.red/api/download/models/{num_id}?type=Model&format=SafeTensor", token)
    if direct:
        return direct, f"civitai_v{num_id}"

    print(f"  ⚠ Civitai ID={num_id} の解決失敗（CIVITAI_API_TOKEN とアカウントのNSFW閲覧設定を確認してください）")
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


def fetch_optional_lora(raw_id: str, strength_str: str, target_path: Path, meta_key: str, civ_token: str) -> dict:
    if not raw_id:
        return {}
    try:
        strength = float(strength_str)
    except ValueError:
        strength = 0.40
    if inspect_safetensors(target_path, min_bytes=4_000_000) is not None:
        return {meta_key: target_path.name, f"{meta_key}_strength": strength}
    resolved = resolve_civitai_asset(raw_id, civ_token, is_lora=True)
    if resolved and aria2_download(resolved[0], target_path) and inspect_safetensors(target_path, min_bytes=4_000_000):
        print(f"  ✅ 追加LoRA配備完了: {resolved[1]} -> {target_path.name}")
        return {meta_key: target_path.name, f"{meta_key}_strength": strength}
    target_path.unlink(missing_ok=True)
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

    lora_meta: dict = {}
    lora_meta.update(fetch_optional_lora(
        conf.get("realism_lora_version_id", ""), conf.get("realism_lora_strength", "0.38"),
        TARGET_REALISM_LORA, "realism_lora", civ_token,
    ))
    lora_meta.update(fetch_optional_lora(
        conf.get("nsfw_lora_version_id", ""), conf.get("nsfw_lora_strength", "0.50"),
        TARGET_NSFW_LORA, "nsfw_lora", civ_token,
    ))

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
            print(f"⬇ Civitai指定ID ({vid}) から本命NSFW実写モデル(.safetensors)を解決中...")
            resolved = resolve_civitai_asset(vid, civ_token, is_lora=False)
            if resolved:
                dl_url, label = resolved
        elif hf_url:
            print("⬇ 固定HF URL から本命NSFW実写モデルを取得中...")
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
                print(f"✅ 本命NSFW Checkpoint配備完了: {label}")
                return 0
            if kind == "unet":
                print(f"  📦 UNET単体形式を検出 ({label})。対応するCLIP/T5/VAEを自動補完中...")
                parts = ensure_split_components(hf_token)
                if parts:
                    shutil.move(str(tmp_dest), str(TARGET_UNET))
                    save_meta({
                        "mode": "unet", "unet_name": TARGET_UNET.name,
                        "clip_l": parts[0], "t5": parts[1], "vae": parts[2],
                        "is_nsfw_finetune": True, "source": label, **lora_meta,
                    })
                    print(f"✅ 本命NSFW UNET＋分割エンコーダ配備完了: {label}")
                    return 0
        tmp_dest.unlink(missing_ok=True)
        print("⚠ 指定された本命モデルの取得に失敗したため、flux1-dev-fp8 にフォールバックします")
    else:
        print("💡 config/nsfw_model.txt が空欄のため素の flux1-dev-fp8 を配備します（本命化は version_id= を記入）")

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
