#!/usr/bin/env python3
"""ルート3: Crop & Stitch 局所再描画。
マスク周辺を余白付きで切り出し拡大し、本命NSFW Fluxモデル + DifferentialDiffusion で再描画して羽根付きで縫い戻す。
"""
import argparse
import sys
import time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

UNLOCK_LORA = Path("/workspace/ComfyUI/models/loras/aidmaNSFWunlock-FLUX-V0.2.safetensors")
PRESET_BOXES = {
    "chest": ((0.30, 0.22, 0.70, 0.48),),
    "groin": ((0.28, 0.46, 0.72, 0.76),),
    "both": ((0.30, 0.22, 0.70, 0.48), (0.28, 0.46, 0.72, 0.76)),
    "lower": ((0.20, 0.42, 0.80, 0.86),),
}
TARGET_LONG = 1024


def resolve(arg: str) -> Path | None:
    for base in (Path("."), C.RAW, C.ROOT / "out" / "selected", C.COMFY_OUT):
        p = base / arg
        if p.is_file():
            return p
    return None


def snap16(v: float) -> int:
    return max(256, int(round(v / 16.0)) * 16)


def build_mask(size: tuple[int, int], mask_path: str | None, preset: str) -> Image.Image:
    w, h = size
    if mask_path and Path(mask_path).is_file():
        with Image.open(mask_path) as m:
            g = m.convert("L").resize((w, h), Image.Resampling.BILINEAR)
        g = g.point(lambda p: 255 if p > 40 else 0)
        return g.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(radius=10))
    g = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(g)
    for x1, y1, x2, y2 in PRESET_BOXES.get(preset, PRESET_BOXES["groin"]):
        dr.rounded_rectangle([int(w * x1), int(h * y1), int(w * x2), int(h * y2)], radius=24, fill=255)
    return g.filter(ImageFilter.GaussianBlur(radius=12))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("instruction")
    ap.add_argument("--mask", default="", help="白黒マスクPNGのパス（Port 8090指塗り連携）")
    ap.add_argument("--preset", default="groin", choices=["chest", "groin", "both", "lower"])
    ap.add_argument("--context", default="", help="全体文脈の英語記述")
    ap.add_argument("--denoise", type=float, default=0.76)
    ap.add_argument("--steps", type=int, default=24)
    ap.add_argument("--pad", type=float, default=0.40)
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    src_path = resolve(a.image)
    if not src_path:
        print("元画像が無い:", a.image)
        return 1
    with Image.open(src_path) as im:
        orig = im.convert("RGB")
    ow, oh = orig.size

    mask = build_mask((ow, oh), a.mask or None, a.preset)
    bbox = mask.point(lambda p: 255 if p > 25 else 0).getbbox()
    if not bbox:
        print("マスクが空です")
        return 1

    x1, y1, x2, y2 = bbox
    pw = max(64, int((x2 - x1) * a.pad))
    ph = max(64, int((y2 - y1) * a.pad))
    cx1, cy1 = max(0, x1 - pw), max(0, y1 - ph)
    cx2, cy2 = min(ow, x2 + pw), min(oh, y2 + ph)
    cw, ch = cx2 - cx1, cy2 - cy1
    if cw < 96 or ch < 96:
        print("切り出し領域が小さすぎます")
        return 1

    crop = orig.crop((cx1, cy1, cx2, cy2))
    cmask = mask.crop((cx1, cy1, cx2, cy2))

    scale = max(1.0, TARGET_LONG / max(cw, ch))
    nw, nh = snap16(cw * scale), snap16(ch * scale)
    crop_up = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    cmask_up = cmask.resize((nw, nh), Image.Resampling.BILINEAR)

    tmp_b = Path("/tmp/dystopia_crop_base.png")
    tmp_m = Path("/tmp/dystopia_crop_mask.png")
    crop_up.save(tmp_b)
    Image.merge("RGB", (cmask_up, cmask_up, cmask_up)).save(tmp_m)

    spec = C.load_flux_spec()
    nodes = C.available_nodes()
    prompt = a.instruction.strip()
    if a.context.strip():
        prompt = f"{a.context.strip()}, {prompt}"
    if not spec.get("is_nsfw_finetune", False):
        prompt = "aidmaNSFWunlock, " + prompt

    C.purge()
    ub, um = C.upload(tmp_b), C.upload(tmp_m)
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

    if (not spec.get("is_nsfw_finetune", False)) and UNLOCK_LORA.is_file():
        wf["10"] = {
            "class_type": "LoraLoader",
            "inputs": {
                "model": model_src, "clip": clip_src,
                "lora_name": UNLOCK_LORA.name, "strength_model": 0.60, "strength_clip": 0.60,
            },
        }
        model_src, clip_src = ["10", 0], ["10", 1]

    extra_lora = spec.get("realism_lora")
    if extra_lora and (Path("/workspace/ComfyUI/models/loras") / extra_lora).is_file():
        st = float(spec.get("realism_lora_strength", 0.40))
        wf["17"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": model_src, "lora_name": extra_lora, "strength_model": st},
        }
        model_src = ["17", 0]

    if "DifferentialDiffusion" in nodes:
        wf["11"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": model_src}}
        model_src = ["11", 0]

    wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": prompt}}
    pos_src = ["4", 0]
    if "FluxGuidance" in nodes:
        wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": pos_src, "guidance": 2.4}}
        pos_src = ["12", 0]

    wf["5"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": ""}}
    wf["6"] = {"class_type": "LoadImage", "inputs": {"image": ub}}
    wf["7"] = {"class_type": "LoadImage", "inputs": {"image": um}}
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
            "sampler_name": "dpmpp_2m",
            "scheduler": "beta",
            "denoise": a.denoise,
        },
    }
    wf["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": vae_src}}
    wf["16"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "TmpCropInp", "images": ["15", 0]}}

    mname = spec.get("unet_name") or spec.get("ckpt_name")
    print(f"[🎯Crop&Stitch] model={mname} crop=({cw}x{ch}->{nw}x{nh}) denoise={a.denoise}")
    out, err = C.run(wf, 900)
    if err:
        print("失敗:", err)
        return 1

    drawn_up = C.fetch_pil(out)
    if drawn_up is None:
        print("失敗: 出力画像が回収できませんでした")
        return 1

    drawn = drawn_up.resize((cw, ch), Image.Resampling.LANCZOS)
    merged = orig.copy()
    merged.paste(drawn, (cx1, cy1), cmask)

    saved_name = C.save_pil_to_raw(merged, ".png")
    print("生成:", [saved_name])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
