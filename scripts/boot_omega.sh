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
PORT=8188
mkdir -p /workspace/logs

fail() { echo "❌ $1"; exit "${2:-1}"; }

"$PY" -c 'import torch;assert torch.cuda.is_available()' 2>/dev/null || fail "CUDA不可 ($PY)"
pkill -f "llama_cpp.server" 2>/dev/null || true

alive() { curl -sf --max-time 3 "http://127.0.0.1:$PORT/system_stats" >/dev/null 2>&1; }

restart_comfy() {
  local pids
  pids=$(pgrep -f "main\.py" 2>/dev/null | awk '$1 != 1' || true)
  if [ -n "$pids" ]; then
    kill $pids 2>/dev/null || true
    sleep 5
  fi
  # テンプレート側の監視プロセスが自動で再起動した場合はそれを再利用
  if ! pgrep -f "main\.py" >/dev/null 2>&1; then
    ( cd "$COMFY" && nohup "$PY" main.py --listen 0.0.0.0 --port "$PORT" \
        --normalvram > "$RUNLOG" 2>&1 & )
  fi
  for i in $(seq 1 60); do
    sleep 2
    alive && return 0
    [ "$i" -eq 60 ] && return 1
  done
}

if [ "$RELOAD_ONLY" -eq 1 ]; then
  restart_comfy || { tail -n 25 "$RUNLOG" 2>/dev/null; fail "ComfyUI再読込失敗" 3; }
  curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
    -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
  echo "✅ ComfyUI モデル再読込完了"
  exit 0
fi

FREE=$(df -BG --output=avail /workspace | tail -1 | tr -dc '0-9')
[ "${FREE:-0}" -ge 10 ] || fail "空き ${FREE}GB。10GB以上必要"

curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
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

try_nodes() { "$PY" "$ROOT/scripts/preflight_nodes.py"; }

if alive && [ "$NEED_RELOAD" -eq 0 ]; then
  echo "  既存ComfyUIを検出"
else
  echo "--- ComfyUI 起動/再読込 ---"
  restart_comfy || { tail -n 30 "$RUNLOG" 2>/dev/null; fail "起動失敗 $RUNLOG" 3; }
fi

curl -sf "http://127.0.0.1:$PORT/system_stats" | "$PY" -c \
  'import json,sys;d=json.load(sys.stdin);print("  GPU:",d["devices"][0]["name"])' || fail "stats不可" 3

if try_nodes; then
  echo "  ノード・コアモデル照合OK"
else
  echo "--- 追加ノード・モデル反映のためComfyUIを再読込 ---"
  restart_comfy || fail "再読込失敗" 3
  try_nodes || fail "ノード・モデル不整合が解消しません（上の❌を確認してください）" 5
fi

curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

echo "--- スモークテスト（最小1枚生成） ---"
"$PY" "$ROOT/scripts/smoke_flux.py" || fail "スモーク失敗" 4

curl -sf -X POST "http://127.0.0.1:$PORT/free" -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

echo "✅ 起動完了（VRAMクリーン状態）"
