#!/usr/bin/env python3
"""import_tsv.py から呼ばれ、台帳1行を「土台生成 → マスク局所再描画 → (任意で)微動動画」で実行する。"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
RAW = ROOT / "out" / "raw"
BY_PLACE = ROOT / "out" / "by_place"

NAME_RE = re.compile(r"\b([0-9]{4,}\.(?:png|jpg|jpeg|webp|mp4|webm))\b")
GEN_LINE_RE = re.compile(r"生成:\s*\[([^\]]*)\]")
TRAP_RE = re.compile(r"\b(medium\s+shot|upper\s+body|portrait|looking\s+at\s+(?:viewer|camera)|blush)\b,?\s*", re.I)
LEAD_FRAMING_RE = re.compile(
    r"^(?:cowboy\s+shot|upper\s+body|close-up|pov|from\s+below|from\s+above|over\s+the\s+shoulder|mirror\s+reflection)\s*,?\s*",
    re.I,
)

EXPR_MAP = {
    "expressionless": "deadpan expression, calm stoic face, neutral gaze, no blush",
    "shy": "averted gaze, hesitant expression, lips pressed together, no blush",
    "pleasure": "pleasure expression, parted lips, half-closed eyes, trembling breath, no blush",
    "smug": "smug expression, confident subtle smirk, teasing downward gaze, no blush",
}

PUBLIC_PLACES = (
    "shop", "toilet", "bath", "office", "train", "library",
    "gym", "cafe", "kotatsu", "dressing", "fitting", "laundry", "este", "studio",
)


def run_step(cmd: list[str], capture_only: bool = False) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if not capture_only and res.stdout.strip():
        print(res.stdout.strip())
    if res.returncode != 0:
        err_msg = (res.stdout + "\n" + res.stderr).strip()[-700:]
        print(f"❌ サブコマンド失敗:\n{err_msg}", file=sys.stderr)
        raise SystemExit(res.returncode)
    return res.stdout.strip()


def pick_file(stdout: str, exts: tuple[str, ...] = ("png", "jpg", "jpeg", "webp")) -> str:
    """`生成: [...]` 行を最優先で読み、期待する拡張子で絞る。"""
    suffixes = tuple(f".{e.lstrip('.')}" for e in exts)
    for line in reversed(stdout.splitlines()):
        m = GEN_LINE_RE.search(line)
        if m:
            for token in reversed(re.findall(r"[0-9]{4,}\.[a-z0-9]+", m.group(1))):
                if token.lower().endswith(suffixes):
                    return token
    hits = [h for h in NAME_RE.findall(stdout) if h.lower().endswith(suffixes)]
    if not hits:
        raise SystemExit(f"❌ 出力ファイル名が取得できませんでした（{suffixes}）: {stdout[-200:]}")
    return hits[-1]


def translate(text: str, mode: str) -> str:
    t = text.strip()
    if not t:
        return ""
    out = run_step([PY, str(ROOT / "scripts" / "jp_translate.py"), "--mode", mode, t], capture_only=True)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    return lines[-1] if lines else t


def infer_framing(place: str, instruction_raw: str) -> str:
    low = instruction_raw.lower()
    if low.startswith(("close-up", "pov")):
        return "close"
    if low.startswith("upper body"):
        return "two"
    if any(k in place.lower() for k in PUBLIC_PLACES):
        return "wide"
    return "two"


def infer_mask_preset(ins_en: str) -> str:
    low = ins_en.lower()
    has_chest = bool(re.search(r"\b(nipple|nipples|breast|breasts|paizuri|bra|cleavage|chest|topless)\b", low))
    has_groin = bool(re.search(
        r"\b(panties|panty|skirt|vagina|pussy|penis|cock|inserted|penetration|groin|crotch|handjob|cum|creampie)\b",
        low,
    ))
    if has_chest and has_groin:
        return "both"
    if has_chest:
        return "chest"
    if re.search(r"\b(squat|squatting|kneeling|straddling|under\s+desk|kotatsu)\b", low):
        return "lower"
    return "groin"


def stash_by_place(src_file: Path, place: str) -> Path:
    BY_PLACE.mkdir(parents=True, exist_ok=True)
    idx = 1
    while True:
        cand = BY_PLACE / f"{place}_{idx:02d}{src_file.suffix}"
        if not cand.exists():
            shutil.copy2(src_file, cand)
            return cand
        idx += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--place", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--concept", required=True)
    ap.add_argument("--instruction", required=True)
    ap.add_argument("--motion", default="")
    ap.add_argument("--expression", default="")
    ap.add_argument("--preset", default="auto", choices=["auto", "chest", "groin", "both", "lower"])
    ap.add_argument("--framing", default="auto", choices=["auto", "wide", "two", "tall", "close"])
    ap.add_argument("--video-size", type=int, default=480, choices=[480, 576, 720])
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--hires", action="store_true")
    ap.add_argument("--no-video", action="store_true")
    a = ap.parse_args()

    skip_video = a.no_video or os.environ.get("GEN_NO_VIDEO") == "1"
    framing = infer_framing(a.place, a.instruction) if a.framing == "auto" else a.framing

    concept_en = translate(f"{a.place.replace('_', ' ')}, {a.concept}", "t2i")
    concept_en = TRAP_RE.sub("", concept_en).strip(" ,")
    if a.expression:
        expr_tag = EXPR_MAP.get(a.expression.strip().lower(), a.expression.strip())
        concept_en = f"{concept_en}, {expr_tag}"

    print(f"[1/3] 土台生成 ({framing}): {a.title}")
    gen_cmd = [PY, str(ROOT / "scripts" / "gen_still.py"), "--raw-prompt", concept_en, "--framing", framing, "--n", "1"]
    if a.fast:
        gen_cmd.append("--fast")
    if a.hires:
        gen_cmd.append("--hires")
    base_name = pick_file(run_step(gen_cmd), ("png", "jpg", "jpeg", "webp"))

    clean_ins = a.instruction.strip()
    while LEAD_FRAMING_RE.match(clean_ins):
        clean_ins = LEAD_FRAMING_RE.sub("", clean_ins).strip()
    ins_en = translate(clean_ins or a.instruction, "inpaint")
    preset = infer_mask_preset(ins_en) if a.preset == "auto" else a.preset

    print(f"[2/3] 局所マスク再描画 (preset={preset}): {base_name}")
    inp_out = run_step([
        PY, str(ROOT / "scripts" / "inpaint_still.py"),
        str(RAW / base_name), ins_en, "--preset", preset, "--denoise", "0.92",
    ])
    still_name = pick_file(inp_out, ("png", "jpg", "jpeg", "webp"))
    final_path = RAW / still_name

    if not skip_video and a.motion.strip():
        motion_en = translate(a.motion, "motion")
        print(f"[3/3] 微動動画化: {still_name}")
        subprocess.run(["bash", str(ROOT / "scripts" / "provision.sh"), "video"], check=True)
        vid_cmd = [PY, str(ROOT / "scripts" / "wan5b_i2v.py"), str(final_path), motion_en]
        if a.fast:
            vid_cmd.extend(["--fast", "--frames", "81", "--size", "480"])
        else:
            vid_cmd.extend(["--frames", "121", "--size", str(a.video_size)])
        vid_out = run_step(vid_cmd)
        final_path = RAW / pick_file(vid_out, ("mp4", "webm"))

    placed = stash_by_place(final_path, a.place)
    print(f"🏷️ [Place Stash] {final_path.name} -> out/by_place/{placed.name} 保存完了")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
