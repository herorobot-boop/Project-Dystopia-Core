#!/usr/bin/env bash
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
export OLLAMA_HOST="127.0.0.1:8000"
export OLLAMA_MODELS="/workspace/models/ollama"
export OLLAMA_KEEP_ALIVE="5m"

LLM_DIR=/workspace/models/llm
LOG=/workspace/logs/llm.log
READY_FLAG="$LLM_DIR/.ollama_ready"
mkdir -p "$LLM_DIR" "$OLLAMA_MODELS" /workspace/logs

if curl -sf --max-time 2 http://127.0.0.1:8000/v1/models >/dev/null 2>&1; then
  if [ -f "$READY_FLAG" ]; then
    echo "  既存LLMを再利用" >&2
    exit 0
  fi
fi

# ComfyUIの実働ポートからVRAMを解放
for u in "$(cat /workspace/.comfy_url 2>/dev/null || true)" "http://127.0.0.1:18188" "http://127.0.0.1:8188"; do
  [ -n "$u" ] || continue
  curl -sf -X POST "$u/free" \
    -H 'Content-Type: application/json' \
    -d '{"unload_models":true,"free_memory":true}' >/dev/null 2>&1 || true
done
sleep 1

# 1. Ollama スタンドアロンバイナリ導入（初回のみ・コンパイル不要）
if ! command -v ollama >/dev/null 2>&1; then
  echo "⚙️ [初回のみ] スタンドアロンLLMランタイム(Ollama)を導入中..." >&2
  if ! command -v zstd >/dev/null 2>&1; then
    apt-get update -qq && apt-get install -y -qq zstd pciutils >/dev/null 2>&1 || true
  fi
  curl -fsSL https://ollama.com/install.sh | sh >/dev/null 2>&1 \
    || { echo "❌ Ollama バイナリ導入失敗" >&2; exit 1; }
fi

# 2. デーモン起動
start_daemon() {
  if ! curl -sf --max-time 2 http://127.0.0.1:8000/api/tags >/dev/null 2>&1; then
    nohup ollama serve >> "$LOG" 2>&1 &
    for _ in $(seq 1 30); do
      sleep 1
      curl -sf --max-time 2 http://127.0.0.1:8000/api/tags >/dev/null 2>&1 && return 0
    done
    return 1
  fi
  return 0
}

start_daemon || { tail -n 25 "$LOG" >&2; echo "❌ LLMデーモン起動失敗" >&2; exit 1; }

# 3. 初回のみ GGUF を取り込み、エイリアス登録＆重複ファイル削除
if ! ollama list 2>/dev/null | grep -q "dystopia-llm"; then
  rm -f "$READY_FLAG"
  find_llm() {
    local c
    for c in "$LLM_DIR"/Qwen2.5-14B*Q8_0*.gguf "$LLM_DIR"/Qwen2.5-14B*.gguf "$LLM_DIR"/*.gguf; do
      if [ -f "$c" ] && [ ! -f "${c}.aria2" ]; then
        echo "$c"; return 0
      fi
    done
    return 1
  }

  MODEL=$(find_llm || true)
  if [ -z "$MODEL" ]; then
    echo "📦 [Stage 2: 初回のみ] 日本語LLMモデルをオンデマンド取得します..." >&2
    bash /workspace/Project-Dystopia-Core/scripts/provision.sh llm >&2 || exit 1
    MODEL=$(find_llm || true)
  fi
  [ -n "${MODEL:-}" ] && [ -f "$MODEL" ] || { echo "❌ LLMモデル(.gguf)が見つかりません" >&2; exit 1; }

  cat > /tmp/DystopiaModelfile <<EOF
FROM $MODEL
TEMPLATE """{{ if .System }}<|im_start|>system
{{ .System }}<|im_end|>
{{ end }}{{ if .Prompt }}<|im_start|>user
{{ .Prompt }}<|im_end|>
{{ end }}<|im_start|>assistant
{{ .Response }}<|im_end|>
"""
PARAMETER stop "<|im_start|>"
PARAMETER stop "<|im_end|>"
PARAMETER num_ctx 4096
PARAMETER temperature 0.35
EOF

  echo "🧠 GGUFモデルを高速ランタイムへ登録中..." >&2
  ollama create dystopia-llm -f /tmp/DystopiaModelfile >&2 || { tail -n 25 "$LOG" >&2; exit 1; }
  for alias_name in local default qwen gpt-3.5-turbo; do
    ollama cp dystopia-llm "$alias_name" >/dev/null 2>&1 || true
  done
  # 登録成功後は15GBの二重消費を防ぐため元GGUFを削除
  rm -f "$MODEL"
  touch "$READY_FLAG"
fi

echo "✅ LLM起動完了 (dystopia-llm @ 127.0.0.1:8000)" >&2
exit 0
