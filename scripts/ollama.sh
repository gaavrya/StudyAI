#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -x data/ollama/cli/ollama ]; then
    export OLLAMA_MODELS="$PWD/data/ollama/models"
    exec data/ollama/cli/ollama serve
fi
exec ollama serve
