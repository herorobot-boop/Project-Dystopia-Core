#!/usr/bin/env python3
import re
import sys
from pathlib import Path
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C

BASE = C.comfy_base()
try:
    r = requests.get(f"{BASE}/object_info", timeout=30)
    r.raise_for_status()
    known = set(r.json().keys())
except Exception as e:
    print(f"[FATAL] ComfyUI に繋がらない ({BASE}): {e}")
    sys.exit(2)

ACTIVE_SCRIPTS = (
    "smoke_flux.py",
    "gen_still.py",
    "edit_route.py",
    "inpaint_still.py",
    "edit_still.py",
    "compose_still.py",
    "wan5b_i2v.py",
)

pat = re.compile(r'"class_type"\s*:\s*"([^"]+)"')
bad = {}
for name in ACTIVE_SCRIPTS:
    p = Path("scripts") / name
    if not p.is_file():
        continue
    for m in set(pat.findall(p.read_text(errors="ignore"))):
        if m not in known:
            bad.setdefault(m, []).append(p.name)

if not bad:
    print(f"[OK] 未定義ノードなし ({BASE})")
    sys.exit(0)
print("[NG] 存在しないノード:")
for n, files in bad.items():
    print(f"  {n}  <- {', '.join(files)}")
sys.exit(1)
