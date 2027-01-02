#!/usr/bin/env python3
"""YAMLから dist/blocks/<engine>/<id>.md・dist/presets/<id>.tsv・dist/INDEX.md を生成する。"""
from __future__ import annotations
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCEN_DIR = ROOT / "data" / "scenarios"
STYLE_PATH = ROOT / "config" / "style.yaml"
CAST_PATH = ROOT / "config" / "cast.yaml"
DIST = ROOT / "dist"

CUP_MAP = {
    "D": "medium-large breasts, D cup",
    "E": "large breasts, E cup",
    "F": "very large breasts, F cup",
    "G": "huge breasts, G cup",
}

MALE_BUILD = {
    "average build": "average-build",
    "slim build": "slim",
    "stocky build": "stocky",
}

TAG_ALIAS = {
    "パイズリ": "paizuri",
    "paizuri": "paizuri",
    "手コキ": "handjob",
    "handjob": "handjob",
    "接触": "contact",
    "密着": "contact",
    "挿入": "contact",
    "結合": "contact",
    "採寸": "sokutei",
    "試着": "fitting",
    "触診": "medical examination",
    "穴": "hole",
    "切れ込み": "hole",
    "隙間": "hole",
    "しゃがみ": "squat",
    "常識改編": "public",
    "多人数": "public",
    "密室": "private locked room",
    "立ち": "standing",
    "座位": "sitting",
    "寝そべり": "lying down",
    "四つん這い": "on all fours",
    "壁際": "against wall",
    "背後": "from behind",
}

PLACE_JA_FALLBACK = (
    ("男子トイレ", "station building men's public restroom with urinals"),
    ("menstoi", "station building men's public restroom with urinals"),
    ("更衣室", "sports gym open locker room without partitions"),
    ("kaikin", "sports gym open locker room without partitions"),
    ("採寸", "department store open fitting event space"),
    ("催事", "department store open fitting event space"),
    ("sokutei", "department store open fitting event space"),
    ("ランジェリー", "bright lingerie shop interior with display racks"),
    ("銭湯", "public bathhouse changing and washing area"),
    ("温泉", "traditional hot spring inn room"),
    ("マッサージ", "massage parlor treatment room"),
    ("エステ", "beauty salon oil treatment room"),
    ("ジム", "fitness gym floor with mirrors"),
    ("病院", "medical clinic examination room"),
    ("検診", "medical clinic examination room"),
    ("触診", "medical clinic examination room"),
    ("美容室", "hair salon shampoo station"),
    ("エレベーター", "elevator cabin interior"),
    ("図書館", "quiet library book stacks"),
    ("ネットカフェ", "internet cafe private booth"),
    ("カフェ", "modern cafe counter and seating"),
    ("部室", "school clubroom interior"),
    ("こたつ", "home improvement store kotatsu display area"),
    ("トイレ", "public restroom interior"),
    ("オフィス", "office room interior"),
    ("電車", "commuter train cabin"),
)

IGNORE_PLACEHOLDERS = {"", "sample_place", "sample place", "仮の場所", "custom_scene"}
CAMERA_PRIORITY = ("sokutei", "hole", "contact", "paizuri", "squat", "public")
LOWER_ANCHOR = "thighs and knees visible inside the frame"

PORTRAIT_TRAP_RE = re.compile(
    r"\b(medium\s+shot|upper\s+body|bust\s+shot|close-up\s+portrait|portrait\s+of|headshot|shot\s+on\s+50mm\s+lens|50mm\s+lens)\b,?\s*",
    re.I,
)
EXPLICIT_CONTACT_TAGS = {"挿入", "結合", "パイズリ", "paizuri", "手コキ", "handjob"}


def load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def flatten(items) -> str:
    return ", ".join(str(x).strip() for x in items if str(x).strip())


def ascii_only(items) -> list[str]:
    out = []
    for x in items:
        s = str(x).strip()
        if s and s.isascii():
            out.append(s)
    return out


def tags_to_english(items) -> list[str]:
    out = []
    for raw in items:
        key = str(raw).strip()
        mapped = TAG_ALIAS.get(key, key)
        if mapped and mapped.isascii() and mapped != "sokutei" and mapped not in out:
            out.append(mapped)
    return out


def place_to_english(record: dict) -> str:
    explicit = str(record.get("place_en") or "").strip()
    if explicit and explicit.lower() not in IGNORE_PLACEHOLDERS and explicit.isascii():
        return explicit.replace("_", " ")
    place = str(record.get("place") or "").strip()
    if place and place.lower() not in IGNORE_PLACEHOLDERS and place.isascii():
        return place.replace("_", " ")
    haystack = f"{place} {record.get('id', '')} {record.get('title', '')}".lower()
    for key, eng in PLACE_JA_FALLBACK:
        if key.lower() in haystack:
            return eng
    return ""


def pick_camera_rule(raw_tags: list, rid: str, camera_rules: dict) -> str:
    mapped = {TAG_ALIAS.get(str(t).strip(), str(t).strip()) for t in raw_tags if str(t).strip()}
    if "sokutei" in rid.lower():
        mapped.add("sokutei")
    for key in CAMERA_PRIORITY:
        if key in mapped and key in camera_rules:
            return str(camera_rules[key]).strip()
    return ""


def male_line(record: dict, cast_conf: dict, raw_tags: list) -> str:
    cast = record.get("cast") or {}
    try:
        need = int(cast.get("male") or 0)
    except (TypeError, ValueError):
        need = 0
    if need < 1:
        return ""
    conf = cast_conf.get("male", {})
    rng = random.Random(f"{record.get('id', 'x')}_male")
    builds = conf.get("build") or []
    if builds:
        vals = [str(e["value"]) for e in builds]
        weights = [int(e.get("weight", 1)) for e in builds]
        build = rng.choices(vals, weights=weights, k=1)[0]
    else:
        build = "average build"
    age = rng.randint(int(conf.get("age_min", 22)), int(conf.get("age_max", 52)))
    b_adj = MALE_BUILD.get(build, "average-build")

    wardrobe = record.get("wardrobe") or {}
    male_clothes = ascii_only(wardrobe.get("male") or [])
    has_explicit = any(str(t).strip() in EXPLICIT_CONTACT_TAGS for t in raw_tags)

    if male_clothes:
        dress_part = f"wearing {flatten(male_clothes)}"
    elif has_explicit:
        dress_part = "standing right next to her in physical contact"
    else:
        dress_part = "clothed male staff standing close beside her"

    if need == 1:
        return f"accompanied by one {age}-year-old {b_adj} japanese man ({dress_part})"
    return f"surrounded by {need} japanese men ({b_adj}, {dress_part})"


def auto_roll_cast(rid: str, cast_conf: dict) -> str:
    female = cast_conf.get("female", {})
    if not female:
        return "25-year-old japanese woman, large breasts, black hair, deadpan expression, even skin tone, no blush"
    rng = random.Random(rid)

    def pick(entries, default_val):
        if not entries:
            return default_val
        vals = [str(e["value"]) for e in entries]
        weights = [int(e.get("weight", 1)) for e in entries]
        return rng.choices(vals, weights=weights, k=1)[0]

    nat = pick(female.get("nationality"), "japanese")
    age = rng.randint(int(female.get("age_min", 20)), int(female.get("age_max", 38)))
    cup_raw = pick(female.get("cup"), "E")
    cup_tag = CUP_MAP.get(cup_raw, f"large breasts, {cup_raw} cup")
    hair = pick(female.get("hair"), "black hair")
    expr = pick(female.get("expression"), "deadpan, flat expression")
    skin = str(female.get("skin", "even skin tone, no blush")).strip()
    return f"{age}-year-old {nat} woman, {cup_tag}, {hair}, {expr}, {skin}"


def dedupe_csv(text: str) -> str:
    seen = set()
    result = []
    for token in text.split(","):
        clean = " ".join(token.strip().split())
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            result.append(clean)
    return ", ".join(result)


def compose(record: dict, style: dict, camera_rules: dict, cast_conf: dict):
    parts: list[str] = []
    rid = str(record.get("id", "default"))
    raw_tags = record.get("tags") or []
    framing = str(record.get("framing") or "wide").lower()

    place_en = place_to_english(record)
    if place_en:
        parts.append(f"Inside {place_en}")

    camera = pick_camera_rule(raw_tags, rid, camera_rules)
    if camera:
        parts.append(camera)

    cast = record.get("cast") or {}
    note = str(cast.get("cast_note") or "").strip()
    if not note or not note.isascii():
        note = auto_roll_cast(rid, cast_conf)
    parts.append(note)

    male = male_line(record, cast_conf, raw_tags)
    if male:
        parts.append(male)

    wardrobe = record.get("wardrobe") or {}
    female_clothes = ascii_only(wardrobe.get("female") or [])
    if female_clothes:
        parts.append("she is wearing " + flatten(female_clothes))

    props = ascii_only(record.get("key_props") or [])
    if props:
        parts.append(flatten(props))

    seed_text = str(record.get("prompt_seed") or "").strip()
    seed_text = PORTRAIT_TRAP_RE.sub("", seed_text).strip(" ,")
    if seed_text:
        parts.append(seed_text)

    if framing in ("wide", "tall"):
        parts.append(LOWER_ANCHOR)

    eng_tags = tags_to_english(raw_tags)
    if eng_tags:
        parts.append(flatten(eng_tags))

    guard = str(style.get("positive_guard") or "").strip()
    if guard:
        parts.append(guard)
    suffix = str(style.get("positive_suffix") or "").strip()
    if suffix:
        parts.append(suffix)

    positive = dedupe_csv(", ".join(p for p in parts if p))
    negative_items = list(style.get("default_ng") or []) + list(record.get("ng") or [])
    negative = dedupe_csv(flatten(negative_items))
    return positive, negative, camera


def main() -> int:
    if not SCEN_DIR.exists():
        print("YAMLフォルダがない", file=sys.stderr)
        return 1
    style = load_yaml(STYLE_PATH)
    cast_conf = load_yaml(CAST_PATH)
    camera_rules = style.get("camera_rules", {}) or {}
    files = sorted(p for p in SCEN_DIR.rglob("*.yaml") if p.name != "_template.yaml")
    if not files:
        print("YAMLが1件もない", file=sys.stderr)
        return 1

    DIST.mkdir(parents=True, exist_ok=True)
    preset_dir = DIST / "presets"
    preset_dir.mkdir(parents=True, exist_ok=True)
    index_rows: list[str] = []
    built = 0
    warn = 0

    for path in files:
        record = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            print(f"  飛ばす: {path}")
            continue
        if not place_to_english(record):
            print(f"  ⚠ 場所の英語解決不可（place_en 推奨）: {path.name}")
            warn += 1
        rid = str(record.get("id", path.stem))
        engine = str(record.get("engine", "E2"))
        positive, negative, camera = compose(record, style, camera_rules, cast_conf)
        out_dir = DIST / "blocks" / engine.lower()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{rid}.md"

        body = [
            f"# {record.get('title', rid)}",
            "",
            f"- id: `{rid}`",
            f"- engine: {engine}",
            f"- place: {record.get('place', '')}",
            f"- framing: {record.get('framing', 'wide')}",
            f"- tags: {flatten(record.get('tags', []))}",
            "",
            "## POSITIVE",
            "",
            "```",
            positive,
            "```",
            "",
            "## NEGATIVE（実CFG 2.0以上のときだけ効く）",
            "",
            "```",
            negative,
            "```",
            "",
        ]
        if camera:
            body += ["## 角度", "", camera, ""]

        edits = record.get("edits")
        motion_prompt = str(record.get("motion_prompt") or "").strip()
        if isinstance(edits, list) and len(edits) >= 2:
            e1, e2 = str(edits[0]).strip(), str(edits[1]).strip()
            (preset_dir / f"{rid}.tsv").write_text(f"{e1}\n{e2}\n{motion_prompt}\n", encoding="utf-8")
            body += [
                "## 差分・動画設計図",
                "",
                f"- EDIT_1: `{e1}`",
                f"- EDIT_2: `{e2}`",
                f"- MOTION: `{motion_prompt}`",
                "",
            ]

        beats = record.get("beats", [])
        if beats:
            body += ["## ビート", ""]
            for i, beat in enumerate(beats, start=1):
                body.append(f"{i}. {beat}")
            body.append("")
        verdicts = record.get("verdicts", {})
        if verdicts:
            body += ["## 判定機構", ""]
            for key, value in verdicts.items():
                body.append(f"- {key}: {value}")
            body.append("")
        notes = record.get("notes", "")
        if notes:
            body += ["## メモ", "", str(notes), ""]

        out_path.write_text("\n".join(body), encoding="utf-8")
        index_rows.append(f"| {rid} | {record.get('title', '')} | {engine} | {record.get('place', '')} |")
        built += 1

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    index = [
        "# 生成索引",
        "",
        f"生成日時: {stamp}",
        f"件数: {built}",
        f"場所英語なし: {warn}",
        "",
        "| id | title | engine | place |",
        "|---|---|---|---|",
    ] + index_rows + [""]
    (DIST / "INDEX.md").write_text("\n".join(index), encoding="utf-8")
    (DIST / ".gitkeep").write_text("", encoding="utf-8")
    print(f"完了: {built} 件 → {DIST.relative_to(ROOT)}（場所英語なし {warn}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
