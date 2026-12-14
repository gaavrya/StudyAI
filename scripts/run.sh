#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    echo "Сначала выполните ./scripts/setup.sh." >&2
    exit 1
fi
export HF_HOME="${HF_HOME:-$PWD/data/models}"
exec .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
