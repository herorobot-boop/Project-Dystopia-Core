#!/usr/bin/env python3
"""Wan2.2 TI2V-5B 微動動画。元画像の縦横比(横長wide/縦長/正方形)を自動維持して動画化する。"""
import argparse
import math
import subprocess
import sys
import time
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

PIXEL_BUDGET = {480: 410_000, 576: 590_000, 720: 900_000}
SEL = C.ROOT / "out" / "selected"
VID_EXTS = (".mp4", ".webm", ".gif")


def resolve_img(arg: str) -> Path | None:
    for p in (Path(arg), C.RAW / arg, SEL / arg, C.COMFY_OUT / arg):
        if p.is_file():
            return p
    return None


def calc_video_dims(img_path: Path, tier: int) -> tuple[int, int]:
    budget = PIXEL_BUDGET[tier]
    with Image.open(img_path) as im:
        iw, ih = im.size
    scale = math.sqrt(budget / max(1, iw * ih))
    w = max(320, int(round((iw * scale) / 32.0)) * 32)
    h = max(320, int(round((ih * scale) / 32.0)) * 32)
    return w, h


def collect_videos(outputs: dict) -> list[str]:
    found: list[str] = []
    for key in ("gifs", "videos", "images"):
        for fn in C.collect(outputs, key):
            if fn.lower().endswith(VID_EXTS) and fn not in found:
                found.append(fn)
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("motion")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--more-motion", action="store_true")
    ap.add_argument("--shift", type=float, default=-1.0)
    ap.add_argument("--frames", type=int, default=121)
    ap.add_argument("--size", type=int, default=576, choices=[480, 576, 720])
    ap.add_argument("--seed", type=int, default=-1)
    a = ap.parse_args()

    src = resolve_img(a.image)
    if not src:
        print("画像が無い:", a.image)
        return 1

    W, H = calc_video_dims(src, a.size)
    if a.fast:
        turbo = Path("/workspace/ComfyUI/models/diffusion_models/Wan2_2-TI2V-5B-Turbo_fp16.safetensors")
        if turbo.exists():
            unet, steps, cfg, shift = turbo.name, 4, 1.0, 8.0
        else:
            unet, steps, cfg, shift = "wan2.2_ti2v_5B_fp16.safetensors", 8, 1.0, 8.0
    else:
        unet, steps, cfg, shift = "wan2.2_ti2v_5B_fp16.safetensors", 25, 5.0, 8.0

    if a.more_motion:
        if a.fast:
            steps, cfg, shift = 6, 1.5, 6.0
        else:
            cfg, shift = 5.5, 5.0
    if a.shift > 0:
        shift = a.shift

    C.purge()
    name = C.upload(src)
    seed = a.seed if a.seed >= 0 else int(time.time() * 1000) % 10**9

    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "wan2.2_vae.safetensors"}},
        "4": {"class_type": "LoadImage", "inputs": {"image": name}},
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": shift}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": a.motion}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": ""}},
        "8": {
            "class_type": "Wan22ImageToVideoLatent",
            "inputs": {
                "vae": ["3", 0],
                "width": W,
                "height": H,
                "length": a.frames,
                "batch_size": 1,
                "start_image": ["4", 0],
            },
        },
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["5", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["8", 0],
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "10": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["9", 0],
                "vae": ["3", 0],
                "tile_size": 512,
                "overlap": 64,
                "temporal_size": 64,
                "temporal_overlap": 8,
            },
        },
        "11": {
            "class_type": "VHS_VideoCombine",
            "inputs": {
                "images": ["10", 0],
                "frame_rate": 24,
                "loop_count": 0,
                "filename_prefix": "TmpVid",
                "format": "video/h264-mp4",
                "pingpong": False,
                "save_output": True,
            },
        },
    }

    print(f"unet={unet} size={W}x{H} steps={steps} cfg={cfg} shift={shift} frames={a.frames}")
    out, err = C.run(wf, 3600, poll=3)
    if err:
        print("失敗:", err)
        return 1
    moved = C.stash(collect_videos(out))
    if not moved:
        print("失敗: 動画ファイルが回収できませんでした")
        return 1
    print("生成:", moved)
    for _v in moved:
        subprocess.run(
            [sys.executable, str(Path(__file__).parent / "discord_notifier.py"), str(C.RAW / _v), a.motion],
            check=False,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
