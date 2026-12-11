#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
action="${1:-run}"
if [[ $# -gt 0 ]]; then shift; fi
if [[ "$action" == build ]]; then
  exec bash "$project_dir/backend-java/mvnw" -B package "$@"
fi
java_bin="${JAVA_HOME:-$project_dir/.tools/jdk-21}/bin/java"
jar_file="$project_dir/backend-java/target/risk-platform-backend-1.0.0.jar"
control_python="${RISK_CONTROL_PYTHON:-$(command -v python3 || true)}"
if [[ -z "$control_python" ]]; then
  control_python="${RISK_CONDA_ROOT:-/opt/miniforge3}/envs/riskplatform/bin/python"
fi
if [[ -n "${RISK_JAVA_RELEASE:-}" ]]; then
  jar_file="$("$control_python" -B "$project_dir/scripts/java_artifact.py" validate "$RISK_JAVA_RELEASE")"
elif [[ "$action" == run ]]; then
  jar_file="$("$control_python" -B "$project_dir/scripts/java_artifact.py" select)"
fi
if [[ ! -x "$java_bin" || ! -f "$jar_file" ]]; then
  echo '请先执行 bash scripts/setup_java.sh 和 bash scripts/java_backend.sh build。' >&2
  exit 1
fi
case "$action" in
  check) command_args=(--database-check) ;;
  migrate) command_args=(--migrate) ;;
  version) command_args=(--version) ;;
  sweep) command_args=(--alarm-sweep) ;;
  init-admin) command_args=(--init-admin) ;;
  run) command_args=() ;;
  *) echo '用法：java_backend.sh {build|check|migrate|version|sweep|init-admin|run}' >&2; exit 2 ;;
esac
if [[ "$action" != run && $# -gt 0 ]]; then
  echo '此操作不接受额外参数。' >&2
  exit 2
fi
exec "$java_bin" -Xms64m -Xmx512m -XX:+ExitOnOutOfMemoryError -Drisk.lifecycle=true "-Drisk.project-root=$project_dir" -jar "$jar_file" "${command_args[@]}" "$@"
