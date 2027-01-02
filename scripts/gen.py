#!/usr/bin/env python3
"""台帳1行を最適ルート分岐で実行する。
- direct (既定本命): 接触・挿入・複数人は最初から一体生成 + 1.35倍De-Wax Hires
- edit: 単独の着衣ズラしは Qwen-Edit + 自動差分マスク保護 + 低denoise仕上げ
- inpaint: Crop & Stitch 局所切り出し拡大再描画
"""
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
    "shop", "toilet", "bath", "office", "train", "library", "gym",
    "cafe", "kotatsu", "dressing", "fitting", "laundry", "este", "studio",
)
CONTACT_RE = re.compile(
    r"\b(penetration|inserted|paizuri|handjob|blowjob|fellatio|vaginal|anal|sex|sumata|grinding|fingering|contact|two\s+people|man|clerk|male)\b",
    re.I,
)
GROIN_RE = re.compile(
    r"\b(panties|panty|skirt|vagina|pussy|penis|cock|penetration|inserted|groin|crotch|handjob|cum|creampie)\b",
    re.I,
)
CHEST_RE = re.compile(
    r"\b(nipple|nipples|breast|breasts|paizuri|bra|cleavage|chest|topless|lactation)\b",
    re.I,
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


def infer_framing(place: str, raw_instruction: str, concept_en: str) -> str:
    raw_low = raw_instruction.strip().lower()
    all_low = f"{raw_low} {concept_en.lower()}"
    if raw_low.startswith(("close-up", "pov")) or "close-up" in raw_low:
        return "close"
    if any(k in place.lower() for k in PUBLIC_PLACES):
        return "wide"
    if "two" in all_low or CONTACT_RE.search(all_low):
        return "two"
    return "two"


def infer_preset(ins_en: str) -> str:
    c, g = bool(CHEST_RE.search(ins_en)), bool(GROIN_RE.search(ins_en))
    if c and g:
        return "both"
    if c:
        return "chest"
    return "groin"


def stash_by_place(src: Path, place: str) -> Path:
    BY_PLACE.mkdir(parents=True, exist_ok=True)
    i = 1
    while True:
        cand = BY_PLACE / f"{place}_{i:02d}{src.suffix}"
        if not cand.exists():
            shutil.copy2(src, cand)
            return cand
        i += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--place", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--concept", required=True)
    ap.add_argument("--instruction", required=True)
    ap.add_argument("--motion", default="")
    ap.add_argument("--expression", default="")
    ap.add_argument("--route", default="auto", choices=["auto", "direct", "edit", "inpaint"])
    ap.add_argument("--framing", default="auto", choices=["auto", "wide", "two", "tall", "close"])
    ap.add_argument("--video-size", type=int, default=480, choices=[480, 576, 720])
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--no-hires", action="store_true")
    ap.add_argument("--no-video", action="store_true")
    a = ap.parse_args()

    skip_video = a.no_video or os.environ.get("GEN_NO_VIDEO") == "1"
    place_en = a.place.replace("_", " ").strip()
    concept_body = TRAP_RE.sub("", translate(a.concept, "t2i")).strip(" ,")

    clean_ins = a.instruction.strip()
    while LEAD_FRAMING_RE.match(clean_ins):
        clean_ins = LEAD_FRAMING_RE.sub("", clean_ins).strip()
    ins_en = translate(clean_ins or a.instruction, "inpaint")

    expr = EXPR_MAP.get(a.expression.strip().lower(), a.expression.strip())
    # 先頭構図タグ除去前の元文字列 a.instruction で画角判定する
    framing = infer_framing(a.place, a.instruction, concept_body) if a.framing == "auto" else a.framing

    route = a.route
    if route == "auto":
        route = "direct" if (CONTACT_RE.search(f"{ins_en} {concept_body}") or framing in ("two", "wide")) else "edit"

    print(f"[route={route} framing={framing}] {a.title}")
    base_context = f"Inside {place_en}, {concept_body}" + (f", {expr}" if expr else "")

    if route == "direct":
        merged_prompt = f"Inside {place_en}, {concept_body}, {ins_en}" + (f", {expr}" if expr else "")
        cmd = [PY, str(ROOT / "scripts" / "gen_still.py"), "--raw-prompt", merged_prompt, "--framing", framing, "--n", "1", "--unlock"]
        if a.fast:
            cmd.append("--fast")
        elif not a.no_hires:
            cmd.append("--hires")
        final = RAW / pick_file(run_step(cmd))

    elif route == "edit":
        b_cmd = [PY, str(ROOT / "scripts" / "gen_still.py"), "--raw-prompt", base_context, "--framing", framing, "--n", "1"]
        if not a.fast and not a.no_hires:
            b_cmd.append("--hires")
        base_name = pick_file(run_step(b_cmd))
        e_out = run_step([PY, str(ROOT / "scripts" / "edit_route.py"), base_name, ins_en, "--context", base_context])
        final = RAW / pick_file(e_out)

    else:
        b_cmd = [PY, str(ROOT / "scripts" / "gen_still.py"), "--raw-prompt", base_context, "--framing", framing, "--n", "1"]
        if not a.fast and not a.no_hires:
            b_cmd.append("--hires")
        base_name = pick_file(run_step(b_cmd))
        i_out = run_step([
            PY, str(ROOT / "scripts" / "inpaint_still.py"),
            base_name, ins_en, "--preset", infer_preset(ins_en), "--context", base_context,
        ])
        final = RAW / pick_file(i_out)

    if not skip_video and a.motion.strip():
        motion_en = translate(a.motion, "motion")
        subprocess.run(["bash", str(ROOT / "scripts" / "provision.sh"), "video"], check=True)
        vid = [PY, str(ROOT / "scripts" / "wan5b_i2v.py"), str(final), motion_en]
        if a.fast:
            vid.extend(["--fast", "--frames", "81", "--size", "480"])
        else:
            vid.extend(["--frames", "121", "--size", str(a.video_size)])
        try:
            final = RAW / pick_file(run_step(vid), ("mp4", "webm"))
        except SystemExit:
            print("⚠ 動画名が取れないため静止画を成果物として保存します")

    placed = stash_by_place(final, a.place)
    print(f"🏷️ [Place Stash] {final.name} -> out/by_place/{placed.name} 保存完了")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
