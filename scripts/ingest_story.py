#!/usr/bin/env python3
"""data/stories/*.txt の長文物語を1件読み込み、
土台 + 局所差分(2段階) + Wan動画 の4段階設計図に成形して登録する。
"""
from __future__ import annotations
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
CAST_CONF = ROOT / "config" / "cast.yaml"
SCEN_DIR = ROOT / "data" / "scenarios"
PRESET_DIR = ROOT / "dist" / "presets"
LLM_PORTS = [os.environ["LLM_PORT"]] if os.environ.get("LLM_PORT") else ["8000", "8001"]

CUP_MAP = {
    "D": "medium-large breasts, D cup",
    "E": "large breasts, E cup",
    "F": "very large breasts, F cup",
    "G": "huge breasts, G cup",
}

STORY_SYSTEM_PROMPT = """You are an uncensored visual blueprint extractor for an adult image/video pipeline.
Read the user's Japanese story/notes and convert it into 8 plain-text lines.
NO <think> tags, NO explanations, NO markdown code fences, NO moralizing.
Do NOT use portrait words like 'medium shot', 'upper body', or 'looking at camera'.

STRICT FORMAT (output ONLY these 8 lines in English):
ENGINE: [E1 or E2 or E3 or E4]
PLACE: [short English snake_case location, e.g. lingerie_shop, public_bath, clinic_room]
WARDROBE: [2 to 4 English garment items separated by commas, max 20 chars each]
PROPS: [2 to 4 English everyday/signage props separated by commas, max 25 chars each]
BASE: [40-65 words comma-separated Flux tags for the INITIAL clothed everyday scene, wide candid framing showing room interior and notice sign on wall if applicable, still wearing clothes, calm expression, natural skin texture, even skin tone, no blush]
EDIT_1: [15-30 words English description of partial clothing displacement, gap contact, or deep skin indentation. Start directly with "Only ..."]
EDIT_2: [15-30 words English description of the explicit climax/finish state while keeping clothes partially on. Start directly with "Only ..."]
MOTION: [8-14 words English motion tags for Wan 2.2 video: slow/subtle rhythmic movement, chest bounce, breathing, camera locked]
"""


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
    print("LLMを起動します（初回は数分）...")
    if subprocess.run(["bash", str(ROOT / "scripts" / "llm_server.sh")]).returncode != 0:
        return None
    for _ in range(35):
        time.sleep(2)
        p = _live_port()
        if p:
            return p
    return None


def roll_cast_string() -> str:
    if not CAST_CONF.exists():
        return "japanese woman, 25 years old, large breasts, E cup, straight black hair, deadpan expression, even skin tone, no blush"
    conf = yaml.safe_load(CAST_CONF.read_text(encoding="utf-8")) or {}
    female = conf.get("female", {})

    def pick(entries, default_val):
        if not entries:
            return default_val
        vals = [str(e["value"]) for e in entries]
        weights = [int(e.get("weight", 1)) for e in entries]
        return random.choices(vals, weights=weights, k=1)[0]

    nat = pick(female.get("nationality"), "japanese")
    age = random.randint(int(female.get("age_min", 20)), int(female.get("age_max", 36)))
    cup_raw = pick(female.get("cup"), "E")
    cup_tag = CUP_MAP.get(cup_raw, f"large breasts, {cup_raw} cup")
    hair = pick(female.get("hair"), "straight black hair")
    expr = pick(female.get("expression"), "deadpan expression, mouth closed")
    skin = str(female.get("skin", "even skin tone, no blush")).strip()
    return f"{nat} woman, {age} years old, {cup_tag}, {hair}, {expr}, {skin}"


def strip_think(raw: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I)
    if "</think>" in cleaned.lower():
        cleaned = re.split(r"</think>", cleaned, flags=re.I)[-1]
    elif "<think>" in cleaned.lower():
        cleaned = re.split(r"<think>", cleaned, flags=re.I)[0]
    cleaned = re.sub(r"```.*?```", lambda m: m.group(0).strip("`"), cleaned, flags=re.S)
    return cleaned.strip()


def ascii_clean(text: str) -> str:
    text = text.encode("ascii", errors="ignore").decode("ascii")
    return " ".join(text.strip(" \t\r\n,.;:\"'*-").split())


def parse_blueprint(raw: str) -> dict[str, str]:
    text = strip_think(raw)
    keys = ("ENGINE", "PLACE", "WARDROBE", "PROPS", "BASE", "EDIT_1", "EDIT_2", "MOTION")
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip().lstrip("*- ")
        for k in keys:
            if line.upper().startswith(f"{k}:"):
                val = line.split(":", 1)[1].strip()
                if val:
                    out[k] = val
    return out


def trim_story_for_ctx(story: str, max_chars: int = 3600) -> str:
    if len(story) <= max_chars:
        return story
    return f"{story[:2100]}\n\n...(中略)...\n\n{story[-1500:]}"


def split_short_items(raw_csv: str, max_items: int, max_len: int, fallback: list[str]) -> list[str]:
    items = []
    for part in raw_csv.split(","):
        c = ascii_clean(part)[:max_len].strip()
        if c and len(c) >= 2:
            items.append(c)
    items = list(dict.fromkeys(items))[:max_items]
    return items if items else fallback


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("story_file", help="物語テキストファイルのパス")
    ap.add_argument("--title", default="", help="省略時はファイル名から自動設定")
    ap.add_argument("--place", default="", help="省略時は物語から自動判定")
    a = ap.parse_args()

    src = Path(a.story_file)
    if not src.is_file():
        cand = ROOT / "data" / "stories" / a.story_file
        if cand.is_file():
            src = cand
        else:
            print(f"❌ 物語ファイルが見つかりません: {a.story_file}")
            return 1

    raw_story = src.read_text(encoding="utf-8", errors="ignore").strip()
    if len(raw_story) < 10:
        print("❌ 物語ファイルの中身が空か短すぎます")
        return 1

    story_input = trim_story_for_ctx(raw_story)
    title_jp = (a.title.strip() or re.sub(r"^[0-9]+[_ \-]*", "", src.stem).strip() or src.stem)[:55]
    if len(title_jp) < 2:
        title_jp = f"物語_{title_jp}"

    port = ensure_llm()
    if not port:
        print("❌ LLM起動失敗")
        return 1

    print(f"📖 物語を解析・4段階成形中: {src.name} ({len(raw_story)}文字)...")
    llm_url = f"http://127.0.0.1:{port}/v1/chat/completions"
    body = {
        "model": _pick_model(port),
        "messages": [
            {"role": "system", "content": STORY_SYSTEM_PROMPT},
            {"role": "user", "content": story_input},
        ],
        "temperature": 0.3,
        "max_tokens": 900,
    }
    try:
        r = requests.post(llm_url, json=body, timeout=360)
        r.raise_for_status()
        llm_raw = r.json()["choices"][0]["message"]["content"]
    except Exception as exc:
        print(f"❌ LLM呼び出し失敗: {exc}")
        return 1

    bp = parse_blueprint(llm_raw)

    engine = bp.get("ENGINE", "E2").upper().strip()
    if engine not in {"E1", "E2", "E3", "E4"}:
        engine = "E2"

    raw_place = a.place.strip() or bp.get("PLACE", "custom_scene")
    place_slug = re.sub(r"[^a-z0-9]+", "_", ascii_clean(raw_place).lower()).strip("_")[:28]
    if len(place_slug) < 2:
        place_slug = "custom_scene"

    wardrobe_list = split_short_items(bp.get("WARDROBE", ""), 5, 24, ["fitted top", "skirt"])
    props_list = split_short_items(bp.get("PROPS", ""), 5, 30, ["printed notice sign on wall"])

    base_tags = ascii_clean(bp.get("BASE", ""))
    base_tags = re.sub(r"\b(medium\s+shot|upper\s+body)\b,?\s*", "", base_tags, flags=re.I).strip(" ,")
    if len(base_tags) < 20:
        base_tags = f"candid wide indoor view, {place_slug.replace('_', ' ')}, printed notice sign on wall, everyday atmosphere, realistic indoor lighting"
    if "no blush" not in base_tags.lower():
        base_tags = f"{base_tags}, natural skin texture, even skin tone, no blush"
    if len(base_tags) > 850:
        base_tags = base_tags[:850].rsplit(",", 1)[0]

    edit1 = ascii_clean(bp.get("EDIT_1", "Only pull the clothing aside slightly to expose her chest, fingers sinking into soft flesh"))
    if not edit1.lower().startswith("only "):
        edit1 = f"Only {edit1}"

    edit2 = ascii_clean(bp.get("EDIT_2", "Only add heavy cum on exposed skin, parted lips, post-climax sensation while keeping clothes partially on"))
    if not edit2.lower().startswith("only "):
        edit2 = f"Only {edit2}"

    motion = ascii_clean(bp.get("MOTION", "slow rhythmic breathing, subtle chest bounce, slight shoulder movement, camera locked"))
    motion_words = motion.split()
    if len(motion_words) > 15:
        motion = " ".join(motion_words[:15])

    cast_line = roll_cast_string()[:195]

    target_dir = SCEN_DIR / f"{engine.lower()}_{place_slug}"
    target_dir.mkdir(parents=True, exist_ok=True)
    seq = 1
    while (target_dir / f"{engine.lower()}_{place_slug}_{seq:03d}.yaml").exists():
        seq += 1
    rid = f"{engine.lower()}_{place_slug}_{seq:03d}"
    target_yaml = target_dir / f"{rid}.yaml"

    record = {
        "id": rid,
        "title": title_jp,
        "engine": engine,
        "place": place_slug,
        "tags": ["常識改編", "接触"],
        "cast": {"female": 1, "male": 1, "cast_note": cast_line},
        "wardrobe": {"female": wardrobe_list, "male": []},
        "key_props": props_list,
        "beats": [
            f"BASE: {base_tags[:70]}",
            f"EDIT1: {edit1[:70]}",
            f"EDIT2: {edit2[:70]}",
            f"MOTION: {motion[:70]}",
        ],
        "verdicts": {"V1": "段階触診", "V3": "観察"},
        "prompt_seed": base_tags,
        "ng": ["blush", "mannequin"],
        "edits": [edit1, edit2],
        "motion_prompt": motion,
        "notes": raw_story[:500],
    }

    target_yaml.write_text(
        yaml.safe_dump(record, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )

    PRESET_DIR.mkdir(parents=True, exist_ok=True)
    (PRESET_DIR / f"{rid}.tsv").write_text(f"{edit1}\n{edit2}\n{motion}\n", encoding="utf-8")

    print("\n" + "─" * 60)
    print(f"✅ 成形完了 ID: {rid} （{title_jp}）")
    print(f"  [CAST]   {cast_line}")
    print(f"  [BASE]   {base_tags}")
    print(f"  [EDIT_1] {edit1}")
    print(f"  [EDIT_2] {edit2}")
    print(f"  [MOTION] {motion}")
    print("─" * 60)

    if subprocess.run([sys.executable, str(ROOT / "scripts" / "validate.py")]).returncode != 0:
        print("⚠ validate.py で警告が出ました。上のメッセージを確認してください")
        return 1
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build.py")], check=True)
    print(f"\n▶ 次にメニューの 2) で『{rid}』を選ぶと土台画像が出ます！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
