#!/usr/bin/env python3
import re
import subprocess
import sys
from pathlib import Path

pat = re.compile(r'https://[^\s"\')>`]+')
SKIP_FILES = {"fetch_missing_assets.py", "audit_urls.py"}
SKIP_SUBSTR = (
    "127.0.0.1",
    "github.com/herorobot",
    "codeload.github.com",
    "proxy.runpod.net",
    "abetlen.github.io",
    "ollama.com",
    "civitai.com/api",
)
bad = []

files = sorted(list(Path("scripts").glob("*.py")) + list(Path("scripts").glob("*.sh")))
for p in files:
    if p.name in SKIP_FILES:
        continue
    for u in set(pat.findall(p.read_text(errors="ignore"))):
        u = u.rstrip(".,;:")
        if any(ch in u for ch in ("{", "}", "$", "<", ">", "\\", "[", "]", "(", ")")):
            continue
        if any(s in u for s in SKIP_SUBSTR):
            continue
        code = subprocess.run(
            ["curl", "-sL", "-r", "0-0", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20", u],
            capture_output=True,
            text=True,
        ).stdout.strip()[-3:]
        if code not in ("200", "206", "302", "307"):
            bad.append((code, p.name, u))

if not bad:
    print("[OK] 固定URLは全て応答あり")
    sys.exit(0)
print("[NG] 応答異常のURL:")
for c, fn, u in bad:
    print(f"  {c} ({fn}) {u}")
sys.exit(1)
