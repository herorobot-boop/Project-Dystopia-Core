#!/usr/bin/env bash
set -uo pipefail
MAN=/workspace/Project-Dystopia-Core/scripts/manifest.tsv
bad=0

while IFS=$'\t' read -r url dest size sha; do
  [ -z "${url:-}" ] && continue
  auth=()
  [ -n "${HF_TOKEN:-}" ] && auth=(-H "Authorization: Bearer ${HF_TOKEN}")
  code=$(curl -sL -r 0-0 -o /dev/null -w '%{http_code}' --max-time 25 "${auth[@]}" "$url")
  if [ "$code" != "200" ] && [ "$code" != "206" ]; then
    echo "❌ HTTP $code $(basename "$dest")"
    bad=$((bad + 1))
    continue
  fi
  echo "  OK $(basename "$dest")"
done < <(sed -e '$a\' "$MAN")

[ "$bad" -eq 0 ] && echo "✅ 全URL有効" || { echo "❌ $bad 件のURL異常"; exit 1; }
