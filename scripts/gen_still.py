#!/usr/bin/env python3
"""土台＆一体直接生成エンジン（Flux本命NSFW / Qwen-Image 20B 両対応）。
- --base flux (既定): 本命NSFW Flux (dpmpp_2m + beta / Guidance 3.1 → Hires 1.90 De-Wax)
- --base qwen: Qwen-Image 20B FP8 (多人数・空間配置・看板文字向け / CFG 4.0 + AuraFlow shift 3.0)
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

CONF_FILE = C.ROOT / "config" / "nsfw_model.txt"
UNET_DIR = Path("/workspace/ComfyUI/models/diffusion_models")
LORA_DIR = Path("/workspace/ComfyUI/models/loras")
HYPER_LORA = LORA_DIR / "Hyper-FLUX.1-dev-8steps-lora.safetensors"
UNLOCK_LORA = LORA_DIR / "aidmaNSFWunlock-FLUX-V0.2.safetensors"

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


def read_nsfw_conf() -> dict[str, str]:
    out: dict[str, str] = {}
    if CONF_FILE.is_file():
        for line in CONF_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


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


def build_qwen_spec() -> dict:
    conf = read_nsfw_conf()
    unet = conf.get("qwen_unet") or "qwen_image_fp8_e4m3fn.safetensors"
    if not (UNET_DIR / unet).is_file():
        rc = subprocess.run([sys.executable, str(C.ROOT / "scripts" / "fetch_nsfw_ckpt.py"), "--qwen"]).returncode
        if rc != 0 or not (UNET_DIR / unet).is_file():
            raise SystemExit(f"❌ Qwen-Image UNET ({unet}) のオンデマンド取得に失敗しました")
    try:
        q_st = float(conf.get("qwen_lora_strength") or "0.65")
    except ValueError:
        q_st = 0.65
    return {
        "mode": "qwen",
        "unet_name": unet,
        "qwen_lora": conf.get("qwen_lora", "").strip(),
        "qwen_lora_strength": q_st,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("block", nargs="?", default="")
    ap.add_argument("--raw-prompt", default="")
    ap.add_argument("--base", default="auto", choices=["auto", "flux", "qwen"])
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

    flux_spec = C.load_flux_spec()
    engine = flux_spec.get("base_engine", "flux") if a.base == "auto" else a.base
    is_qwen = (engine == "qwen")
    spec = build_qwen_spec() if is_qwen else flux_spec

    nodes = C.available_nodes()
    pos = clean_prompt(pos_raw, a.framing)

    if is_qwen:
        use_fast = False
        need_unlock = False
        steps, sampler, scheduler, cfg = 30, "euler", "beta", 4.0
        neg_text = neg or "wax skin, plastic skin, anime, cartoon, watermark, text overlay, deformed hands"
    else:
        need_unlock = a.unlock or (not spec.get("is_nsfw_finetune", False) and a.nude > 0)
        if need_unlock and not spec.get("is_nsfw_finetune", False):
            pos = "aidmaNSFWunlock, " + pos
        use_fast = a.fast and HYPER_LORA.is_file()
        steps = 8 if use_fast else 28
        sampler = "euler" if use_fast else a.sampler
        scheduler = "simple" if use_fast else "beta"
        cfg = 1.0
        neg_text = neg

    C.purge()
    mname = spec.get("source") or spec.get("unet_name") or spec.get("ckpt_name")
    h_tag = "+1.35xHires" if a.hires and not use_fast else ""
    print(f"[{engine.upper()} steps={steps}{h_tag} sampler={sampler} cfg={cfg}] model={mname} framing={a.framing}({width}x{height})")

    for i in range(a.n):
        seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9 + i
        wf: dict = {
            "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        }

        if is_qwen:
            wf["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": spec["unet_name"], "weight_dtype": "default"}}
            wf["2"] = {
                "class_type": "CLIPLoader",
                "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image"},
            }
            wf["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}}
            model_src, clip_src, vae_src = ["1", 0], ["2", 0], ["3", 0]

            qlora = spec.get("qwen_lora")
            if qlora and (LORA_DIR / qlora).is_file():
                wf["10"] = {
                    "class_type": "LoraLoaderModelOnly",
                    "inputs": {"model": model_src, "lora_name": qlora, "strength_model": spec["qwen_lora_strength"]},
                }
                model_src = ["10", 0]

            if "ModelSamplingAuraFlow" in nodes:
                wf["25"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model_src, "shift": 3.0}}
                model_src = ["25", 0]

            wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": pos}}
            wf["5"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": neg_text}}
            pos_src = ["4", 0]
        else:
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
                    st = float(spec.get(f"{key_name}_strength", spec.get("realism_strength", 0.30)))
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
            wf["5"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": neg_text}}
            pos_src = ["4", 0]
            if "FluxGuidance" in nodes and not use_fast:
                wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["4", 0], "guidance": a.guidance}}
                pos_src = ["12", 0]

        wf["7"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_src,
                "positive": pos_src,
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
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
            if (not is_qwen) and "FluxGuidance" in nodes:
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
                    "cfg": cfg,
                    "sampler_name": "euler",
                    "scheduler": "beta",
                    "denoise": 0.34 if is_qwen else 0.32,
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
