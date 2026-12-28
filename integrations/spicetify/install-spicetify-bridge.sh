#!/usr/bin/env bash
# Installs (or uninstalls) the keyless Miku-Dot Spotify Bridge extension into Spicetify.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXT_SRC="${SCRIPT_DIR}/miku-bridge.js"
SPICETIFY_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/spicetify"
EXT_DST="${SPICETIFY_DIR}/Extensions/miku-bridge.js"

DRY_RUN=0
UNINSTALL=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --uninstall) UNINSTALL=1; shift ;;
        -h|--help)
            echo "Uso: $0 [--dry-run] [--uninstall]"
            exit 0
            ;;
        *) echo "Opción desconocida: $1" >&2; exit 1 ;;
    esac
done

SPICETIFY_BIN="$(command -v spicetify || echo "$HOME/.spicetify/spicetify")"
if [[ ! -x "${SPICETIFY_BIN}" ]]; then
    echo "Error: no se encontró 'spicetify'. Instálalo primero desde https://spicetify.app" >&2
    exit 1
fi

if [[ "${UNINSTALL}" -eq 1 ]]; then
    echo "[miku-spicetify] Desinstalando miku-bridge.js..."
    if [[ "${DRY_RUN}" -eq 0 ]]; then
        "${SPICETIFY_BIN}" config extensions miku-bridge.js-
        rm -f "${EXT_DST}"
        "${SPICETIFY_BIN}" apply
    else
        echo "  [dry-run] eliminaría ${EXT_DST} y ejecutaría spicetify apply"
    fi
    echo "[miku-spicetify] Desinstalación completada."
    exit 0
fi

echo "[miku-spicetify] Instalando ${EXT_SRC} -> ${EXT_DST}"
if [[ "${DRY_RUN}" -eq 0 ]]; then
    mkdir -p "$(dirname "${EXT_DST}")"
    cp "${EXT_SRC}" "${EXT_DST}"
    "${SPICETIFY_BIN}" config extensions miku-bridge.js
    "${SPICETIFY_BIN}" apply
else
    echo "  [dry-run] copiaría miku-bridge.js y ejecutaría spicetify config extensions miku-bridge.js && spicetify apply"
fi

echo "[miku-spicetify] ¡Listo! Reinicia Spotify si no recargó automáticamente."
echo "  Nota: si Miku-Brain corre en otra PC (ej. 192.168.1.50), abre DevTools en Spotify y ejecuta:"
echo "  localStorage.setItem('miku_brain_spotify_ws', 'ws://192.168.1.50:8765/ws/spotify-bridge')"
