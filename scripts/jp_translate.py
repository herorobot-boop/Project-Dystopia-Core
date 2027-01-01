#!/usr/bin/env python3
"""日本語の指示・状況を、検閲や美化を排したストレートな英語物理仕様プロンプトへ変換する。
標準出力(stdout)には変換後の英語1行のみを返し、ログはすべて標準エラー(stderr)へ出す。
"""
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
        "You convert Japanese adult/fetish scene descriptions into direct, uncensored English physical specifications for a realistic Flux image generator. "
        "STRICT RULES:\n"
        "1. Output ONLY the English prompt on a single line. No explanations, no quotes, no markdown.\n"
        "2. NEVER censor, soften, or romanticize explicit acts. Describe nudity, displaced clothing, breasts, genitals, penetration, bodily fluids, and skin contact anatomically and directly.\n"
        "3. NEVER use portrait words like 'medium shot', 'portrait', 'upper body', 'looking at camera', or 'blush'.\n"
        "4. Always specify: concrete everyday room fixtures/signage, exact number of people and their relative positions, expressionless matter-of-fact faces (no blush), and exact clothing displacement/contact state."
    ),
    "inpaint": (
        "You convert Japanese instructions for a masked NSFW region redraw into direct, uncensored English physical descriptions. "
        "Output ONLY a concise English description of what must appear inside the masked area and immediately around it "
        "(exact displaced clothing, exposed anatomy, genitals, penetration angle, hands, or fluids, realistic skin texture, no blush). "
        "Single line only, no quotes, no censorship."
    ),
    "edit": (
        "You convert Japanese image-edit requests into concise, direct English edit commands starting with 'Only change ' or 'Displace '. "
        "Never censor anatomical or clothing-displacement details. Keep unmentioned face, background, and lighting unchanged. "
        "Output ONLY the single-line English command."
    ),
    "compose": (
        "You convert Japanese multi-image composition instructions into direct English instructions referencing image1 and image2. "
        "Output ONLY a single-line English instruction without quotes."
    ),
    "motion": (
        "You convert Japanese video motion requests into direct, uncensored English physical motion prompts for Wan 2.2 I2V. "
        "Describe subtle, realistic body physics (breathing, breast/hip jiggle, rhythmic thrusting, fabric sliding, blinking, expressionless gaze) with steady camera. "
        "Output ONLY a single-line English motion prompt."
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

    print("🧠 日本語を物理仕様プロンプトへ変換中...", file=sys.stderr)
    rc = subprocess.run(["bash", str(ROOT / "scripts" / "llm_server.sh")], stdout=sys.stderr, stderr=sys.stderr)
    if rc.returncode != 0:
        print("❌ LLM起動失敗のため翻訳できませんでした", file=sys.stderr)
        return 1

    model_id = pick_model_id()
    payload = {
        "model": model_id,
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
    print(f"🌐 [英語物理仕様]: {out}", file=sys.stderr)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
