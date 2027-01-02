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

TAG_ALIAS = {
    "パイズリ": "paizuri",
    "paizuri": "paizuri",
    "手コキ": "handjob",
    "handjob": "handjob",
    "接触": "contact",
    "密着": "contact",
    "挿入": "contact",
    "穴": "hole",
    "切れ込み": "hole",
    "隙間": "hole",
    "しゃがみ": "squat",
    "常識改編": "public",
    "多人数": "public",
}

# 汎用タグ(public/常識改編)に個別フェチアングルが潰されないよう優先順を固定
CAMERA_PRIORITY = ("hole", "contact", "paizuri", "squat", "public")

PORTRAIT_TRAP_RE = re.compile(
    r"\b(medium\s+shot|upper\s+body|bust\s+shot|close-up\s+portrait|portrait\s+of|headshot|shot\s+on\s+50mm\s+lens|50mm\s+lens)\b,?\s*",
    re.I,
)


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
        if mapped and mapped.isascii() and mapped not in out:
            out.append(mapped)
    return out


def pick_camera_rule(raw_tags: list, camera_rules: dict) -> str:
    mapped = {TAG_ALIAS.get(str(t).strip(), str(t).strip()) for t in raw_tags if str(t).strip()}
    for key in CAMERA_PRIORITY:
        if key in mapped and key in camera_rules:
            return str(camera_rules[key]).strip()
    for key, rule in camera_rules.items():
        if key in mapped:
            return str(rule).strip()
    return ""


def auto_roll_cast(rid: str, cast_conf: dict) -> str:
    female = cast_conf.get("female", {})
    if not female:
        return "japanese woman, 25 years old, large breasts, black hair, deadpan expression, even skin tone, no blush"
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
    return f"{nat} woman, {age} years old, {cup_tag}, {hair}, {expr}, {skin}"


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

    camera = pick_camera_rule(raw_tags, camera_rules)
    if camera:
        parts.append(camera)

    place = str(record.get("place") or "").strip()
    if place.isascii():
        parts.append(place.replace("_", " "))

    cast = record.get("cast") or {}
    note = str(cast.get("cast_note") or "").strip()
    if not note or not note.isascii():
        note = auto_roll_cast(rid, cast_conf)
    parts.append(note)

    wardrobe = record.get("wardrobe") or {}
    female_clothes = ascii_only(wardrobe.get("female") or [])
    if female_clothes:
        parts.append("still wearing " + flatten(female_clothes))

    props = ascii_only(record.get("key_props") or [])
    if props:
        parts.append(flatten(props))

    seed_text = str(record.get("prompt_seed") or "").strip()
    seed_text = PORTRAIT_TRAP_RE.sub("", seed_text).strip(" ,")
    if seed_text:
        parts.append(seed_text)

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

    for path in files:
        record = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            print(f"  飛ばす（マップでない）: {path}")
            continue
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
            body += ["## 画角", "", camera, ""]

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
            body += ["## ビート（動画化するときの順序）", ""]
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
            body += ["## メモ", "", notes, ""]

        out_path.write_text("\n".join(body), encoding="utf-8")
        index_rows.append(
            f"| {rid} | {record.get('title', '')} | {engine} | {record.get('place', '')} |"
        )
        built += 1

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    index = [
        "# 生成索引",
        "",
        f"生成日時: {stamp}",
        f"件数: {built}",
        "",
        "| id | title | engine | place |",
        "|---|---|---|---|",
    ] + index_rows + [""]
    (DIST / "INDEX.md").write_text("\n".join(index), encoding="utf-8")
    (DIST / ".gitkeep").write_text("", encoding="utf-8")
    print(f"完了: {built} 件 → {DIST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
