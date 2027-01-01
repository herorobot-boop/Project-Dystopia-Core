#!/usr/bin/env python3
"""実機のノード定義とコアファイル名を照合する（本命Flux Checkpoint/UNET両対応・内部ポート自動判別）。"""
import json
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
    return "http://127.0.0.1:18188"


BASE = _resolve_base()
META_FILE = Path("/workspace/ComfyUI/models/.active_flux.json")
spec = {}
if META_FILE.is_file():
    try:
        spec = json.loads(META_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass

NEEDED = {
    "UNETLoader": ["unet_name", "weight_dtype"],
    "CLIPLoader": ["clip_name", "type"],
    "VAELoader": ["vae_name"],
    "LoadImage": ["image"],
    "ImageToMask": ["image", "channel"],
    "VAEEncode": ["pixels", "vae"],
    "SetLatentNoiseMask": ["samples", "mask"],
    "LoraLoader": ["model", "clip", "lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["model", "lora_name", "strength_model"],
    "CLIPTextEncode": ["clip", "text"],
    "EmptySD3LatentImage": ["width", "height", "batch_size"],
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
    ("UNETLoader", "unet_name"): ["qwen_image_edit_2509_fp8_e4m3fn.safetensors"],
    ("CLIPLoader", "clip_name"): ["qwen_2.5_vl_7b_fp8_scaled.safetensors"],
    ("VAELoader", "vae_name"): ["qwen_image_vae.safetensors"],
    ("LoraLoader", "lora_name"): ["aidmaNSFWunlock-FLUX-V0.2.safetensors"],
}

if spec.get("mode") == "unet":
    NEEDED["DualCLIPLoader"] = ["clip_name1", "clip_name2", "type"]
    FILES[("UNETLoader", "unet_name")].append(spec["unet_name"])
    FILES[("VAELoader", "vae_name")].append(spec["vae"])
else:
    NEEDED["CheckpointLoaderSimple"] = ["ckpt_name"]
    ckpt_name = spec.get("ckpt_name", "fluxed_up_13.1_fp8.safetensors")
    if not (Path("/workspace/ComfyUI/models/checkpoints") / ckpt_name).exists():
        ckpt_name = "flux1-dev-fp8.safetensors"
    FILES[("CheckpointLoaderSimple", "ckpt_name")] = [ckpt_name]

OPTIONAL_FILES = {
    ("UNETLoader", "unet_name"): [
        "wan2.2_ti2v_5B_fp16.safetensors",
        "Wan2_2-TI2V-5B-Turbo_fp16.safetensors",
    ],
    ("CLIPLoader", "clip_name"): ["umt5_xxl_fp8_e4m3fn_scaled.safetensors"],
    ("VAELoader", "vae_name"): ["wan2.2_vae.safetensors"],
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
    s = info[cls].get("input", {})
    have = set(s.get("required", {})) | set(s.get("optional", {}))
    for name in inputs:
        if name not in have:
            print(f"❌ 入力名不一致: {cls}.{name}")
            bad += 1

for (cls, field), names in FILES.items():
    opts = info.get(cls, {}).get("input", {}).get("required", {}).get(field, [[]])[0]
    if isinstance(opts, list) and opts:
        for name in names:
            if name not in opts:
                print(f"❌ ファイル未認識: {cls}.{field} に {name}")
                bad += 1

for (cls, field), names in OPTIONAL_FILES.items():
    opts = info.get(cls, {}).get("input", {}).get("required", {}).get(field, [[]])[0]
    if isinstance(opts, list) and opts:
        for name in names:
            if name not in opts:
                warn += 1

if warn:
    print(f"💡 オンデマンド未取得モデル {warn} 件（メニュー選択時に自動取得）")
if bad:
    print(f"\n❌ コア不整合 {bad} 件")
    sys.exit(1)
print(f"✅ コア整合OK ({BASE})")
