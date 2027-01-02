#!/usr/bin/env python3
"""ローカルモデルの整合監査（3段階オンデマンド起動・本命Flux差し替え両対応）。"""
import os
import re
import sys
from pathlib import Path

MODEL_ROOTS = (
    Path("/workspace/ComfyUI/models"),
    Path("/workspace/models"),
)

ACTIVE_SCRIPTS = (
    "smoke_flux.py",
    "gen_still.py",
    "inpaint_still.py",
    "edit_still.py",
    "compose_still.py",
    "wan5b_i2v.py",
    "preflight_nodes.py",
)

# いずれか1つ以上が実在すれば合格とするグループ（将来の本命Flux差し替えにも対応）
REQUIRED_ANY = {
    "土台Fluxモデル": (
        "fluxed_up_13.1_fp8.safetensors",
        "fluxed_up_5.1_fp8.safetensors",
        "flux_nsfw_unet_fp8.safetensors",
        "flux1-dev-fp8.safetensors",
    ),
    "Qwen-Image-Editモデル": (
        "qwen_image_edit_2511_fp8mixed.safetensors",
        "qwen_image_edit_2509_fp8_e4m3fn.safetensors",
    ),
}

# 単体で実在が必須のコアファイル
REQUIRED_EXACT = (
    "qwen_2.5_vl_7b_fp8_scaled.safetensors",
    "qwen_image_vae.safetensors",
    "aidmaNSFWunlock-FLUX-V0.2.safetensors",
)

# オンデマンド取得（Stage 2 LLM / Stage 3 動画）・任意LoRA・廃止済み参照
ALLOW_MISSING = {
    "remove-clothes.safetensors",
    "remove_clothing.safetensors",
    "MS_Nude_Style_Flux_V2.safetensors",
    "Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors",
    "Hyper-FLUX.1-dev-8steps-lora.safetensors",
    "wan2.2_ti2v_5B_fp16.safetensors",
    "Wan2_2-TI2V-5B-Turbo_fp16.safetensors",
    "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    "wan2.2_vae.safetensors",
    "Qwen2.5-14B-Instruct-abliterated-v2.Q8_0.gguf",
    "Qwen2.5-14B-Instruct-abliterated-v2-Q8_0.gguf",
    "Underdog-Saluki-27B-1.0-IQ2-mix-MTP-abliterated.gguf",
    "clip_l.safetensors",
    "t5xxl_fp8_e4m3fn_scaled.safetensors",
    "t5xxl_fp8_e4m3fn.safetensors",
    "flux_ae.safetensors",
    "ae.safetensors",
}

GROUP_CANDIDATES = {name for names in REQUIRED_ANY.values() for name in names}
MODEL_PAT = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9._\-]{2,}\.(?:safetensors|gguf)\b")


def scan_existing_models() -> set[str]:
    have: set[str] = set()
    for root in MODEL_ROOTS:
        if not root.exists():
            continue
        for dirpath, _, filenames in os.walk(str(root), followlinks=True):
            for fn in filenames:
                if not fn.endswith((".safetensors", ".gguf")):
                    continue
                full = Path(dirpath) / fn
                if Path(f"{full}.aria2").exists():
                    continue
                try:
                    if full.stat().st_size >= 1_048_576:
                        have.add(fn)
                except OSError:
                    continue
    return have


def main() -> int:
    have = scan_existing_models()
    missing: list[str] = []

    for label, candidates in REQUIRED_ANY.items():
        if not any(c in have for c in candidates):
            missing.append(f"{label} ({' / '.join(candidates)} のいずれか)")

    for req in REQUIRED_EXACT:
        if req not in have:
            missing.append(req)

    referenced: set[str] = set()
    for sname in ACTIVE_SCRIPTS:
        p = Path("scripts") / sname
        if p.is_file():
            referenced.update(MODEL_PAT.findall(p.read_text(errors="ignore")))

    for ref in sorted(referenced):
        if ref in have or ref in ALLOW_MISSING or ref in GROUP_CANDIDATES or ref in REQUIRED_EXACT:
            continue
        missing.append(ref)

    if not missing:
        print(f"[OK] コア必須モデルすべて実在（認識済み {len(have)} 件）")
        return 0

    print("[NG] 実在しない必須参照:")
    for m in missing:
        print(f"   {m}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
