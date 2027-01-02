#!/usr/bin/env bash
set -uo pipefail
cd /workspace/Project-Dystopia-Core || exit 1

resolve_py() {
  local cand
  for cand in \
    $(find -L /workspace/ComfyUI /workspace/runpod-slim /opt -maxdepth 5 -name python3 -path '*/bin/python3' 2>/dev/null) \
    /usr/local/bin/python3 "$(command -v python3)"; do
    if [ -x "$cand" ] && "$cand" -c "import requests" >/dev/null 2>&1; then
      echo "$cand"; return 0
    fi
  done
  command -v python3
}

PY=$(resolve_py)
rc=0
echo "== 構文 =="; "$PY" -m py_compile scripts/*.py || rc=1
echo "== ノード =="; "$PY" scripts/audit_nodes.py || rc=1
echo "== ローカルモデル =="; "$PY" scripts/audit_models.py || rc=1
echo "== URL =="; "$PY" scripts/audit_urls.py || rc=1
echo "== 結果: $([ $rc -eq 0 ] && echo 合格 || echo 要修正) =="
exit $rc
