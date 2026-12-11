#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${RISK_BACKEND:-java}" == java ]]; then
  export WS_ALLOWED_ORIGINS="${WS_ALLOWED_ORIGINS:-http://47.108.26.28:8080,http://172.26.220.59:8080,http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:8081,http://localhost:8081,http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173,http://127.0.0.1:18080,http://localhost:18080}"
  exec bash "$project_dir/scripts/java_backend.sh" run
fi
if [[ "${RISK_BACKEND:-java}" != python ]]; then
  echo 'RISK_BACKEND 只能是 java 或 python。' >&2
  exit 2
fi
source "${RISK_CONDA_ROOT:-/opt/miniforge3}/etc/profile.d/conda.sh"
conda activate riskplatform
cd "$project_dir"
unset DATABASE_URL SECRET_KEY TEST_DATABASE_URL
export WS_ALLOWED_ORIGINS="${WS_ALLOWED_ORIGINS:-http://47.108.26.28:8080,http://172.26.220.59:8080,http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:8081,http://localhost:8081,http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173,http://127.0.0.1:18080,http://localhost:18080}"
exec python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 \
  --port 8000 --workers 1 --reload --reload-dir backend/app \
  --ws-max-size 4096 --no-access-log --no-proxy-headers
