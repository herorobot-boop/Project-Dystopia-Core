#!/usr/bin/env bash
set -uo pipefail

RELOAD_ONLY=0
[ "${1:-}" = "--reload-only" ] && RELOAD_ONLY=1

if [ ! -f /workspace/ComfyUI/main.py ] && [ -f /workspace/runpod-slim/ComfyUI/main.py ]; then
  rm -rf /workspace/ComfyUI 2>/dev/null || true
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
fi

COMFY=/workspace/ComfyUI

resolve_py() {
  local cand
  for cand in \
    $(find -L /workspace/ComfyUI /workspace/runpod-slim /opt -maxdepth 5 -name python3 -path '*/bin/python3' 2>/dev/null) \
    /usr/local/bin/python3 "$(command -v python3)"; do
    if [ -x "$cand" ] && "$cand" -c "import torch" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  [ -x /usr/local/bin/python3 ] && echo /usr/local/bin/python3 || command -v python3
}

PY=$(resolve_py)
ROOT=/workspace/Project-Dystopia-Core
RUNLOG="/workspace/logs/comfy_$(date +%H%M%S).log"
mkdir -p /workspace/logs

fail() { echo "❌ $1"; exit "${2:-1}"; }

"$PY" -c 'import torch;assert torch.cuda.is_available()' 2>/dev/null || fail "CUDA不可 ($PY)"
pkill -f "llama_cpp.server" 2>/dev/null || true

# RunPod Template 4.2.1 の auth_proxy (8188外向き / 18188内向き) を自動判別
PORT=8188
LISTEN_ADDR="0.0.0.0"
detect_comfy_target() {
  if pgrep -f "auth_proxy\.py" >/dev/null 2>&1 \
     || pgrep -af "main\.py" 2>/dev/null | grep -q "18188"; then
    PORT=18188
    LISTEN_ADDR="127.0.0.1"
    return
  fi
  if "$PY" -c "import requests,sys; r=requests.get('http://127.0.0.1:18188/system_stats',timeout=2); sys.exit(0 if r.status_code==200 and 'devices' in r.json() else 1)" 2>/dev/null; then
    PORT=18188
    LISTEN_ADDR="127.0.0.1"
    return
  fi
  if "$PY" -c "import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1',8188))==0 else 1)" 2>/dev/null \
     && ! pgrep -af "main\.py" 2>/dev/null | grep -q "8188"; then
    PORT=18188
    LISTEN_ADDR="127.0.0.1"
    return
  fi
  PORT=8188
  LISTEN_ADDR="0.0.0.0"
}

detect_comfy_target
COMFY_URL="http://127.0.0.1:$PORT"
echo "$COMFY_URL" > /workspace/.comfy_url
echo "🔌 ComfyUI内部APIターゲット: $COMFY_URL (listen=$LISTEN_ADDR)"

alive() {
  "$PY" -c "import requests,sys; r=requests.get('$COMFY_URL/system_stats',timeout=3); sys.exit(0 if r.status_code==200 and 'devices' in r.json() else 1)" 2>/dev/null
}

port_busy() {
  "$PY" -c "import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1',$PORT))==0 else 1)" 2>/dev/null
}

kill_comfy_only() {
  # auth_proxy.py には一切触れず、ComfyUI(main.py) と対象PORT(18188等)の実プロセスのみ停止
  "$PY" - "$PORT" <<'PYEOF'
import os, signal, sys, time
from pathlib import Path

port = int(sys.argv[1])
hex_port = f":{port:04X}"
inodes = set()
for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
    p = Path(fn)
    if not p.exists():
        continue
    for line in p.read_text(errors="ignore").splitlines()[1:]:
        cols = line.split()
        if len(cols) > 9 and cols[1].upper().endswith(hex_port) and cols[3] == "0A":
            inodes.add(cols[9])

me = {1, os.getpid(), os.getppid()}
pids = set()
for proc in Path("/proc").iterdir():
    if not proc.name.isdigit():
        continue
    pid = int(proc.name)
    if pid in me:
        continue
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
    except OSError:
        continue
    if "auth_proxy.py" in cmd:
        continue
    if "main.py" in cmd and ("ComfyUI" in cmd or "--port" in cmd or "--listen" in cmd):
        pids.add(pid)
        continue
    if inodes:
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                    if target.startswith("socket:[") and target[8:-1] in inodes:
                        pids.add(pid)
                        break
                except OSError:
                    continue
        except OSError:
            continue

for pid in sorted(pids):
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore").strip()
        print(f"  🔄 ComfyUIプロセス停止: PID={pid} ({cmd[:80]})")
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass

if pids:
    time.sleep(3)
    for pid in sorted(pids):
        try:
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
PYEOF
}

restart_comfy() {
  kill_comfy_only
  for _ in $(seq 1 8); do
    port_busy || break
    sleep 1
  done

  if port_busy; then
    echo "  ⏳ Port ${PORT} がテンプレート側で自動復旧中のため待機..."
  else
    ( cd "$COMFY" && nohup "$PY" main.py --listen "$LISTEN_ADDR" --port "$PORT" \
        --output-directory /workspace/ComfyUI/output > "$RUNLOG" 2>&1 & )
  fi

  for i in $(seq 1 60); do
    sleep 2
    alive && return 0
    [ "$i" -eq 60 ] && return 1
  done
}

if [ "$RELOAD_ONLY" -eq 1 ]; then
  restart_comfy || { tail -n 25 "$RUNLOG" 2>/dev/null; fail "ComfyUI再読込失敗" 3; }
  curl -sf -X POST "$COMFY_URL/free" -H 'Content-Type: application/json' \
    -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
  echo "✅ ComfyUI モデル再読込完了"
  exit 0
fi

FREE=$(df -BG --output=avail /workspace | tail -1 | tr -dc '0-9')
[ "${FREE:-0}" -ge 10 ] || fail "空き ${FREE}GB。10GB以上必要"

curl -sf -X POST "$COMFY_URL/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

VRAM=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
if [ -z "${VRAM:-}" ]; then
  VRAM=$("$PY" -c 'import torch;f,t=torch.cuda.mem_get_info();print(f//1048576)' 2>/dev/null || echo 0)
fi
[ "${VRAM:-0}" -ge 18000 ] || fail "VRAM空き ${VRAM}MB。18GB以上必要"

NEED_RELOAD=0
YML="$COMFY/extra_model_paths.yaml"
if ! "$PY" -c "import yaml;yaml.safe_load(open('$YML'))" 2>/dev/null; then
  printf 'comfyui:\n  base_path: /workspace/models\n  llm: llm/\n' > "$YML"
  NEED_RELOAD=1
fi

try_nodes() { COMFY_URL="$COMFY_URL" "$PY" "$ROOT/scripts/preflight_nodes.py"; }

if alive && [ "$NEED_RELOAD" -eq 0 ]; then
  echo "  既存ComfyUIを検出 ($COMFY_URL)"
else
  echo "--- ComfyUI 起動/再読込 ($COMFY_URL) ---"
  restart_comfy || { tail -n 30 "$RUNLOG" 2>/dev/null; fail "起動失敗 $RUNLOG" 3; }
fi

curl -sf "$COMFY_URL/system_stats" | "$PY" -c \
  'import json,sys;d=json.load(sys.stdin);print("  GPU:",d["devices"][0]["name"])' || fail "stats不可" 3

if try_nodes; then
  echo "  ノード・コアモデル照合OK"
else
  echo "--- 追加ノード・モデル反映のためComfyUIを再読込 ---"
  restart_comfy || { tail -n 30 "$RUNLOG" 2>/dev/null; fail "再読込失敗" 3; }
  try_nodes || fail "ノード・モデル不整合が解消しません（上の❌を確認してください）" 5
fi

curl -sf -X POST "$COMFY_URL/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

echo "--- スモークテスト（最小1枚生成） ---"
COMFY_URL="$COMFY_URL" "$PY" "$ROOT/scripts/smoke_flux.py" || fail "スモーク失敗" 4

curl -sf -X POST "$COMFY_URL/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

echo "✅ 起動完了（VRAMクリーン状態）"
