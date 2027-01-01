#!/usr/bin/env python3
"""実機のノード定義とコアファイル名を照合する（内部ポート18188/8188自動判別・3段階起動対応）。"""
import os
import sys
from pathlib import Path
import requests


def _resolve_base() -> str:
    cands = []
    if os.environ.get("COMFY_URL"):
        cands.append(os.environ["COMFY_URL"].strip().rstrip("/"))
    uf = Path("/workspace/.comfy_url")
    if uf.is_file():
        u = uf.read_text(errors="ignore").strip().rstrip("/")
        if u:
            cands.append(u)
    cands.extend(["http://127.0.0.1:18188", "http://127.0.0.1:8188"])
    for u in dict.fromkeys(cands):
        try:
            r = requests.get(f"{u}/system_stats", timeout=3)
            if r.status_code == 200 and "devices" in r.json():
                return u
        except Exception:
            continue
    return cands[0] if cands else "http://127.0.0.1:18188"


BASE = _resolve_base()
CKPT_DIR = Path("/workspace/ComfyUI/models/checkpoints")
CKPTS = (
    "fluxed_up_13.1_fp8.safetensors",
    "fluxed_up_5.1_fp8.safetensors",
    "flux1-dev-fp8.safetensors",
)


def _pick_ckpt() -> str:
    for n in CKPTS:
        if (CKPT_DIR / n).exists():
            return n
    return CKPTS[-1]


NEEDED = {
    "UNETLoader": ["unet_name", "weight_dtype"],
    "CLIPLoader": ["clip_name", "type"],
    "VAELoader": ["vae_name"],
    "LoadImage": ["image"],
    "CheckpointLoaderSimple": ["ckpt_name"],
    "LoraLoader": ["model", "clip", "lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["model", "lora_name", "strength_model"],
    "CLIPTextEncode": ["clip", "text"],
    "EmptySD3LatentImage": ["width", "height", "batch_size"],
    "ImageScaleToTotalPixels": ["image", "upscale_method", "total_pixels"],
    "KSampler": [
        "model", "positive", "negative", "latent_image", "seed", "steps",
        "cfg", "sampler_name", "scheduler", "denoise",
    ],
    "VAEDecode": ["samples", "vae"],
    "VAEDecodeTiled": ["samples", "vae", "tile_size", "overlap"],
    "SaveImage": ["filename_prefix", "images"],
    "TextEncodeQwenImageEditPlus": ["clip", "prompt"],
    "Wan22ImageToVideoLatent": ["vae", "width", "height", "length", "batch_size", "start_image"],
    "ModelSamplingSD3": ["model", "shift"],
    "ModelSamplingAuraFlow": ["model", "shift"],
    "VHS_VideoCombine": ["images", "frame_rate", "filename_prefix", "format", "save_output"],
}

FILES = {
    ("UNETLoader", "unet_name"): [
        "qwen_image_edit_2509_fp8_e4m3fn.safetensors",
    ],
    ("CLIPLoader", "clip_name"): [
        "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    ],
    ("CheckpointLoaderSimple", "ckpt_name"): [_pick_ckpt()],
    ("VAELoader", "vae_name"): ["qwen_image_vae.safetensors"],
    ("LoraLoader", "lora_name"): [
        "aidmaNSFWunlock-FLUX-V0.2.safetensors",
        "MS_Nude_Style_Flux_V2.safetensors",
    ],
}

OPTIONAL_FILES = {
    ("UNETLoader", "unet_name"): [
        "wan2.2_ti2v_5B_fp16.safetensors",
        "Wan2_2-TI2V-5B-Turbo_fp16.safetensors",
        "qwen_image_edit_2511_fp8mixed.safetensors",
    ],
    ("CLIPLoader", "clip_name"): [
        "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    ],
    ("VAELoader", "vae_name"): [
        "wan2.2_vae.safetensors",
    ],
    ("LoraLoaderModelOnly", "lora_name"): [
        "Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors",
        "Hyper-FLUX.1-dev-8steps-lora.safetensors",
    ],
}

bad = 0
warn = 0
try:
    info = requests.get(f"{BASE}/object_info", timeout=120).json()
except Exception as e:
    print(f"object_info 取得失敗 ({BASE}):", e)
    sys.exit(1)

for cls, inputs in NEEDED.items():
    if cls not in info:
        print(f"❌ ノード無し: {cls}")
        bad += 1
        continue
    spec = info[cls].get("input", {})
    have = set(spec.get("required", {})) | set(spec.get("optional", {}))
    for name in inputs:
        if name not in have:
            print(f"❌ 入力名不一致: {cls}.{name}")
            bad += 1
    if cls == "CLIPLoader":
        types = spec.get("required", {}).get("type", [None])[0]
        for want in ("qwen_image", "wan"):
            if types and want not in types:
                print(f"❌ CLIPLoader に type={want} が無い")
                bad += 1
    if cls == "TextEncodeQwenImageEditPlus" and len(info[cls].get("output", [])) < 1:
        print("❌ TextEncodeQwenImageEditPlus の出力が無い")
        bad += 1


def check_files(mapping: dict, fatal: bool) -> None:
    global bad, warn
    for (cls, field), names in mapping.items():
        spec = info.get(cls, {}).get("input", {})
        opts = spec.get("required", {}).get(field, [[]])[0]
        if not isinstance(opts, list):
            continue
        for name in names:
            if opts and name not in opts:
                if fatal:
                    print(f"❌ ファイル未認識: {cls}.{field} に {name}")
                    bad += 1
                else:
                    warn += 1


check_files(FILES, True)
check_files(OPTIONAL_FILES, False)

if warn:
    print(f"💡 オンデマンド未取得モデル {warn} 件（メニュー選択時に自動取得）")
if bad:
    print(f"\n❌ コア不整合 {bad} 件")
    sys.exit(1)
print(f"✅ コア整合OK ({BASE})")
