#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source "${RISK_CONDA_ROOT:-/opt/miniforge3}/etc/profile.d/conda.sh"
conda activate riskweb
cd "$project_dir/frontend"
exec npm run dev -- --port 8080
