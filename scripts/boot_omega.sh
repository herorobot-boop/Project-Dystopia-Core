#!/usr/bin/env bash
set -uo pipefail

if [ ! -e /workspace/ComfyUI ] && [ -d /workspace/runpod-slim/ComfyUI ]; then
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
fi

COMFY=/workspace/ComfyUI
VENV_PY=$(find /workspace/ComfyUI /workspace/runpod-slim -maxdepth 3 -name python3 -path '*/.venv*/bin/python3' 2>/dev/null | head -n1)
SYS_PY=/usr/local/bin/python3
[ -x "$SYS_PY" ] || SYS_PY=$(command -v python3)
PY="${VENV_PY:-$SYS_PY}"

ROOT=/workspace/Project-Dystopia-Core
RUNLOG="/workspace/logs/comfy_$(date +%H%M%S).log"
PORT=8188
PIN_DATE="2026-10-01"
mkdir -p /workspace/logs

fail() { echo "❌ $1"; exit "${2:-1}"; }

"$PY" -c 'import torch;assert torch.cuda.is_available()' 2>/dev/null || fail "CUDA不可 ($PY)"
FREE=$(df -BG --output=avail /workspace | tail -1 | tr -dc '0-9')
[ "${FREE:-0}" -ge 15 ] || fail "空き ${FREE}GB。15GB必要"

curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 1

VRAM=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')
if [ -z "${VRAM:-}" ]; then
  VRAM=$("$PY" -c 'import torch;f,t=torch.cuda.mem_get_info();print(f//1048576)' 2>/dev/null || echo 0)
fi
[ "${VRAM:-0}" -ge 20000 ] || fail "VRAM空き ${VRAM}MB。20GB必要"

NEED_RELOAD=0
YML="$COMFY/extra_model_paths.yaml"
if ! "$PY" -c "import yaml;yaml.safe_load(open('$YML'))" 2>/dev/null; then
  printf 'comfyui:\n  base_path: /workspace/models\n  llm: llm/\n' > "$YML"
  NEED_RELOAD=1
fi

alive() { curl -sf --max-time 3 "http://127.0.0.1:$PORT/system_stats" >/dev/null 2>&1; }

restart_comfy() {
  pkill -f "main.py" 2>/dev/null || true
  sleep 4
  if ! pgrep -f "main.py" >/dev/null 2>&1; then
    ( cd "$COMFY" && nohup "$PY" main.py --listen 0.0.0.0 --port "$PORT" \
        --normalvram > "$RUNLOG" 2>&1 & )
  fi
  for i in $(seq 1 60); do
    sleep 2
    alive && return 0
    [ "$i" -eq 60 ] && return 1
  done
}

try_nodes() { "$PY" "$ROOT/scripts/preflight_nodes.py"; }

if alive && [ "$NEED_RELOAD" -eq 0 ]; then
  echo "  既存ComfyUIを検出"
else
  echo "--- ComfyUI 起動/再読込 ---"
  restart_comfy || { tail -n 30 "$RUNLOG" 2>/dev/null; fail "起動失敗 $RUNLOG" 3; }
fi

curl -sf "http://127.0.0.1:$PORT/system_stats" | "$PY" -c \
  'import json,sys;d=json.load(sys.stdin);print("GPU:",d["devices"][0]["name"])' || fail "stats不可" 3

if try_nodes; then
  echo "  初回照合OK"
else
  echo "--- 追加ノード・モデル反映のためComfyUIを再読込 ---"
  restart_comfy || fail "再読込失敗" 3
  if try_nodes; then
    echo "  再読込で照合OK"
  elif ! git -C "$COMFY" rev-parse --git-dir >/dev/null 2>&1; then
    echo "⚠ ComfyUI は git 管理外。バージョン固定を飛ばす"
    try_nodes || echo "⚠ ノード不整合のまま続行（audit_all で確認）"
  else
    echo "--- 段階2: ${PIN_DATE} に固定 ---"
    git -C "$COMFY" reset --hard -q 2>/dev/null
    git -C "$COMFY" fetch --unshallow -q 2>/dev/null || git -C "$COMFY" fetch --all -q 2>/dev/null
    ref=$(git -C "$COMFY" rev-list -1 --before="$PIN_DATE" origin/master 2>/dev/null \
          || git -C "$COMFY" rev-list -1 --before="$PIN_DATE" origin/main 2>/dev/null)
    if [ -n "$ref" ]; then
      git -C "$COMFY" checkout -q "$ref"
      restart_comfy || fail "固定後の再起動失敗" 3
      try_nodes || fail "ノード不整合が解消しない" 5
    else
      fail "固定先が引けない" 5
    fi
  fi
fi

curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null
sleep 2

echo "--- スモーク ---"
"$PY" "$ROOT/scripts/smoke_flux.py" || fail "スモーク失敗" 4

# 直後のLLM起動でのOOMを防ぐためVRAMを完全解放して終了
curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null || true
sleep 2

echo "✅ 起動完了（VRAMクリーン状態）"
