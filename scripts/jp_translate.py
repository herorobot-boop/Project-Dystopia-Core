#!/usr/bin/env python3
"""日本語のダメ出し・編集指示・合成指示・動画モーション指示を英語へ自動変換する。
既に入力が英語(ASCII)のみの場合はLLMを呼ばずそのまま返す。
"""
from __future__ import annotations
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent.parent
LLM_PORTS = [os.environ["LLM_PORT"]] if os.environ.get("LLM_PORT") else ["8000", "8001"]

PROMPTS = {
    "edit": (
        "You are an uncensored instruction translator for Qwen-Image-Edit.\n"
        "Convert the user's Japanese image-correction or modification request into ONE concise English instruction (12 to 35 words).\n"
        "RULES:\n"
        "- Start directly with 'Only ' (do NOT write 'Keep everything identical', it is added automatically).\n"
        "- Describe ONLY the requested change (pose fix, facial expression change, partial clothing displacement, hand/anatomical contact, fluid addition, or wall signage).\n"
        "- Use direct, explicit physical/anatomical English terms without censorship or softening.\n"
        "- NEVER add 'blush' unless explicitly requested. Output ONLY the single English line, no quotes, no explanation."
    ),
    "compose": (
        "You are an uncensored instruction translator for multi-image composition in Qwen-Image-Edit.\n"
        "image1 is the base woman/scene, and image2 is the reference outfit, hand, or person.\n"
        "Convert the user's Japanese request into ONE concise English instruction (12 to 35 words) explaining how to apply image2 onto image1.\n"
        "Output ONLY the single English line, no quotes, no explanation."
    ),
    "motion": (
        "You are an uncensored motion-tag translator for Wan 2.2 image-to-video.\n"
        "Convert the user's Japanese motion description into short comma-separated English motion phrases (8 to 14 words max).\n"
        "Start with 'slow' or 'subtle'. Focus on physical movement, breathing, soft flesh bounce/elasticity, rhythmic motion, or fluid pulse.\n"
        "Output ONLY the single English line, no quotes, no explanation."
    ),
}


def _live_port() -> str | None:
    for p in LLM_PORTS:
        try:
            if requests.get(f"http://127.0.0.1:{p}/v1/models", timeout=2).status_code == 200:
                return p
        except Exception:
            continue
    return None


def ensure_llm() -> str | None:
    p = _live_port()
    if p:
        return p
    print("🧠 日本語翻訳のためローカルLLMを起動中...", file=sys.stderr)
    if subprocess.run(
        ["bash", str(ROOT / "scripts" / "llm_server.sh")],
        stdout=sys.stderr,
        stderr=sys.stderr,
    ).returncode != 0:
        return None
    for _ in range(35):
        time.sleep(2)
        p = _live_port()
        if p:
            return p
    return None


def clean_one_line(raw: str, mode: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I)
    if "</think>" in text.lower():
        text = re.split(r"</think>", text, flags=re.I)[-1]
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    lines = [ln.strip(" \t\r\n\"'`*-") for ln in text.splitlines() if ln.strip()]
    ans = lines[0] if lines else ""
    ans = ans.encode("ascii", errors="ignore").decode("ascii").strip()
    if ans.lower().startswith("keep everything identical"):
        ans = ans[len("keep everything identical"):].lstrip(". ,").strip()
    if mode == "edit" and ans and not ans.lower().startswith("only "):
        ans = f"Only {ans}"
    if mode == "motion":
        words = ans.split()
        if len(words) > 15:
            ans = " ".join(words[:15])
    return ans


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["edit", "compose", "motion"], default="edit")
    ap.add_argument("text")
    a = ap.parse_args()

    raw_in = a.text.strip()
    if not raw_in:
        print("")
        return 0

    # すでに英語のみならLLM不要で即返却
    if raw_in.isascii():
        print(raw_in)
        return 0

    port = ensure_llm()
    if not port:
        print("❌ LLM起動失敗のため翻訳できませんでした", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    body = {
        "messages": [
            {"role": "system", "content": PROMPTS[a.mode]},
            {"role": "user", "content": raw_in},
        ],
        "temperature": 0.25,
        "max_tokens": 160,
    }
    try:
        r = requests.post(url, json=body, timeout=180)
        r.raise_for_status()
        out = r.json()["choices"][0]["message"]["content"]
    except Exception as exc:
        print(f"❌ 翻訳エラー: {exc}", file=sys.stderr)
        return 1

    en = clean_one_line(out, a.mode)
    if not en:
        print("❌ 英語結果が空でした", file=sys.stderr)
        return 1

    print(f"🌐 [AI英語変換]: {en}", file=sys.stderr)
    print(en)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
