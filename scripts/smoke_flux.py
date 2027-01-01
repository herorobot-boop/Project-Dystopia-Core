#!/usr/bin/env python3
"""起動直後の本命Flux最小スモークテスト（Checkpoint/UNET両対応）。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

META_FILE = Path("/workspace/ComfyUI/models/.active_flux.json")


def main() -> int:
    spec = {}
    if META_FILE.is_file():
        try:
            spec = json.loads(META_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    wf: dict = {
        "4": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 256, "height": 256, "batch_size": 1}},
    }
    if spec.get("mode") == "unet":
        wf["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": spec["unet_name"], "weight_dtype": "default"}}
        wf["10"] = {
            "class_type": "DualCLIPLoader",
            "inputs": {"clip_name1": spec["clip_l"], "clip_name2": spec["t5"], "type": "flux"},
        }
        wf["11"] = {"class_type": "VAELoader", "inputs": {"vae_name": spec["vae"]}}
        m_src, c_src, v_src = ["1", 0], ["10", 0], ["11", 0]
        label = spec["unet_name"]
    else:
        ckpt = spec.get("ckpt_name", "fluxed_up_13.1_fp8.safetensors")
        if not (Path("/workspace/ComfyUI/models/checkpoints") / ckpt).exists():
            ckpt = "flux1-dev-fp8.safetensors"
        wf["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}}
        m_src, c_src, v_src = ["1", 0], ["1", 1], ["1", 2]
        label = ckpt

    wf["2"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": c_src, "text": "indoor room, fluorescent light"}}
    wf["3"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": c_src, "text": ""}}
    wf["5"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": m_src, "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": 42, "steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0,
        },
    }
    wf["6"] = {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": v_src}}
    wf["7"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "SmokeCheck", "images": ["6", 0]}}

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
            (d / n).unlink(missing_ok=True)
    print(f"  スモークOK ({label})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
