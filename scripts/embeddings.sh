#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    echo "Сначала выполните ./scripts/setup.sh." >&2
    exit 1
fi
export HF_HOME="${HF_HOME:-$PWD/data/models}"
exec .venv/bin/python - <<'PY'
from sentence_transformers import SentenceTransformer

from backend.config import Config

name = Config().embedding_model
print(f"Подготовка модели {name}…", flush=True)
model = SentenceTransformer(name, device="cpu")
vector = model.encode(["query: проверка"], normalize_embeddings=True)
print(f"Модель готова. Размерность вектора: {vector.shape[1]}")
PY
