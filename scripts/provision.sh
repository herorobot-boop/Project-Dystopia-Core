#!/usr/bin/env bash
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive

if [ ! -e /workspace/ComfyUI ] && [ -d /workspace/runpod-slim/ComfyUI ]; then
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
fi

MAN=/workspace/Project-Dystopia-Core/scripts/manifest.tsv
COMFY=/workspace/ComfyUI
VENV_PY=$(find /workspace/ComfyUI /workspace/runpod-slim -maxdepth 3 -name python3 -path '*/.venv*/bin/python3' 2>/dev/null | head -n1)
SYS_PY=/usr/local/bin/python3
[ -x "$SYS_PY" ] || SYS_PY=$(command -v python3)
PY="${VENV_PY:-$SYS_PY}"

mkdir -p /workspace/models/llm /workspace/logs /workspace/Project-Dystopia-Core/out/raw

fail() { echo "❌ $1"; exit "${2:-1}"; }

command -v git >/dev/null || fail "git が無い。git入りテンプレートを選ぶこと"
[ -d "$COMFY" ] || fail "ComfyUI が無い。テンプレートは ComfyUI を選ぶこと"

need=0
while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  if [ "$size" != "*" ]; then
    if [ -f "$dest" ] && [ "$(stat -c%s "$dest")" = "$size" ]; then continue; fi
    need=$((need + size))
  else
    if [ -f "$dest" ] && [ "$(stat -c%s "$dest")" -ge 1048576 ] && [ ! -f "${dest}.aria2" ]; then continue; fi
    case "$dest" in
      */loras/*|*/clip_vision/*) need=$((need + 2147483648)) ;;
      *) need=$((need + 16106127360)) ;;
    esac
  fi
done < <(sed -e '$a\' "$MAN")

need_gb=$(( need / 1073741824 + 10 ))
FREE=$(df -BG --output=avail /workspace | tail -1 | tr -dc '0-9')
[ -n "$FREE" ] || fail "空き容量を判定できない"
if [ "$need" -gt 0 ] && [ "$FREE" -lt "$need_gb" ]; then
  fail "不足分 約${need_gb}GB に対し空き ${FREE}GB。ディスク容量を増やすこと"
fi
echo "取得予定 約$(( need / 1073741824 ))GB / 空き ${FREE}GB"

command -v aria2c >/dev/null || { apt-get update -qq && apt-get install -y -qq aria2 >/dev/null; }
command -v ffmpeg  >/dev/null || apt-get install -y -qq ffmpeg >/dev/null
command -v aria2c >/dev/null || fail "aria2c 導入失敗"

VHS_DIR="$COMFY/custom_nodes/ComfyUI-VideoHelperSuite"
if [ ! -d "$VHS_DIR" ]; then
  for i in 1 2 3; do
    rm -rf "$VHS_DIR" /tmp/vhs.tar.gz
    mkdir -p "$VHS_DIR"
    if curl -fsSL "https://codeload.github.com/Kosinkadink/ComfyUI-VideoHelperSuite/tar.gz/refs/heads/main" -o /tmp/vhs.tar.gz \
       && tar -xzf /tmp/vhs.tar.gz -C "$VHS_DIR" --strip-components=1; then
      rm -f /tmp/vhs.tar.gz
      break
    fi
    rm -rf "$VHS_DIR" /tmp/vhs.tar.gz
    sleep 5
  done
fi
[ -d "$VHS_DIR" ] || fail "VHS 取得失敗"
"$PY" -m pip install -q -r "$VHS_DIR/requirements.txt" 2>/dev/null \
  || "$PY" -m pip install -q --break-system-packages -r "$VHS_DIR/requirements.txt" 2>/dev/null || true

bash /workspace/Project-Dystopia-Core/scripts/verify_urls.sh || fail "URL検証で停止" 2

if [ -n "${HF_TOKEN:-}" ]; then
  AUTH=(--header="Authorization: Bearer ${HF_TOKEN}")
else
  AUTH=()
fi

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  mkdir -p "$(dirname "$dest")"
  if [ "$size" != "*" ] && [ -f "$dest" ] && [ "$(stat -c%s "$dest")" = "$size" ]; then
    echo "  skip $(basename "$dest")"; continue
  fi
  if [ "$size" = "*" ] && [ -f "$dest" ] && [ "$(stat -c%s "$dest")" -ge 1048576 ] && [ ! -f "${dest}.aria2" ]; then
    echo "  skip $(basename "$dest")"; continue
  fi
  aria2c -c -x4 -s4 -k1M --file-allocation=none --max-tries=8 --retry-wait=10 \
    --console-log-level=warn --summary-interval=0 ${AUTH[@]+"${AUTH[@]}"} \
    -d "$(dirname "$dest")" -o "$(basename "$dest")" "$url" \
    || fail "DL失敗 $(basename "$dest")"
done < <(sed -e '$a\' "$MAN")

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  [ -f "$dest" ] || fail "欠落 $(basename "$dest")"
  s=$(stat -c%s "$dest")
  [ "$s" -ge 1048576 ] || fail "小さすぎ $(basename "$dest")"
  head -c1 "$dest" | grep -qE '^[<{]' && fail "HTML混入 $(basename "$dest")"
  if [ "$size" != "*" ]; then
    [ "$s" = "$size" ] || fail "サイズ不一致 $(basename "$dest")"
  fi
  if [ "$sha" != "*" ]; then
    [ "$(sha256sum "$dest" | cut -d' ' -f1)" = "$sha" ] || fail "SHA不一致 $(basename "$dest")"
  fi
  echo "  OK $(basename "$dest")"
done < <(sed -e '$a\' "$MAN")

echo "✅ 資材完了"
