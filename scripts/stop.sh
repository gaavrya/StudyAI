#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    if [ ! -S data/run/control.sock ]; then
        echo "StudyAI не запущен через start.sh."
        exit 0
    fi
    echo "Не найден Python из .venv. Восстановите окружение командой ./scripts/setup.sh." >&2
    exit 1
fi
exec .venv/bin/python -m scripts.lifecycle stop "$@"
