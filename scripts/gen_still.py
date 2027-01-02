#!/usr/bin/env python3
"""土台＆一体直接生成エンジン。
- 1段目: dpmpp_2m + beta / FluxGuidance 3.1 で複数人の骨格・指・小道具を安定化
- 2段目(--hires): 1.35倍拡大 + FluxGuidance 1.90 / denoise 0.32 でFlux特有のワックス肌を剥がす
- realism_lora(スナップ質感) + nsfw_lora(行為補強) の2枠同時適用に対応
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

HYPER_LORA = Path("/workspace/ComfyUI/models/loras/Hyper-FLUX.1-dev-8steps-lora.safetensors")
UNLOCK_LORA = Path("/workspace/ComfyUI/models/loras/aidmaNSFWunlock-FLUX-V0.2.safetensors")
LORA_DIR = Path("/workspace/ComfyUI/models/loras")

FRAMING_SPECS = {
    "wide": (
        1152, 896,
        "28mm wide-angle candid photo from 3m away, knee-up framing with thighs and knees visible, "
        "sharp f/8 deep focus on room interior and wall signs, unposed, not looking at camera. ",
    ),
    "two": (
        896, 1152,
        "35mm candid photo from 2.2m away, thigh-up two-person framing showing hips, hands and body contact, "
        "sharp f/8 indoor fluorescent lighting, subjects ignoring camera. ",
    ),
    "tall": (
        896, 1152,
        "28mm full-length vertical candid photo from 3.2m away showing head to legs and floor, "
        "thighs and knees visible, sharp f/8 background details, unposed. ",
    ),
    "close": (
        1024, 1024,
        "Close-range candid detail photo focusing on torso, hips, displaced clothing gap and direct skin contact, "
        "sharp focus on skin pores and fabric seam tension. ",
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


def section(md: str, name: str) -> str:
    m = re.search(rf"## {name}[^\n]*\n+```\n(.*?)```", md, re.S)
    return m.group(1).strip() if m else ""


def clean_prompt(raw: str, framing: str) -> str:
    cleaned = PORTRAIT_TRAP_RE.sub("", raw).strip(" ,")
    out = f"{FRAMING_SPECS[framing][2]}{cleaned}"
    if not EXPR_HINT_RE.search(cleaned):
        out += ", deadpan matter-of-fact expression"
    if "no blush" not in out.lower():
        out += ", even skin tone, no blush"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("block", nargs="?", default="")
    ap.add_argument("--raw-prompt", default="")
    ap.add_argument("--framing", default="wide", choices=["wide", "two", "tall", "close"])
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--unlock", action="store_true")
    ap.add_argument("--nude", type=float, default=0.0)
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--hires", action="store_true")
    ap.add_argument("--guidance", type=float, default=3.1)
    ap.add_argument("--sampler", default="dpmpp_2m", choices=["dpmpp_2m", "euler", "heun"])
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

    spec = C.load_flux_spec()
    nodes = C.available_nodes()
    pos = clean_prompt(pos_raw, a.framing)

    need_unlock = a.unlock or (not spec.get("is_nsfw_finetune", False) and a.nude > 0)
    if need_unlock and not spec.get("is_nsfw_finetune", False):
        pos = "aidmaNSFWunlock, " + pos

    use_fast = a.fast and HYPER_LORA.is_file()
    steps = 8 if use_fast else 28
    sampler = "euler" if use_fast else a.sampler
    scheduler = "simple" if use_fast else "beta"

    C.purge()
    mname = spec.get("source") or spec.get("unet_name") or spec.get("ckpt_name")
    h_tag = "+1.35xDeWax" if a.hires and not use_fast else ""
    print(f"[steps={steps}{h_tag} sampler={sampler} guidance={a.guidance}] model={mname} framing={a.framing}({width}x{height})")

    for i in range(a.n):
        seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9 + i
        wf: dict = {
            "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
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
                    "lora_name": UNLOCK_LORA.name, "strength_model": 0.45, "strength_clip": 0.45,
                },
            }
            model_src, clip_src = ["10", 0], ["10", 1]

        for idx_node, key_name in (("15", "realism_lora"), ("16", "nsfw_lora")):
            lname = spec.get(key_name)
            if lname and (LORA_DIR / lname).is_file():
                st = float(spec.get(f"{key_name}_strength", 0.40))
                wf[idx_node] = {
                    "class_type": "LoraLoaderModelOnly",
                    "inputs": {"model": model_src, "lora_name": lname, "strength_model": st},
                }
                model_src = [idx_node, 0]

        if use_fast:
            wf["11"] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {"model": model_src, "lora_name": HYPER_LORA.name, "strength_model": 0.125},
            }
            model_src = ["11", 0]

        wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": pos}}
        pos_src = ["4", 0]
        if "FluxGuidance" in nodes and not use_fast:
            wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["4", 0], "guidance": a.guidance}}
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
                "sampler_name": sampler,
                "scheduler": scheduler,
                "denoise": 1.0,
            },
        }
        wf["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": vae_src}}
        final_src = ["8", 0]

        if a.hires and (not use_fast) and "ImageScaleBy" in nodes:
            wf["20"] = {
                "class_type": "ImageScaleBy",
                "inputs": {"image": ["8", 0], "upscale_method": "lanczos", "scale_by": 1.35},
            }
            hires_pos = ["4", 0]
            if "FluxGuidance" in nodes:
                wf["24"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["4", 0], "guidance": 1.90}}
                hires_pos = ["24", 0]
            wf["21"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["20", 0], "vae": vae_src}}
            wf["22"] = {
                "class_type": "KSampler",
                "inputs": {
                    "model": model_src,
                    "positive": hires_pos,
                    "negative": ["5", 0],
                    "latent_image": ["21", 0],
                    "seed": seed + 77,
                    "steps": 14,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "beta",
                    "denoise": 0.32,
                },
            }
            wf["23"] = {"class_type": "VAEDecode", "inputs": {"samples": ["22", 0], "vae": vae_src}}
            final_src = ["23", 0]

        wf["9"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "TmpStill", "images": final_src}}
        out, err = C.run(wf, 1200)
        if err:
            print("失敗:", err)
            return 1
        print("生成:", C.stash(C.collect(out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
