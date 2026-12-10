#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

echo "Deteniendo servicio MFC - Entidades..."
"$REPO_DIR/bin/mfc-entidades" stop >/dev/null 2>&1 || true

if [ -S /var/run/docker.sock ] && command -v docker >/dev/null 2>&1; then
    if docker compose version >/dev/null 2>&1; then
        docker compose down >/dev/null 2>&1 || true
    else
        docker-compose down >/dev/null 2>&1 || true
    fi
fi

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now mfc-entidades >/dev/null 2>&1 || true
fi

rm -f "$HOME/.local/bin/mfc-entidades" \
      "$HOME/.config/systemd/user/mfc-entidades.service" \
      "$HOME/.local/share/applications/mfc-entidades.desktop" \
      "$HOME/.local/share/icons/hicolor/256x256/apps/mfc-entidades.png"

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
fi

echo "Desinstalación completada."
echo "NOTA: Sus datos y pliegos en ~/.local/share/mfc-entidades/{db,uploads,xml,backups} se conservaron intactos por seguridad."
