#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
java_bin="${JAVA_HOME:-$project_dir/.tools/jdk-21}/bin/java"
formatter="$project_dir/.tools/google-java-format-1.24.0-all-deps.jar"
if [[ ! -x "$java_bin" || ! -f "$formatter" ]]; then
  echo '请先执行 bash scripts/setup_java.sh。' >&2
  exit 1
fi
if [[ $# -eq 0 ]]; then
  flags=(--replace)
elif [[ $# -eq 1 && "$1" == --check ]]; then
  flags=(--dry-run --set-exit-if-changed)
else
  echo '用法：format_java.sh [--check]' >&2
  exit 2
fi
rg --files -0 "$project_dir/backend-java/src" -g '*.java' |
  xargs -0 "$java_bin" -jar "$formatter" --aosp "${flags[@]}"
if [[ $# -eq 0 ]]; then
  # Indent concatenations introduced by the formatter's long-string reflow.
  rg --files -0 "$project_dir/backend-java/src" -g '*.java' |
    xargs -0 "$java_bin" -jar "$formatter" --aosp --replace
fi
