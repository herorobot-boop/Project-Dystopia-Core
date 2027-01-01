#!/usr/bin/env python3
"""ルートB: 本命NSFW実写Fluxモデルによる局所マスク再描画 (Inpaint)。
マスク外の顔・背景・貼り紙は元画像のピクセルをそのまま保護合成し、塗った箇所だけをNSFW解剖学で描き換える。
"""
import argparse
import json
import sys
import time
from pathlib import Path
import requests
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

META_FILE = Path("/workspace/ComfyUI/models/.active_flux.json")
SEL = C.ROOT / "out" / "selected"


def load_flux_spec() -> dict:
    if META_FILE.is_file():
        try:
            return json.loads(META_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    ckpt_dir = Path("/workspace/ComfyUI/models/checkpoints")
    for n in ("fluxed_up_13.1_fp8.safetensors", "flux1-dev-fp8.safetensors"):
        if (ckpt_dir / n).exists():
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


def build_mask(size: tuple[int, int], mask_path: str | None, preset: str) -> Image.Image:
    w, h = size
    if mask_path:
        mp = Path(mask_path)
        if mp.is_file():
            with Image.open(mp) as m:
                g = m.convert("L").resize((w, h), Image.Resampling.BILINEAR)
            g = g.point(lambda p: 255 if p > 40 else 0)
            g = g.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(radius=14))
            return g

    g = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(g)
    if preset in ("chest", "both"):
        dr.rounded_rectangle([int(w * 0.22), int(h * 0.20), int(w * 0.78), int(h * 0.50)], radius=28, fill=255)
    if preset in ("groin", "both"):
        dr.rounded_rectangle([int(w * 0.20), int(h * 0.47), int(w * 0.80), int(h * 0.86)], radius=30, fill=255)
    if preset == "lower":
        dr.rounded_rectangle([int(w * 0.10), int(h * 0.40), int(w * 0.90), int(h * 0.96)], radius=32, fill=255)
    return g.filter(ImageFilter.GaussianBlur(radius=16))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("instruction")
    ap.add_argument("--mask", default="", help="白黒マスクPNGのパス")
    ap.add_argument("--preset", default="groin", choices=["chest", "groin", "both", "lower"])
    ap.add_argument("--denoise", type=float, default=0.92)
    ap.add_argument("--steps", type=int, default=28)
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    src = Path(a.image)
    for cand in (src, C.RAW / a.image, SEL / a.image, C.COMFY_OUT / a.image):
        if cand.is_file():
            src = cand
            break
    if not src.is_file():
        print("元画像が見つかりません:", a.image)
        return 1

    with Image.open(src) as im:
        orig_rgb = im.convert("RGB")
    orig_w, orig_h = orig_rgb.size
    w, h = max(256, (orig_w // 16) * 16), max(256, (orig_h // 16) * 16)
    work_rgb = orig_rgb.resize((w, h), Image.Resampling.LANCZOS) if (w, h) != (orig_w, orig_h) else orig_rgb

    mask_l = build_mask((w, h), a.mask or None, a.preset)
    tmp_base = Path("/tmp/dystopia_inpaint_base.png")
    tmp_mask = Path("/tmp/dystopia_inpaint_mask.png")
    work_rgb.save(tmp_base)
    Image.merge("RGB", (mask_l, mask_l, mask_l)).save(tmp_mask)

    spec = load_flux_spec()
    nodes = available_nodes()
    pos_text = a.instruction.strip()
    if not spec.get("is_nsfw_finetune", False):
        pos_text = "aidmaNSFWunlock, " + pos_text

    C.purge()
    up_base = C.upload(tmp_base)
    up_mask = C.upload(tmp_mask)
    seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9

    wf: dict = {}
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

    unlock_file = Path("/workspace/ComfyUI/models/loras/aidmaNSFWunlock-FLUX-V0.2.safetensors")
    if (not spec.get("is_nsfw_finetune", False)) and unlock_file.is_file():
        wf["10"] = {
            "class_type": "LoraLoader",
            "inputs": {
                "model": model_src, "clip": clip_src,
                "lora_name": unlock_file.name, "strength_model": 0.65, "strength_clip": 0.65,
            },
        }
        model_src, clip_src = ["10", 0], ["10", 1]

    if "DifferentialDiffusion" in nodes:
        wf["11"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": model_src}}
        model_src = ["11", 0]

    wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": pos_text}}
    pos_src = ["4", 0]
    if "FluxGuidance" in nodes:
        wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": pos_src, "guidance": 2.4}}
        pos_src = ["12", 0]

    wf["5"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": ""}}
    wf["6"] = {"class_type": "LoadImage", "inputs": {"image": up_base}}
    wf["7"] = {"class_type": "LoadImage", "inputs": {"image": up_mask}}
    wf["8"] = {"class_type": "ImageToMask", "inputs": {"image": ["7", 0], "channel": "red"}}
    wf["9"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["6", 0], "vae": vae_src}}
    wf["13"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["9", 0], "mask": ["8", 0]}}
    wf["14"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": model_src,
            "positive": pos_src,
            "negative": ["5", 0],
            "latent_image": ["13", 0],
            "seed": seed,
            "steps": a.steps,
            "cfg": 1.0,
            "sampler_name": "euler",
            "scheduler": "beta",
            "denoise": a.denoise,
        },
    }
    wf["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": vae_src}}
    wf["16"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "TmpInp", "images": ["15", 0]}}

    mname = spec.get("unet_name") or spec.get("ckpt_name")
    print(f"[🎯NSFW局所Inpaint] model={mname} size={w}x{h} denoise={a.denoise}")
    out, err = C.run(wf, 900)
    if err:
        print("失敗:", err)
        return 1

    stashed = C.stash(C.collect(out))
    if not stashed:
        print("失敗: 出力ファイルが回収できませんでした")
        return 1

    # マスク外領域（顔・背景・貼り紙）の完全ピクセル保護合成
    out_file = C.RAW / stashed[0]
    try:
        with Image.open(out_file) as gen_im:
            gen_rgb = gen_im.convert("RGB").resize((orig_w, orig_h), Image.Resampling.LANCZOS)
        alpha = mask_l.resize((orig_w, orig_h), Image.Resampling.BILINEAR)
        merged = Image.composite(gen_rgb, orig_rgb, alpha)
        merged.save(out_file)
    except Exception as e:
        print("⚠ 境界保護合成スキップ:", e)

    print("生成:", stashed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
