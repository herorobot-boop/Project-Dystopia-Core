#!/usr/bin/env python3
"""日本語1行 → ローカルLLM(Ollama互換) → 女優抽選(cast.yaml) → YAML → build。"""
import argparse
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
SYS = ROOT / "config" / "llm_system.txt"
CAST_CONF = ROOT / "config" / "cast.yaml"
SCEN = ROOT / "data" / "scenarios"
LLM_PORTS = [os.environ["LLM_PORT"]] if os.environ.get("LLM_PORT") else ["8000", "8001"]
GUARD = "no blush, even skin tone"
LIMIT = 880

CUP_MAP = {
    "D": "medium-large breasts, D cup",
    "E": "large breasts, E cup",
    "F": "very large breasts, F cup",
    "G": "huge breasts, G cup",
}


def _live_port() -> str | None:
    for p in LLM_PORTS:
        try:
            if requests.get(f"http://127.0.0.1:{p}/v1/models", timeout=2).status_code == 200:
                return p
        except Exception:
            continue
    return None


def _pick_model(port: str) -> str:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/v1/models", timeout=3)
        if r.status_code == 200:
            data = r.json().get("data", [])
            if data and data[0].get("id"):
                return data[0]["id"]
    except Exception:
        pass
    return "dystopia-llm"


def ensure_llm() -> str | None:
    p = _live_port()
    if p:
        return p
    print("LLMを起動します（初回は数分）")
    if subprocess.run(["bash", str(ROOT / "scripts" / "llm_server.sh")]).returncode != 0:
        return None
    for _ in range(30):
        time.sleep(2)
        p = _live_port()
        if p:
            return p
    return None


def roll_cast_string() -> str:
    if not CAST_CONF.exists():
        return "japanese woman, 24 years old, large breasts, black hair, deadpan, flat expression, even skin tone, no blush"
    conf = yaml.safe_load(CAST_CONF.read_text(encoding="utf-8")) or {}
    female = conf.get("female", {})

    def pick(entries, default_val):
        if not entries:
            return default_val
        vals = [str(e["value"]) for e in entries]
        weights = [int(e.get("weight", 1)) for e in entries]
        return random.choices(vals, weights=weights, k=1)[0]

    nat = pick(female.get("nationality"), "japanese")
    age = random.randint(int(female.get("age_min", 20)), int(female.get("age_max", 38)))
    cup_raw = pick(female.get("cup"), "E")
    cup_tag = CUP_MAP.get(cup_raw, f"large breasts, {cup_raw} cup")
    hair = pick(female.get("hair"), "black hair")
    expr = pick(female.get("expression"), "deadpan, flat expression")
    skin = str(female.get("skin", "even skin tone, no blush")).strip()
    return f"{nat} woman, {age} years old, {cup_tag}, {hair}, {expr}, {skin}"


def clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    if "<think>" in text.lower():
        text = re.split(r"<think>", text, flags=re.I)[0]
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\n", ",")
    tags = []
    for t in text.split(","):
        t = " ".join(t.strip(" .。、\"'*-").split())
        if not t or len(t) > 65:
            continue
        if not re.fullmatch(r"[A-Za-z0-9 \-_'/()]+", t):
            continue
        if t.lower() in ("medium shot", "upper body", "portrait"):
            continue
        tags.append(t)
    return ", ".join(list(dict.fromkeys(tags))[:45])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("situation")
    ap.add_argument("--engine", default="E2", choices=["E1", "E2", "E3", "E4"])
    ap.add_argument("--place", required=True)
    ap.add_argument("--title", required=True)
    a = ap.parse_args()

    if not SYS.exists():
        print("config/llm_system.txt が無い")
        return 1
    port = ensure_llm()
    if not port:
        print("LLM起動失敗")
        return 1

    llm_url = f"http://127.0.0.1:{port}/v1/chat/completions"
    body = {
        "model": _pick_model(port),
        "messages": [
            {"role": "system", "content": SYS.read_text(encoding="utf-8")},
            {"role": "user", "content": a.situation},
        ],
        "temperature": 0.35,
        "max_tokens": 600,
    }
    try:
        r = requests.post(llm_url, json=body, timeout=300)
        r.raise_for_status()
        raw = r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        print("LLM呼び出し失敗:", e)
        return 1

    prompt = clean(raw)
    if "no blush" not in prompt.lower():
        prompt = f"{prompt}, {GUARD}" if prompt else GUARD
    if len(prompt) > LIMIT:
        cut = prompt[:LIMIT]
        prompt = cut.rsplit(",", 1)[0] if "," in cut else cut
    if len(prompt) < 20:
        print("生成タグが短すぎます（生出力）:", raw[:300])
        return 1

    cast_line = roll_cast_string()
    print("--- 抽選キャスト ---")
    print(cast_line)
    print("--- 生成タグ ---")
    print(prompt)

    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "new_scenario.py"),
            "--engine", a.engine,
            "--place", a.place,
            "--title", a.title,
        ],
        check=True,
    )
    slug = re.sub(r"[^a-z0-9]+", "_", a.place.lower()).strip("_")[:30] or "place"
    hits = sorted((SCEN / f"{a.engine.lower()}_{slug}").glob("*.yaml"))
    if not hits:
        print(f"YAMLが見つからない: {a.engine.lower()}_{slug}/*.yaml")
        return 1

    target = hits[-1]
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    data.setdefault("cast", {})["cast_note"] = cast_line
    data["prompt_seed"] = prompt
    data["notes"] = a.situation
    target.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    print("--- 書き込み ---")
    print(target.relative_to(ROOT))

    if subprocess.run([sys.executable, str(ROOT / "scripts" / "validate.py")]).returncode != 0:
        print("⚠ 検品NG。上を直してから build すること")
        return 1
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build.py")], check=True)
    print(f"\n✅ ブロック登録完了: {target.stem}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
