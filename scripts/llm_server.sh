#!/usr/bin/env bash
set -uo pipefail
export LD_LIBRARY_PATH="/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}"

if curl -sf --max-time 2 http://127.0.0.1:8000/v1/models >/dev/null; then
  echo "  既存LLMを再利用"
  exit 0
fi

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
LLM_DIR=/workspace/models/llm
mkdir -p "$LLM_DIR" /workspace/logs

find_llm() {
  local c
  for c in "$LLM_DIR"/Qwen2.5-14B*Q8_0*.gguf "$LLM_DIR"/Qwen2.5-14B*.gguf "$LLM_DIR"/*.gguf; do
    if [ -f "$c" ] && [ ! -f "${c}.aria2" ]; then
      echo "$c"
      return 0
    fi
  done
  return 1
}

MODEL=$(find_llm || true)
if [ -z "$MODEL" ]; then
  echo "📦 [Stage 2: 初回のみ] 日本語LLMモデルをオンデマンド取得します..."
  bash /workspace/Project-Dystopia-Core/scripts/provision.sh llm || exit 1
  MODEL=$(find_llm || true)
fi
[ -n "${MODEL:-}" ] && [ -f "$MODEL" ] || { echo "❌ LLMモデル(.gguf)が見つかりません: $LLM_DIR"; exit 1; }

# ComfyUIの実働ポート(18188/8188)に対して確実にVRAM解放を発行
for u in "$(cat /workspace/.comfy_url 2>/dev/null || true)" "http://127.0.0.1:18188" "http://127.0.0.1:8188"; do
  [ -n "$u" ] || continue
  curl -sf -X POST "$u/free" \
    -H 'Content-Type: application/json' \
    -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
done
sleep 2

pip_inst() {
  "$PY" -m pip install -q "$@" 2>/dev/null \
    || "$PY" -m pip install -q --break-system-packages "$@"
}

if ! "$PY" -c "import llama_cpp" 2>/dev/null; then
  echo "⚙️ [初回のみ] llama-cpp-python (CUDA wheel) を導入中..."
  CUDA_TAG=$("$PY" -c "import torch; print('cu' + (torch.version.cuda or '13.2').replace('.','')[:3])" 2>/dev/null || echo "cu132")
  installed=0
  for tag in "$CUDA_TAG" cu132 cu130 cu124 cu121; do
    if pip_inst --prefer-binary --only-binary=llama-cpp-python llama-cpp-python \
        --extra-index-url "https://abetlen.github.io/llama-cpp-python/whl/${tag}" \
        && "$PY" -c "import llama_cpp" 2>/dev/null; then
      installed=1
      break
    fi
  done
  if [ "$installed" -eq 0 ]; then
    echo "  プリビルドwheel非対応環境のためCUDAソースビルドを実行します..."
    if ! command -v cmake >/dev/null 2>&1 || ! command -v g++ >/dev/null 2>&1; then
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq && apt-get install -y -qq build-essential cmake >/dev/null || true
    fi
    CMAKE_ARGS="-DGGML_CUDA=on" pip_inst --no-cache-dir --force-reinstall llama-cpp-python \
      || { echo "❌ llama-cpp-python 導入失敗"; exit 1; }
  fi
fi

if ! "$PY" -c "import uvicorn, fastapi, sse_starlette, starlette_context, pydantic_settings" 2>/dev/null; then
  pip_inst uvicorn fastapi sse-starlette starlette-context pydantic-settings \
    || { echo "❌ LLMサーバー依存パッケージ導入失敗"; exit 1; }
fi

LOG=/workspace/logs/llm.log
start_llm() {
  local ngl="$1"
  pkill -f "llama_cpp.server" 2>/dev/null || true
  sleep 1
  nohup "$PY" -m llama_cpp.server --model "$MODEL" --n_ctx 4096 --n_gpu_layers "$ngl" \
    --host 127.0.0.1 --port 8000 --chat_format chatml > "$LOG" 2>&1 &
  for _ in $(seq 1 45); do
    sleep 2
    if curl -sf --max-time 2 http://127.0.0.1:8000/v1/models >/dev/null; then
      return 0
    fi
    if ! pgrep -f "llama_cpp.server" >/dev/null 2>&1; then
      return 1
    fi
  done
  return 1
}

echo "🧠 LLMサーバー起動中: $(basename "$MODEL")"
if start_llm -1; then
  echo "✅ LLM起動完了 (全レイヤーGPU: $(basename "$MODEL"))"
  exit 0
fi

echo "⚠ VRAM断片化を検知。一部レイヤーをCPUオフロード(ngl=35)して再起動します..."
if start_llm 35; then
  echo "✅ LLM起動完了 (ハイブリッドGPU: $(basename "$MODEL"))"
  exit 0
fi

tail -n 25 "$LOG"
echo "❌ LLM起動失敗"
exit 1
