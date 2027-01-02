#!/usr/bin/env python3
"""土台＆直接生成エンジン（画角ロック・証明写真ワード除去・表情衝突回避・Hires対応）。"""
import argparse
import json
import re
import sys
import time
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

META_FILE = Path("/workspace/ComfyUI/models/.active_flux.json")
HYPER_LORA = Path("/workspace/ComfyUI/models/loras/Hyper-FLUX.1-dev-8steps-lora.safetensors")
UNLOCK_LORA = Path("/workspace/ComfyUI/models/loras/aidmaNSFWunlock-FLUX-V0.2.safetensors")

FRAMING_SPECS = {
    "wide": (
        1152, 896,
        "candid 28mm wide-angle photograph taken from 3 meters away, full-body to knee-up framing "
        "showing multiple people and surrounding room fixtures, deep depth of field f/8 with sharp "
        "wall signs and background interior, unposed documentary third-person angle, subjects not looking at camera, ",
    ),
    "two": (
        896, 1152,
        "candid 35mm photograph from 2.2 meters away, three-quarter thigh-up framing of two people "
        "in close physical proximity, sharp focus on body contact, hands and clothing tension, "
        "harsh realistic indoor fluorescent lighting, subjects ignoring camera, ",
    ),
    "tall": (
        896, 1152,
        "candid 28mm full-length vertical photograph from 3 meters away showing head to legs and floor, "
        "deep depth of field f/8 keeping room signage and furniture sharp, unposed, not looking at camera, ",
    ),
    "close": (
        1024, 1024,
        "close-range candid detail photograph focusing on torso, hips, displaced clothing gap "
        "and direct skin-to-skin physical contact, visible pores, realistic skin texture and seam tension, ",
    ),
}

PORTRAIT_TRAP_RE = re.compile(
    r"\b(medium\s+shot|upper\s+body|bust\s+shot|close-up\s+portrait|portrait\s+of|headshot|shot\s+on\s+50mm\s+lens|50mm\s+lens|50mm|looking\s+at\s+viewer|looking\s+at\s+camera)\b,?\s*",
    re.I,
)
EXPR_HINT_RE = re.compile(
    r"\b(deadpan|expression|parted\s+lips|eyes\s+closed|eyes\s+rolled|smirk|smug|shy|hesitant|pleasure|stoic|ahegao)\b",
    re.I,
)


def load_flux_spec() -> dict:
    if META_FILE.is_file():
        try:
            spec = json.loads(META_FILE.read_text(encoding="utf-8"))
            if spec.get("mode") == "unet":
                if (Path("/workspace/ComfyUI/models/diffusion_models") / spec.get("unet_name", "")).is_file():
                    return spec
            elif (Path("/workspace/ComfyUI/models/checkpoints") / spec.get("ckpt_name", "")).is_file():
                return spec
        except Exception:
            pass
    ckpt_dir = Path("/workspace/ComfyUI/models/checkpoints")
    for n in ("fluxed_up_13.1_fp8.safetensors", "fluxed_up_5.1_fp8.safetensors", "flux1-dev-fp8.safetensors"):
        if (ckpt_dir / n).is_file():
            return {"mode": "checkpoint", "ckpt_name": n, "is_nsfw_finetune": "fluxed_up" in n}
    return {"mode": "checkpoint", "ckpt_name": "flux1-dev-fp8.safetensors", "is_nsfw_finetune": False}


def available_nodes() -> set[str]:
    try:
        r = requests.get(f"{C.comfy_base()}/object_info", timeout=15)
        if r.status_code == 200:
            return set(r.json().keys())
    except Exception:
        pass
    return set()


def section(md: str, name: str) -> str:
    m = re.search(rf"## {name}[^\n]*\n+```\n(.*?)```", md, re.S)
    return m.group(1).strip() if m else ""


def clean_prompt(raw: str, framing: str) -> str:
    cleaned = PORTRAIT_TRAP_RE.sub("", raw).strip(" ,")
    prefix = FRAMING_SPECS[framing][2]
    out = f"{prefix}{cleaned}"
    if not EXPR_HINT_RE.search(cleaned):
        out += ", deadpan matter-of-fact expression"
    if "no blush" not in out.lower():
        out += ", even skin tone, no blush"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("block", nargs="?", default="")
    ap.add_argument("--raw-prompt", default="", help="ブロックを使わず英語プロンプトを直接指定")
    ap.add_argument("--framing", default="wide", choices=["wide", "two", "tall", "close"])
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--unlock", action="store_true")
    ap.add_argument("--nude", type=float, default=0.0)
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--hires", action="store_true")
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    if a.raw_prompt.strip():
        pos_raw, neg = a.raw_prompt.strip(), ""
    elif a.block and Path(a.block).is_file():
        md = Path(a.block).read_text(encoding="utf-8")
        pos_raw, neg = section(md, "POSITIVE"), section(md, "NEGATIVE")
    else:
        print("ブロックファイルまたは --raw-prompt を指定してください")
        return 1

    if not pos_raw:
        print("POSITIVE プロンプトが空です")
        return 1

    fw, fh, _ = FRAMING_SPECS[a.framing]
    width = a.width if a.width > 0 else fw
    height = a.height if a.height > 0 else fh

    spec = load_flux_spec()
    nodes = available_nodes()
    pos = clean_prompt(pos_raw, a.framing)

    need_unlock = a.unlock or (not spec.get("is_nsfw_finetune", False) and a.nude > 0)
    if need_unlock and not spec.get("is_nsfw_finetune", False):
        pos = "aidmaNSFWunlock, " + pos

    use_fast = a.fast and HYPER_LORA.is_file()
    steps = 8 if use_fast else 28
    scheduler = "simple" if use_fast else "beta"

    C.purge()
    mname = spec.get("unet_name") or spec.get("ckpt_name")
    mode_str = "⚡Hyper 8-step" if use_fast else ("💎標準28-step+1.4xHires" if a.hires else "💎標準28-step")
    print(f"[{mode_str}] model={mname} framing={a.framing}({width}x{height})")

    for i in range(a.n):
        seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9 + i
        wf: dict = {
            "6": {
                "class_type": "EmptySD3LatentImage",
                "inputs": {"width": width, "height": height, "batch_size": 1},
            },
        }
        if spec.get("mode") == "unet":
            wf["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": spec["unet_name"], "weight_dtype": "default"}}
            wf["2"] = {
                "class_type": "DualCLIPLoader",
                "inputs": {"clip_name1": spec["clip_l"], "clip_name2": spec["t5"], "type": "flux"},
            }
            wf["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": spec["vae"]}}
            model_src, clip_src, vae_src = ["1", 0], ["2", 0], ["3", 0]
        else:
            wf["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": spec["ckpt_name"]}}
            model_src, clip_src, vae_src = ["1", 0], ["1", 1], ["1", 2]

        if need_unlock and UNLOCK_LORA.is_file():
            wf["10"] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "model": model_src, "clip": clip_src,
                    "lora_name": UNLOCK_LORA.name, "strength_model": 0.6, "strength_clip": 0.6,
                },
            }
            model_src, clip_src = ["10", 0], ["10", 1]

        if use_fast:
            wf["11"] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {"model": model_src, "lora_name": HYPER_LORA.name, "strength_model": 0.125},
            }
            model_src = ["11", 0]

        wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": pos}}
        pos_src = ["4", 0]
        if "FluxGuidance" in nodes and not use_fast:
            wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": pos_src, "guidance": 2.2}}
            pos_src = ["12", 0]

        wf["5"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": neg}}
        wf["7"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_src,
                "positive": pos_src,
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "seed": seed,
                "steps": steps,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": scheduler,
                "denoise": 1.0,
            },
        }
        wf["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": vae_src}}
        final_img_src = ["8", 0]

        if a.hires and "ImageScaleBy" in nodes:
            wf["20"] = {
                "class_type": "ImageScaleBy",
                "inputs": {"image": ["8", 0], "upscale_method": "lanczos", "scale_by": 1.4},
            }
            wf["21"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["20", 0], "vae": vae_src}}
            wf["22"] = {
                "class_type": "KSampler",
                "inputs": {
                    "model": model_src,
                    "positive": pos_src,
                    "negative": ["5", 0],
                    "latent_image": ["21", 0],
                    "seed": seed + 77,
                    "steps": 14,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "beta",
                    "denoise": 0.38,
                },
            }
            wf["23"] = {"class_type": "VAEDecode", "inputs": {"samples": ["22", 0], "vae": vae_src}}
            final_img_src = ["23", 0]

        wf["9"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "Tmp", "images": final_img_src}}

        out, err = C.run(wf, 1200)
        if err:
            print("失敗:", err)
            return 1
        print("生成:", C.stash(C.collect(out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
