#!/usr/bin/env bash
set -uo pipefail
PY=$(find /workspace -name python3 -path '*/.venv-cu128/*' 2>/dev/null | head -n1)
[ -n "${PY:-}" ] || PY=/usr/local/bin/python3
[ -x "$PY" ] || PY=$(command -v python3)

LLM_DIR=/workspace/models/llm
MODEL=""
for cand in \
  "$LLM_DIR/Qwen2.5-14B-Instruct-abliterated-v2.Q8_0.gguf" \
  "$LLM_DIR/Qwen2.5-14B-Instruct-abliterated-v2.i1-Q6_K.gguf" \
  "$LLM_DIR/Underdog-Saluki-27B-1.0-IQ2-mix-MTP-abliterated.gguf"; do
  if [ -f "$cand" ]; then
    MODEL="$cand"
    break
  fi
done
if [ -z "$MODEL" ]; then
  MODEL=$(find "$LLM_DIR" -maxdepth 1 -name '*.gguf' 2>/dev/null | head -n1)
fi
[ -n "${MODEL:-}" ] && [ -f "$MODEL" ] || { echo "❌ LLMモデル(.gguf)が無い: $LLM_DIR"; exit 1; }

LOG=/workspace/logs/llm.log
mkdir -p /workspace/logs

if curl -sf --max-time 2 http://127.0.0.1:8000/v1/models >/dev/null; then
  echo "  既存LLMを再利用 ($(basename "$MODEL"))"
  exit 0
fi

# ComfyUI側が掴んでいるVRAMを必ず先に空ける
curl -sf -X POST "http://127.0.0.1:8188/free" \
  -H 'Content-Type: application/json' \
  -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
sleep 2

pip_inst() {
  "$PY" -m pip install -q "$@" 2>/dev/null \
    || "$PY" -m pip install -q --break-system-packages "$@"
}

# llama_cpp 本体とサーバー必須部品の両方を検査・高速wheel導入
if ! "$PY" -c "import llama_cpp, uvicorn, fastapi, sse_starlette, starlette_context, pydantic_settings" 2>/dev/null; then
  echo "  llama-cpp-python[server] (CUDA wheel) を導入中..."
  pip_inst "llama-cpp-python[server]" --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cu124 || {
    echo "  wheel取得失敗。ソースビルドへフォールバック..."
    CMAKE_ARGS="-DGGML_CUDA=on" pip_inst "llama-cpp-python[server]" || { echo "❌ LLM環境導入失敗"; exit 1; }
  }
fi

echo "  LLM起動中: $(basename "$MODEL")"
nohup "$PY" -m llama_cpp.server --model "$MODEL" --n_ctx 8192 --n_gpu_layers -1 \
  --host 127.0.0.1 --port 8000 --chat_format chatml > "$LOG" 2>&1 &

for i in $(seq 1 90); do
  sleep 2
  if curl -sf --max-time 2 http://127.0.0.1:8000/v1/models >/dev/null; then
    echo "✅ LLM起動完了 ($(basename "$MODEL"))"
    exit 0
  fi
done

tail -n 25 "$LOG"
echo "❌ LLM起動失敗"
exit 1
