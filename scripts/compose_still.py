#!/usr/bin/env python3
"""2〜3枚を1枚に合成（衣装参照・部位合成用）。Positive/Negative分離対応。"""
import argparse
import sys
import time
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C


def _pick_unet() -> str:
    d = Path("/workspace/ComfyUI/models/diffusion_models")
    for n in (
        "qwen_image_edit_2511_fp8mixed.safetensors",
        "qwen_image_edit_2509_fp8_e4m3fn.safetensors",
    ):
        if (d / n).exists():
            return n
    return "qwen_image_edit_2509_fp8_e4m3fn.safetensors"


def resolve(arg: str) -> Path | None:
    for base in (Path("."), C.RAW, C.ROOT / "out" / "ref", C.COMFY_OUT, C.ROOT):
        p = base / arg
        if p.exists():
            return p
    return None


def fit(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        w, h = img.size
    return max(256, (w // 16) * 16), max(256, (h // 16) * 16)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("reference")
    ap.add_argument("instruction")
    ap.add_argument("--third")
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    b = resolve(a.base)
    r = resolve(a.reference)
    if not b or not r:
        print("画像が無い:", a.base, a.reference)
        return 1
    t = resolve(a.third) if a.third else None
    if a.third and not t:
        print("3枚目が無い:", a.third)
        return 1

    w, h = fit(b)
    unet_name = _pick_unet()
    C.purge()
    n1 = C.upload(b)
    n2 = C.upload(r)
    n3 = C.upload(t) if t else None
    seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9

    text = (
        "Compose into one image. Keep the woman and setting from image1 identical. "
        "Incorporate the reference element from image2 naturally. "
        + a.instruction.strip()
    )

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
        "4": {"class_type": "LoadImage", "inputs": {"image": n1}},
        "5": {"class_type": "LoadImage", "inputs": {"image": n2}},
        "6": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "image1": ["4", 0],
                "image2": ["5", 0],
                "prompt": text,
            },
        },
        "12": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "image1": ["4", 0],
                "image2": ["5", 0],
                "prompt": "",
            },
        },
        "7": {
            "class_type": "EmptySD3LatentImage",
            "inputs": {"width": w, "height": h, "batch_size": 1},
        },
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["6", 0],
                "negative": ["12", 0],
                "latent_image": ["7", 0],
                "seed": seed,
                "steps": 24,
                "cfg": 2.5,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "Tmp", "images": ["9", 0]},
        },
    }

    if n3:
        wf["11"] = {"class_type": "LoadImage", "inputs": {"image": n3}}
        wf["6"]["inputs"]["image3"] = ["11", 0]
        wf["12"]["inputs"]["image3"] = ["11", 0]

    out, err = C.run(wf, 900)
    if err:
        print("失敗:", err)
        return 1
    print("生成:", C.stash(C.collect(out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
