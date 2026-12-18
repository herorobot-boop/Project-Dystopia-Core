#!/usr/bin/env bash
set -uo pipefail
STAGE="${1:-core}"
MAN=/workspace/Project-Dystopia-Core/scripts/manifest.tsv
bad=0

stage_of() {
  case "$1" in
    */models/llm/*) echo "llm" ;;
    *wan2.2*|*Wan2_2*|*umt5_xxl*|*clip_vision*) echo "video" ;;
    *) echo "core" ;;
  esac
}

is_optional() {
  case "$1" in
    *Lightning*|*Hyper-FLUX*|*/models/llm/*) return 0 ;;
    *) return 1 ;;
  esac
}

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  st=$(stage_of "$dest")
  if [ "$STAGE" != "all" ] && [ "$STAGE" != "$st" ]; then
    continue
  fi
  auth=()
  [ -n "${HF_TOKEN:-}" ] && auth=(-H "Authorization: Bearer ${HF_TOKEN}")
  code=$(curl -sL -r 0-0 -o /dev/null -w '%{http_code}' --max-time 25 "${auth[@]}" "$url")
  if [ "$code" != "200" ] && [ "$code" != "206" ]; then
    if is_optional "$dest"; then
      echo "  ⚠ HTTP $code $(basename "$dest") （取得時にAPI解決/代替を試行）"
      continue
    fi
    echo "❌ HTTP $code $(basename "$dest")"
    bad=$((bad + 1))
    continue
  fi
  echo "  OK [$st] $(basename "$dest")"
done < <(sed -e '$a\' "$MAN")

[ "$bad" -eq 0 ] && echo "✅ URL検証OK (stage=$STAGE)" || { echo "❌ $bad 件の必須URL異常"; exit 1; }
