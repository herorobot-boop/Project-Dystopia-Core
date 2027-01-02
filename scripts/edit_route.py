#!/usr/bin/env python3
"""ルート2: 位置認識差分。
Qwen-Image-Editで対象部位のみ改変 → 差分マスク自動抽出 → マスク外を元ピクセル保護 → 変化部のみ本命NSFWモデルで低denoise仕上げ。
"""
import argparse
import sys
import time
from pathlib import Path
from PIL import Image, ImageChops, ImageFilter, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

EDIT_CLIP = "qwen_2.5_vl_7b_fp8_scaled.safetensors"
EDIT_VAE = "qwen_image_vae.safetensors"
LIGHTNING = Path("/workspace/ComfyUI/models/loras/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors")
UNLOCK_LORA = Path("/workspace/ComfyUI/models/loras/aidmaNSFWunlock-FLUX-V0.2.safetensors")


def pick_edit_unet() -> str:
    d = Path("/workspace/ComfyUI/models/diffusion_models")
    for n in ("qwen_image_edit_2511_fp8mixed.safetensors", "qwen_image_edit_2509_fp8_e4m3fn.safetensors"):
        if (d / n).is_file():
            return n
    return "qwen_image_edit_2509_fp8_e4m3fn.safetensors"


def resolve(arg: str) -> Path | None:
    for base in (Path("."), C.RAW, C.ROOT / "out" / "selected", C.COMFY_OUT):
        p = base / arg
        if p.is_file():
            return p
    return None


def snap(v: int) -> int:
    return max(256, (v // 16) * 16)


def edit_once(src: Path, instruction: str, w: int, h: int, seed: int, hq: bool = False) -> Image.Image:
    unet_name = pick_edit_unet()
    use_fast = (not hq) and ("2509" in unet_name) and LIGHTNING.is_file()
    steps = 6 if use_fast else 20
    cfg = 1.0 if use_fast else 2.5

    ins = instruction.strip()
    if ins.lower().startswith("keep everything identical"):
        ins = ins[len("keep everything identical"):].lstrip(". ").strip()
    prompt_text = f"Keep everything identical. {ins}" if ins else "Keep everything identical."

    C.purge()
    up = C.upload(src)
    wf: dict = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": EDIT_CLIP, "type": "qwen_image"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": EDIT_VAE}},
        "4": {"class_type": "LoadImage", "inputs": {"image": up}},
        "5": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {"clip": ["2", 0], "vae": ["3", 0], "image1": ["4", 0], "prompt": prompt_text},
        },
        "11": {
            "class_type": "TextEncodeQwenImageEditPlus",
            "inputs": {"clip": ["2", 0], "vae": ["3", 0], "image1": ["4", 0], "prompt": ""},
        },
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
    }

    model_src = ["1", 0]
    if use_fast:
        wf["12"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": model_src, "lora_name": LIGHTNING.name, "strength_model": 1.0},
        }
        model_src = ["12", 0]

    wf["13"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model_src, "shift": 3.0}}
    wf["7"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["13", 0],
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
    wf["9"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "TmpEditRoute", "images": ["8", 0]}}

    out, err = C.run(wf, 900)
    if err:
        raise SystemExit(f"Qwen-Edit失敗: {err}")
    img = C.fetch_pil(out)
    if img is None:
        raise SystemExit("Qwen-Edit出力画像の回収に失敗しました")
    return img


def diff_mask(a: Image.Image, b: Image.Image, threshold: int = 22) -> Image.Image:
    raw_diff = ImageChops.difference(a.convert("L"), b.convert("L"))
    # 背景全体のわずかな輝度揺れで全面マスク化しないよう自動閾値補正
    th = threshold
    for cand_th in (threshold, threshold + 10, threshold + 20, 48):
        th = cand_th
        test = raw_diff.point(lambda p, t=th: 255 if p > t else 0)
        ratio = ImageStat.Stat(test).mean[0] / 255.0
        if ratio < 0.50:
            break
    d = raw_diff.point(lambda p, t=th: 255 if p > t else 0)
    return d.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(radius=10))


def finish_with_flux(src: Image.Image, mask: Image.Image, prompt_text: str, seed: int, denoise: float) -> Image.Image:
    """変化領域のみを本命NSFW Fluxモデルの低denoiseで質感・解剖学仕上げする。"""
    tmp_b = Path("/tmp/dystopia_fin_base.png")
    tmp_m = Path("/tmp/dystopia_fin_mask.png")
    src.save(tmp_b)
    Image.merge("RGB", (mask, mask, mask)).save(tmp_m)

    spec = C.load_flux_spec()
    nodes = C.available_nodes()
    full_prompt = prompt_text.strip()
    if not spec.get("is_nsfw_finetune", False):
        full_prompt = "aidmaNSFWunlock, " + full_prompt

    C.purge()
    ub, um = C.upload(tmp_b), C.upload(tmp_m)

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
                "lora_name": UNLOCK_LORA.name, "strength_model": 0.50, "strength_clip": 0.50,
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

    wf["4"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": clip_src, "text": full_prompt}}
    pos_src = ["4", 0]
    if "FluxGuidance" in nodes:
        wf["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": pos_src, "guidance": 2.0}}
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
            "steps": 18,
            "cfg": 1.0,
            "sampler_name": "dpmpp_2m",
            "scheduler": "beta",
            "denoise": denoise,
        },
    }
    wf["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": vae_src}}
    wf["16"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "TmpFinRoute", "images": ["15", 0]}}

    out, err = C.run(wf, 900)
    if err:
        print("⚠ Flux仕上げスキップ（Edit結果をそのまま採用）:", err)
        return src
    fin_img = C.fetch_pil(out)
    if fin_img is None:
        return src
    return Image.composite(fin_img.resize(src.size, Image.Resampling.LANCZOS), src, mask)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("instruction")
    ap.add_argument("--context", default="", help="全体文脈の英語記述（仕上げ時の整合維持用）")
    ap.add_argument("--no-finish", action="store_true")
    ap.add_argument("--hq", action="store_true")
    ap.add_argument("--denoise", type=float, default=0.45)
    ap.add_argument("--threshold", type=int, default=22)
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    src_path = resolve(a.image)
    if not src_path:
        print("元画像が無い:", a.image)
        return 1

    with Image.open(src_path) as im:
        orig = im.convert("RGB")
    orig_w, orig_h = orig.size
    w, h = snap(orig_w), snap(orig_h)
    work = orig.resize((w, h), Image.Resampling.LANCZOS) if (w, h) != (orig_w, orig_h) else orig

    seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9
    tmp_src = Path("/tmp/dystopia_edit_src.png")
    work.save(tmp_src)

    edited = edit_once(tmp_src, a.instruction, w, h, seed, hq=a.hq).resize((w, h), Image.Resampling.LANCZOS)
    mask = diff_mask(work, edited, a.threshold)
    ratio = ImageStat.Stat(mask).mean[0] / 255.0

    if ratio < 0.004:
        print(f"⚠ 変化領域が極小({ratio:.3%})のためEdit出力をそのまま採用します")
        merged = edited
    else:
        print(f"[edit_route] 変化領域 {ratio:.2%} を検出しマスク外を元ピクセル保護")
        merged = Image.composite(edited, work, mask)
        if not a.no_finish:
            fin_prompt = f"{a.context.strip()}, {a.instruction.strip()}" if a.context.strip() else a.instruction.strip()
            merged = finish_with_flux(merged, mask, fin_prompt, seed + 31, a.denoise)

    if merged.size != (orig_w, orig_h):
        merged = merged.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
    saved_name = C.save_pil_to_raw(merged, ".png")
    print("生成:", [saved_name])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
