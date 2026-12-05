#!/usr/bin/env bash
set -uo pipefail

# RunPod公式ComfyUIテンプレート(/workspace/runpod-slim/ComfyUI)とのパス互換リンク
if [ ! -e /workspace/ComfyUI ] && [ -d /workspace/runpod-slim/ComfyUI ]; then
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
  echo "🔗 /workspace/ComfyUI -> /workspace/runpod-slim/ComfyUI リンク作成完了"
fi

ROOT=/workspace/Project-Dystopia-Core
if [ -d "$ROOT/.git" ]; then
  git -C "$ROOT" pull --ff-only || true
elif [ ! -d "$ROOT" ]; then
  git clone https://github.com/herorobot-boop/Project-Dystopia-Core.git "$ROOT"
fi
cd "$ROOT" 2>/dev/null || { echo "❌ $ROOT が無い"; exit 1; }

VENV_PY=$(find /workspace/ComfyUI /workspace/runpod-slim -maxdepth 3 -name python3 -path '*/.venv*/bin/python3' 2>/dev/null | head -n1)
SYS_PY=/usr/local/bin/python3
[ -x "$SYS_PY" ] || SYS_PY=$(command -v python3)
PY="${VENV_PY:-$SYS_PY}"

mkdir -p out/raw out/ref data/stories dist/presets

# システム側・仮想環境側のどちらから呼ばれても動くよう軽量パッケージを確保
for p in $PY $SYS_PY; do
  if [ -x "$p" ] && ! "$p" -c "import yaml, requests, PIL" 2>/dev/null; then
    "$p" -m pip install -q pyyaml requests pillow 2>/dev/null \
      || "$p" -m pip install -q --break-system-packages pyyaml requests pillow || true
  fi
done

echo "=== 1/5 台帳 → YAML ==="
"$PY" scripts/import_tsv.py || exit 1
echo "=== 2/5 検品 ==="
"$PY" scripts/validate.py || { echo "❌ 検品NG"; exit 1; }
echo "=== 3/5 ブロック生成 ==="
"$PY" scripts/build.py || exit 1
n=$(find dist/blocks -name '*.md' 2>/dev/null | wc -l)
[ "$n" -ge 1 ] || { echo "❌ 0件"; exit 1; }
echo "  ${n} 件"
echo "=== 4/5 資材・起動 ==="
bash scripts/provision.sh || exit 2
bash scripts/boot_omega.sh || exit 3
echo "=== 5/5 監査 ==="
bash scripts/audit_all.sh || echo "⚠ 監査完了（未使用の旧モデル名が警告に出ても動作に影響ありません）"

echo "▶ bash menu.sh   ← これを打てばメニューが出ます"
