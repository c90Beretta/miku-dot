#!/usr/bin/env bash
# One-command local environment setup using uv + Python 3.12
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

echo "[miku-dot] Creando entorno virtual Python 3.12 con uv..."
uv venv --python 3.12 .venv

echo "[miku-dot] Instalando miku-brain y miku-satellite en modo editable..."
uv pip install --python .venv/bin/python -e "./brain[dev]" -e "./satellite[dev]"

if [[ ! -f brain/config.yaml ]]; then
    cp brain/config.example.yaml brain/config.yaml
    echo "[miku-dot] Creado brain/config.yaml desde plantilla."
fi

if [[ ! -f satellite/satellite.yaml ]]; then
    cp satellite/satellite.example.yaml satellite/satellite.yaml
    echo "[miku-dot] Creado satellite/satellite.yaml desde plantilla."
fi

echo ""
echo "[miku-dot] ¡Entorno listo!"
echo "  1. Descarga Kokoro + Sherpa KWS: .venv/bin/miku-brain download-models"
echo "  2. Inicia el cerebro IA:         .venv/bin/miku-brain serve"
echo "  3. Inicia el satélite local:     .venv/bin/miku-satellite run"
