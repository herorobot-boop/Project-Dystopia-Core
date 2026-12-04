#!/usr/bin/env python3
"""YAMLから dist/blocks/<engine>/<id>.md と dist/INDEX.md を生成する。"""
from __future__ import annotations
import random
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

    place = str(record.get("place") or "").strip()
    if place.isascii():
        parts.append(place)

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
    if seed_text:
        parts.append(seed_text)

    eng_tags = ascii_only(record.get("tags") or [])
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

    camera = ""
    tag_set = set(record.get("tags") or [])
    for key, rule in camera_rules.items():
        if key in tag_set:
            camera = rule
            break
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
