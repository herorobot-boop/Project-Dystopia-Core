#!/usr/bin/env bash
set -uo pipefail
ROOT=/workspace/Project-Dystopia-Core
PORT=8090
LOG=/workspace/logs/gallery.log
PY=/usr/local/bin/python3
[ -x "$PY" ] || PY=$(command -v python3)
mkdir -p /workspace/logs "$ROOT/out/raw"

if pgrep -f "gallery_server.py" >/dev/null 2>&1; then
  echo "✅ 既に起動中: Port ${PORT} （RunPodのHTTP 8090を開いてください）"
  exit 0
fi

nohup "$PY" "$ROOT/scripts/gallery_server.py" "$PORT" >> "$LOG" 2>&1 &
for _ in $(seq 1 15); do
  sleep 1
  if curl -sf --max-time 2 "http://127.0.0.1:${PORT}/" >/dev/null; then
    echo "✅ ギャラリー起動完了: Port ${PORT} （http://<pod-id>-8090.proxy.runpod.net）"
    exit 0
  fi
done
tail -n 20 "$LOG"
echo "❌ 起動失敗"
exit 1
