#!/usr/bin/env bash
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive

STAGE="${1:-core}"

if [ ! -e /workspace/ComfyUI ] && [ -d /workspace/runpod-slim/ComfyUI ]; then
  ln -s /workspace/runpod-slim/ComfyUI /workspace/ComfyUI
fi

MAN=/workspace/Project-Dystopia-Core/scripts/manifest.tsv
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
mkdir -p /workspace/models/llm /workspace/logs /workspace/Project-Dystopia-Core/out/raw

fail() { echo "❌ $1"; exit "${2:-1}"; }

if [ "$STAGE" = "llm" ] && [ -f /workspace/models/llm/.ollama_ready ]; then
  echo "  skip LLMはOllamaストアに登録済みです"
  exit 0
fi

stage_of() {
  case "$1" in
    */models/llm/*) echo "llm" ;;
    *wan2.2*|*Wan2_2*|*umt5_xxl*|*clip_vision*) echo "video" ;;
    *) echo "core" ;;
  esac
}

is_soft_lora() {
  case "$1" in
    *Lightning*|*Hyper-FLUX*) return 0 ;;
    *) return 1 ;;
  esac
}

is_ready() {
  local dest="$1" size="$2"
  [ -f "$dest" ] || return 1
  [ ! -f "${dest}.aria2" ] || return 1
  if [ "$size" != "*" ]; then
    [ "$(stat -c%s "$dest")" = "$size" ]
  else
    [ "$(stat -c%s "$dest")" -ge 1048576 ]
  fi
}

command -v git >/dev/null || fail "git が無い。git入りテンプレートを選ぶこと"
[ -d "$COMFY" ] || fail "ComfyUI が無い。テンプレートは ComfyUI を選ぶこと"

need=0
missing_count=0
if [ "$STAGE" = "core" ] || [ "$STAGE" = "all" ]; then
  if [ ! -f "$COMFY/models/.active_flux.json" ]; then
    need=$((need + 18253611008))
    missing_count=$((missing_count + 1))
  fi
fi

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  st=$(stage_of "$dest")
  if [ "$STAGE" != "all" ] && [ "$STAGE" != "$st" ]; then continue; fi
  if [ "$st" = "llm" ] && [ -f /workspace/models/llm/.ollama_ready ]; then continue; fi
  if is_ready "$dest" "$size"; then continue; fi
  missing_count=$((missing_count + 1))
  if [ "$size" != "*" ]; then
    need=$((need + size))
  else
    case "$dest" in
      */loras/*|*/clip_vision/*) need=$((need + 2147483648)) ;;
      *) need=$((need + 16642998272)) ;;
    esac
  fi
done < <(sed -e '$a\' "$MAN")

if [ "$missing_count" -eq 0 ] && [ "$STAGE" != "core" ]; then
  exit 0
fi

headroom=6
[ "$STAGE" = "core" ] && headroom=10
need_gb=$(( need / 1073741824 + headroom ))
FREE=$(df -BG --output=avail /workspace | tail -1 | tr -dc '0-9')
[ -n "$FREE" ] || fail "空き容量を判定できない"
if [ "$need" -gt 0 ] && [ "$FREE" -lt "$need_gb" ]; then
  fail "[stage=$STAGE] 不足分 約${need_gb}GB に対し空き ${FREE}GB。ディスク容量を確認してください"
fi
echo "📦 [stage=$STAGE] 取得予定 約$(( need / 1073741824 ))GB / 空き ${FREE}GB"

command -v aria2c >/dev/null || { apt-get update -qq && apt-get install -y -qq aria2 >/dev/null; }
command -v ffmpeg  >/dev/null || apt-get install -y -qq ffmpeg >/dev/null
command -v aria2c >/dev/null || fail "aria2c 導入失敗"

if [ "$STAGE" = "core" ] || [ "$STAGE" = "all" ]; then
  "$PY" /workspace/Project-Dystopia-Core/scripts/fetch_nsfw_ckpt.py || fail "土台Fluxモデルの調達失敗" 2
fi

if [ "$STAGE" = "core" ] || [ "$STAGE" = "video" ] || [ "$STAGE" = "all" ]; then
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
    [ -d "$VHS_DIR" ] || fail "VHS 取得失敗"
    "$PY" -m pip install -q -r "$VHS_DIR/requirements.txt" 2>/dev/null \
      || "$PY" -m pip install -q --break-system-packages -r "$VHS_DIR/requirements.txt" 2>/dev/null || true
  fi
fi

bash /workspace/Project-Dystopia-Core/scripts/verify_urls.sh "$STAGE" || fail "URL検証で停止" 2

if [ -n "${HF_TOKEN:-}" ]; then
  AUTH=(--header="Authorization: Bearer ${HF_TOKEN}")
  CURL_AUTH=(-H "Authorization: Bearer ${HF_TOKEN}")
else
  AUTH=()
  CURL_AUTH=()
fi

resolve_hf_url() {
  local u="$1" code
  code=$(curl -sL -r 0-0 -o /dev/null -w '%{http_code}' --max-time 20 ${CURL_AUTH[@]+"${CURL_AUTH[@]}"} "$u")
  if [ "$code" = "200" ] || [ "$code" = "206" ]; then
    echo "$u"
    return 0
  fi
  HF_TARGET_URL="$u" "$PY" <<'PYEOF'
import json, os, re, sys, urllib.request
u = os.environ.get("HF_TARGET_URL", "")
m = re.match(r"https://huggingface\.co/([^/]+/[^/]+)/resolve/[^/]+/(.+)", u)
if not m:
    sys.exit(1)
repo, path = m.group(1), m.group(2)
base = path.rsplit("/", 1)[-1].lower()
api = "https://huggingface.co" + f"/api/models/{repo}"
try:
    req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        sibs = [x.get("rfilename", "") for x in json.load(r).get("siblings", [])]
except Exception:
    sys.exit(1)
for s in sibs:
    if s.rsplit("/", 1)[-1].lower() == base:
        print("https://huggingface.co" + f"/{repo}/resolve/main/{s}")
        sys.exit(0)
sys.exit(1)
PYEOF
}

downloaded_new=0

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  st=$(stage_of "$dest")
  if [ "$STAGE" != "all" ] && [ "$STAGE" != "$st" ]; then continue; fi
  if [ "$st" = "llm" ] && [ -f /workspace/models/llm/.ollama_ready ]; then continue; fi

  mkdir -p "$(dirname "$dest")"
  if is_ready "$dest" "$size"; then
    echo "  skip $(basename "$dest")"
    continue
  fi

  real_url=$(resolve_hf_url "$url" || true)
  if [ -z "$real_url" ] && [ "$st" = "llm" ]; then
    for alt in \
      "https://huggingface.co/Kujira/Underdog-Saluki-27B-1.0-MTP-Abliterated-GGUF/resolve/main/Underdog-Saluki-27B-1.0-IQ2-mix-MTP-abliterated.gguf"; do
      real_url=$(resolve_hf_url "$alt" || true)
      if [ -n "$real_url" ]; then
        dest="/workspace/models/llm/$(basename "$real_url")"
        break
      fi
    done
  fi

  if [ -z "$real_url" ]; then
    if is_soft_lora "$dest"; then
      echo "  ⚠ 任意高速化LoRAの取得をスキップ: $(basename "$dest")"
      continue
    fi
    fail "URL解決失敗 $(basename "$dest")"
  fi

  echo "  ⬇ 取得中: $(basename "$dest")"
  if ! aria2c -c -x4 -s4 -k1M --file-allocation=none --max-tries=8 --retry-wait=10 \
      --console-log-level=warn --summary-interval=0 ${AUTH[@]+"${AUTH[@]}"} \
      -d "$(dirname "$dest")" -o "$(basename "$dest")" "$real_url"; then
    if is_soft_lora "$dest"; then
      rm -f "$dest" "${dest}.aria2"
      echo "  ⚠ 任意高速化LoRAのDL失敗をスキップ: $(basename "$dest")"
      continue
    fi
    fail "DL失敗 $(basename "$dest")"
  fi
  downloaded_new=$((downloaded_new + 1))
done < <(sed -e '$a\' "$MAN")

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  st=$(stage_of "$dest")
  if [ "$STAGE" != "all" ] && [ "$STAGE" != "$st" ]; then continue; fi

  if [ "$st" = "llm" ]; then
    [ -f /workspace/models/llm/.ollama_ready ] && continue
    llm_found=$(find /workspace/models/llm -maxdepth 1 -name '*.gguf' 2>/dev/null | head -n1)
    [ -n "$llm_found" ] || fail "LLMモデル欠落"
    s=$(stat -c%s "$llm_found")
    [ "$s" -ge 1000000000 ] || fail "LLMサイズ異常 $(basename "$llm_found")"
    echo "  OK $(basename "$llm_found")"
    continue
  fi

  if [ ! -f "$dest" ] && is_soft_lora "$dest"; then
    continue
  fi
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

if [ "$STAGE" = "video" ] && [ "$downloaded_new" -gt 0 ]; then
  COMFY_URL=$(cat /workspace/.comfy_url 2>/dev/null || echo "http://127.0.0.1:18188")
  if curl -sf --max-time 3 "$COMFY_URL/system_stats" >/dev/null 2>&1; then
    if ! "$PY" -c "import requests; d=requests.get('$COMFY_URL/object_info/UNETLoader',timeout=15).json(); assert 'wan2.2_ti2v_5B_fp16.safetensors' in d['UNETLoader']['input']['required']['unet_name'][0]" 2>/dev/null; then
      echo "🔄 追加した動画モデルをComfyUIに認識させるため再読込します..."
      bash /workspace/Project-Dystopia-Core/scripts/boot_omega.sh --reload-only
    fi
  fi
fi

echo "✅ 資材完了 (stage=$STAGE)"
