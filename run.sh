#!/usr/bin/env bash
# One-shot: process every PDF, refresh every workbook + report.
# Usage:
#   ./run.sh              incremental (skips papers already done)
#   ./run.sh --force      redo everything, overwrite existing workbooks
set -euo pipefail
cd "$(dirname "$0")"
.venv/bin/python -m jeepipe run "$@"
