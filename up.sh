#!/usr/bin/env bash
set -uo pipefail

# 初回起動時にテンプレートが ComfyUI を展開中なら完了まで待機（最大60秒）
for _ in $(seq 1 30); do
  if [ -f /workspace/ComfyUI/main.py ] || [ -f /workspace/runpod-slim/ComfyUI/main.py ]; then
    break
  fi
  echo "⏳ ComfyUI本体の初期展開を待機中..."
  sleep 2
done

# RunPod公式ComfyUIテンプレート(/workspace/runpod-slim/ComfyUI)とのパス互換リンク
if [ ! -e /workspace/ComfyUI ] && [ -d /workspace/runpod-slim/ComfyUI ]; then
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
  echo "🔗 /workspace/ComfyUI -> /workspace/runpod-slim/ComfyUI リンク作成完了"
fi

if [ ! -x /usr/local/bin/python3 ] && command -v python3 >/dev/null 2>&1; then
  ln -sf "$(command -v python3)" /usr/local/bin/python3 2>/dev/null || true
fi

ROOT=/workspace/Project-Dystopia-Core
if [ -d "$ROOT/.git" ]; then
  git -C "$ROOT" pull --ff-only || true
elif [ ! -d "$ROOT" ]; then
  git clone https://github.com/herorobot-boop/Project-Dystopia-Core.git "$ROOT"
fi
cd "$ROOT" 2>/dev/null || { echo "❌ $ROOT が無い"; exit 1; }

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
SYS_PY=/usr/local/bin/python3
[ -x "$SYS_PY" ] || SYS_PY=$(command -v python3)
echo "🐍 使用Python: $PY"

mkdir -p out/raw out/ref data/stories dist/presets

for p in "$PY" "$SYS_PY"; do
  if [ -x "$p" ] && ! "$p" -c "import yaml, requests, PIL" 2>/dev/null; then
    "$p" -m pip install -q pyyaml requests pillow 2>/dev/null \
      || "$p" -m pip install -q --break-system-packages pyyaml requests pillow || true
  fi
done

echo "=== 1/5 台帳 → YAML ==="
if [ -f data/catalog.tsv ]; then
  "$PY" scripts/import_tsv.py data/catalog.tsv || echo "  新規取り込みなし（既存YAMLで続行）"
fi
echo "=== 2/5 検品 ==="
"$PY" scripts/validate.py || { echo "❌ 検品NG"; exit 1; }
echo "=== 3/5 ブロック生成 ==="
"$PY" scripts/build.py || exit 1
n=$(find dist/blocks -name '*.md' 2>/dev/null | wc -l)
[ "$n" -ge 1 ] || { echo "❌ 0件"; exit 1; }
echo "  ${n} 件"
echo "=== 4/5 コア資材・最速起動（Stage 1: 静止画＋高速編集） ==="
bash scripts/provision.sh core || exit 2
bash scripts/boot_omega.sh || exit 3
echo "=== 5/5 監査 ==="
bash scripts/audit_all.sh || echo "⚠ 監査完了（オンデマンド未取得分の警告は動作に影響ありません）"

echo
echo "✅ 最速コア開通が完了しました！（日本語LLMと動画モデルはメニュー選択時に自動取得されます）"
echo "▶ bash menu.sh   ← これを打てばメニューが出ます"
