#!/usr/bin/env bash
# Consistent PostgreSQL snapshot; never prints connection credentials or table contents.
set -euo pipefail
umask 077
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
database_bin="${RISK_CONDA_ROOT:-/opt/miniforge3}/envs/riskdb/bin"
if [[ $# -ne 0 || -L backups || ! -x "$database_bin/pg_dump" ]]; then
  echo '请检查原生数据库工具及 backups 目录；此脚本不接受参数。' >&2
  exit 1
fi
mkdir -p backups
chmod 700 backups
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
archive="$(mktemp "backups/risk-incident-${stamp}-XXXXXX.dump")"
complete=false
trap 'if [[ "$complete" != true ]]; then rm -f -- "$archive" "${archive}.sha256"; fi' EXIT
runuser -u riskdb -- "$database_bin/pg_dump" --no-password \
  --host=/var/lib/risk-incident-platform --port=5433 --username=riskdb \
  --format=custom --dbname=risk_incident > "$archive"
test -s "$archive"
"$database_bin/pg_restore" --list "$archive" > /dev/null
sha256sum "$archive" > "${archive}.sha256"
sha256sum --check "${archive}.sha256"
complete=true
printf '私有数据库备份：%s/%s\n' "$project_dir" "$archive"
