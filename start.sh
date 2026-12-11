#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_python="${RISK_CONTROL_PYTHON:-$(command -v python3 || true)}"
if [[ -z "$project_python" ]]; then
  project_python="${RISK_CONDA_ROOT:-/opt/miniforge3}/envs/riskplatform/bin/python"
fi
if [[ ! -x "$project_python" ]]; then
  echo '未找到 Python 3 项目管理解释器，请安装系统 python3 或设置 RISK_CONTROL_PYTHON。' >&2
  exit 1
fi
case "${1:-}" in
  start|stop|switch-backend|restart-backend|status) exec "$project_python" -B "$project_dir/scripts/manage_project.py" "$@" ;;
  *) exec "$project_python" -B "$project_dir/scripts/manage_project.py" start "$@" ;;
esac
