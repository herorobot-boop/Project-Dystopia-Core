#!/usr/bin/env python3
"""Qwen-Image-Edit でノーマスク差分編集。
既定: Lightning 4-step 高速モード (CFG 1.0 / AuraFlow shift 3.0)
--hq: 通常 20-step 高品質モード (CFG 2.5 / Positive・Negative分離)
"""
import argparse
import sys
import time
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

KEEP = "Keep everything identical. "
LIGHTNING_LORA = Path(
    "/workspace/ComfyUI/models/loras/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors"
)
REMOVE_LORA = Path("/workspace/ComfyUI/models/loras/remove-clothes.safetensors")
SEL = C.ROOT / "out" / "selected"


def _pick_unet() -> str:
    d = Path("/workspace/ComfyUI/models/diffusion_models")
    for n in (
        "qwen_image_edit_2511_fp8mixed.safetensors",
        "qwen_image_edit_2509_fp8_e4m3fn.safetensors",
    ):
        if (d / n).exists():
            return n
    return "qwen_image_edit_2509_fp8_e4m3fn.safetensors"


def fit(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        w, h = img.size
    return max(256, (w // 16) * 16), max(256, (h // 16) * 16)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("instruction", nargs="?", default="")
    ap.add_argument("--lora", action="store_true")
    ap.add_argument("--lora-strength", type=float, default=0.55)
    ap.add_argument("--hq", action="store_true", help="20step/CFG2.5の高品質モードで実行")
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    src = Path(a.image)
    for cand in (src, C.RAW / a.image, SEL / a.image, C.COMFY_OUT / a.image):
        if cand.is_file():
            src = cand
            break
    if not src.is_file():
        print("画像が無い:", a.image)
        return 1

    w, h = fit(src)
    ins = a.instruction.strip()
    if ins.startswith("Keep everything identical"):
        ins = ins[len("Keep everything identical"):].lstrip(". ").strip()
    text = f"{KEEP}{ins}" if ins else KEEP.strip()
    if a.lora:
        text = "remove all the clothes of the figure in the picture, " + text

    has_remove_lora = a.lora and REMOVE_LORA.exists()
    if a.lora and not REMOVE_LORA.exists():
        print("💡 remove-clothes LoRA未配置のためテキスト指示のみで編集します")

    unet_name = _pick_unet()
    use_fast = (not a.hq) and ("2509" in unet_name) and LIGHTNING_LORA.exists()
    steps = 4 if use_fast else 20
    cfg = 1.0 if use_fast else 2.5

    C.purge()
    name = C.upload(src)
    seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9

    wf = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet_name, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
                "type": "qwen_image",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "qwen_image_vae.safetensors"},
        },
        "4": {"class_type": "LoadImage", "inputs": {"image": name}},
        "5": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "image1": ["4", 0],
                "prompt": text,
            },
        },
        "11": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "image1": ["4", 0],
                "prompt": "",
            },
        },
        "6": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": w, "height": h, "batch_size": 1},
        },
    }

    model_src = ["1", 0]
    if has_remove_lora:
        wf["10"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": model_src,
                "lora_name": REMOVE_LORA.name,
                "strength_model": a.lora_strength,
            },
        }
        model_src = ["10", 0]

    if use_fast:
        wf["12"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": model_src,
                "lora_name": LIGHTNING_LORA.name,
                "strength_model": 1.0,
            },
        }
        model_src = ["12", 0]

    wf["13"] = {
        "class_type": "ModelSamplingAuraFlow",
        "inputs": {"model": model_src, "shift": 3.0},
    }
    model_src = ["13", 0]

    wf["7"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": model_src,
            "positive": ["5", 0],
            "negative": ["11", 0],
            "latent_image": ["6", 0],
            "seed": seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": 1.0,
        },
    }
    wf["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}}
    wf["9"] = {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": "Tmp", "images": ["8", 0]},
    }

    mode_str = "⚡Lightning 4-step" if use_fast else "💎HQ 20-step"
    print(f"[{mode_str}] unet={unet_name} size={w}x{h} remove_lora={'on' if has_remove_lora else 'off'}")
    out, err = C.run(wf, 900)
    if err:
        print("失敗:", err)
        return 1
    print("生成:", C.stash(C.collect(out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
