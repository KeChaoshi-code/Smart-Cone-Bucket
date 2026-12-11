#!/usr/bin/env bash
# Install development dependencies; does not start services or migrate data.
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
conda_root="${RISK_CONDA_ROOT:-/opt/miniforge3}"
cd "$project_dir"
for component in backend frontend database; do
  "$conda_root/bin/mamba" env create --yes --file "environment.$component.yml"
done
"$conda_root/envs/riskplatform/bin/python" -m pip install -r backend/requirements-dev.txt
export PATH="$conda_root/envs/riskweb/bin:$PATH"
cd frontend
npm ci --include=optional
node -e 'require("lightningcss"); console.log("Native CSS compiler available")'
