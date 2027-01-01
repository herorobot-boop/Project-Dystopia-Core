#!/usr/bin/env python3
"""起動直後のFlux最小スモークテスト（out/rawを汚さず数秒で完了）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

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


def main() -> int:
    ckpt = _pick_ckpt()
    wf = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": "indoor room, soft light"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": ""}},
        "4": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 256, "height": 256, "batch_size": 1}},
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
                "seed": 42,
                "steps": 4,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": "SmokeCheck", "images": ["6", 0]}},
    }
    out, err = C.run(wf, 300)
    if err:
        print("スモークエラー:", err)
        return 1
    names = C.collect(out)
    if not names:
        print("スモーク出力が空です")
        return 1
    for n in names:
        for d in (C.COMFY_OUT, Path("/workspace/runpod-slim/ComfyUI/output")):
            p = d / n
            if p.exists():
                p.unlink(missing_ok=True)
    print(f"  スモークOK ({ckpt})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
