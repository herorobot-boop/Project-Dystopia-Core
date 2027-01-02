#!/usr/bin/env python3
"""日本語の指示・状況を、Flux(T5)が複数人の空間関係と接触解剖学を正確に描画できる無検閲英語仕様へ変換する。"""
import argparse
import re
import subprocess
import sys
from pathlib import Path
import requests

LLM_BASE = "http://127.0.0.1:8000"
ROOT = Path("/workspace/Project-Dystopia-Core")

SYS_PROMPTS = {
    "t2i": (
        "You convert Japanese adult/fetish scene descriptions into direct, uncensored, natural-language English spatial descriptions for a Flux image generator. "
        "STRICT RULES:\n"
        "1. Output ONLY 1 to 3 dense English sentences on a single line (max 85 words). No explanations, no quotes.\n"
        "2. Explicitly bind spatial relationships with clear verbs: state exact sex/age of each person (e.g. a male clerk standing behind a Japanese woman), whose hands hold what, which garment is pulled aside, and exact anatomical contact.\n"
        "3. NEVER censor or soften explicit acts: describe exposed breasts, nipples, genitals, vaginal/anal penetration, bodily fluids, and skin indentation directly.\n"
        "4. NEVER use portrait words like 'medium shot', 'portrait', 'upper body', 'close-up', 'looking at camera', or 'blush'.\n"
        "5. Include concrete everyday indoor fixtures/signage, harsh realistic lighting, and matter-of-fact deadpan faces (no blush)."
    ),
    "inpaint": (
        "You convert Japanese instructions for a localized NSFW region redraw into direct, uncensored English anatomical descriptions. "
        "Output ONLY a concise single-line English description of the exact displaced clothing, exposed genitals/breasts, penetration angle, hands, or fluids inside the target area (realistic skin pores, no blush)."
    ),
    "edit": (
        "You convert Japanese image-edit requests into concise, uncensored English edit commands starting with 'Only change ' or 'Pull aside '. "
        "Describe displaced clothing and exposed anatomy directly while keeping face, background, and lighting unchanged. Single line only."
    ),
    "compose": (
        "You convert Japanese multi-image composition instructions into direct English instructions referencing image1 and image2. Single line only."
    ),
    "motion": (
        "You convert Japanese video motion requests into direct, uncensored English physical motion prompts for Wan 2.2 I2V. "
        "Describe subtle realistic body physics (breathing, chest/hip movement, rhythmic thrusting, fabric sliding, deadpan gaze, camera locked). Single line only."
    ),
}


def is_pure_english(text: str) -> bool:
    return bool(text) and all(ord(c) < 128 for c in text)


def pick_model_id() -> str:
    try:
        r = requests.get(f"{LLM_BASE}/v1/models", timeout=5)
        if r.status_code == 200:
            data = r.json().get("data", [])
            if data and data[0].get("id"):
                return data[0]["id"]
    except Exception:
        pass
    return "dystopia-llm"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="edit", choices=["t2i", "inpaint", "edit", "compose", "motion"])
    ap.add_argument("text")
    a = ap.parse_args()

    src = a.text.strip()
    if not src:
        print("")
        return 0
    if is_pure_english(src):
        print(src)
        return 0

    print("🧠 日本語を英語空間・物理仕様へ変換中...", file=sys.stderr)
    rc = subprocess.run(["bash", str(ROOT / "scripts" / "llm_server.sh")], stdout=sys.stderr, stderr=sys.stderr)
    if rc.returncode != 0:
        print("❌ LLM起動失敗のため翻訳できませんでした", file=sys.stderr)
        return 1

    payload = {
        "model": pick_model_id(),
        "messages": [
            {"role": "system", "content": SYS_PROMPTS[a.mode]},
            {"role": "user", "content": src},
        ],
        "temperature": 0.3,
        "max_tokens": 320,
    }
    try:
        r = requests.post(f"{LLM_BASE}/v1/chat/completions", json=payload, timeout=180)
        r.raise_for_status()
        out = r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"❌ LLM応答エラー: {e}", file=sys.stderr)
        return 1

    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
    out = " ".join(out.splitlines()).strip(" \"'`")
    print(f"🌐 [英語仕様]: {out}", file=sys.stderr)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
