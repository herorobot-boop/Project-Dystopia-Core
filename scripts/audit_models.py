#!/usr/bin/env python3
import re
import sys
from pathlib import Path

ROOTS = [Path("/workspace/ComfyUI/models"), Path("/workspace/models")]
pat = re.compile(r'["\']([A-Za-z0-9_.\-]+\.(?:safetensors|gguf|pt|pth|bin))["\']')
bad = set()

ALLOW_MISSING = {
    "Qwen2.5-14B-Instruct-abliterated-v2.Q8_0.gguf",
    "Qwen2.5-14B-Instruct-abliterated-v2-Q8_0.gguf",
    "Underdog-Saluki-27B-1.0-IQ2-mix-MTP-abliterated.gguf",
    "wan2.2_ti2v_5B_fp16.safetensors",
    "Wan2_2-TI2V-5B-Turbo_fp16.safetensors",
    "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "wan2.2_vae.safetensors",
    "clip_vision_h.safetensors",
    "flux1-dev-fp8.safetensors",
    "fluxed_up_13.1_fp8.safetensors",
    "fluxed_up_5.1_fp8.safetensors",
    "qwen_image_edit_2511_fp8mixed.safetensors",
    "Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors",
    "Hyper-FLUX.1-dev-8steps-lora.safetensors",
    "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
    "wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors",
    "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors",
    "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors",
    "MS_Nude_Style_Flux_V2.safetensors",
    "nsfw_qwen_21.safetensors",
    "qwen_image_fp8_e4m3fn.safetensors",
    "qwen2.5-vl-7b-instruct-q8_0.gguf",
    "mmproj-F16.gguf",
    "hand_yolov8s.pt",
}

for p in sorted(Path("scripts").glob("*.py")):
    for name in pat.findall(p.read_text(errors="ignore")):
        if name in ALLOW_MISSING:
            continue
        if not any(r.exists() and any(r.rglob(name)) for r in ROOTS):
            bad.add(name)

if not bad:
    print("[OK] コア参照モデルは全て実在")
    sys.exit(0)
print("[NG] 実在しない必須参照:")
for n in sorted(bad):
    print("  ", n)
sys.exit(1)
