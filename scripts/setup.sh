#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
    if ! command -v python3.12 >/dev/null 2>&1; then
        echo "Не найден python3.12. На macOS выполните brew install python@3.12." >&2
        exit 1
    fi
    python3.12 -m venv .venv
fi
if ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
    echo "Проект рассчитан на Python 3.12. Переместите старую .venv и повторите установку." >&2
    exit 1
fi
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    .venv/bin/python -m ensurepip
fi
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
if [ ! -e .env ]; then
    (umask 077 && cp .env.example .env)
fi
echo "Окружение готово. Подготовка моделей описана в README.md."
