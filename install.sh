#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPEN_AFTER=1
ZIP_INPUT=""
MODE="auto"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-open)
            OPEN_AFTER=0
            shift
            ;;
        --input)
            ZIP_INPUT="$2"
            shift 2
            ;;
        --mode)
            MODE="$2"
            shift 2
            ;;
        *)
            echo "Opción desconocida: $1" >&2
            echo "Uso: ./install.sh [--mode auto|native|docker] [--input /ruta/a/setup_mfc_*.zip] [--no-open]" >&2
            exit 1
            ;;
    esac
done

echo "=================================================================="
echo " Instalador Linux — Módulo Facilitador Contratación Pública (MFC)"
echo " Edición Entidades Contratantes (SERCOP Ecuador)"
echo "=================================================================="

for cmd in python3 7z curl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: Falta la dependencia '$cmd'. Por favor instálela antes de continuar." >&2
        exit 1
    fi
done

# Selección automática de motor: si hay daemon Docker local (/var/run/docker.sock) permite docker;
# de lo contrario usa el runtime nativo portable sin root (Bubblewrap + Apache 2.4 + PHP 5.6).
if [ "$MODE" = "auto" ]; then
    if command -v bwrap >/dev/null 2>&1 && command -v dpkg-deb >/dev/null 2>&1; then
        MODE="native"
    elif [ -S /var/run/docker.sock ] && command -v docker >/dev/null 2>&1; then
        MODE="docker"
    else
        echo "ERROR: No se detectó ni 'bwrap' (bubblewrap) ni un daemon Docker local (/var/run/docker.sock)." >&2
        echo "Instale bubblewrap ('sudo apt install bubblewrap') o Docker Engine." >&2
        exit 1
    fi
fi

echo "Motor seleccionado: $MODE"

cd "$REPO_DIR"
chmod +x tools/extract_msi.py tools/patch_linux.py tools/bootstrap_runtime.py bin/mfc-entidades docker/entrypoint.sh

echo ""
echo ">>> Paso 1/4: Extrayendo paquete MSI oficial del SERCOP..."
if [ -n "$ZIP_INPUT" ]; then
    python3 tools/extract_msi.py --input "$ZIP_INPUT"
else
    python3 tools/extract_msi.py
fi

echo ""
echo ">>> Paso 2/4: Aplicando parches de compatibilidad Linux y huella INTEGRIDAD..."
python3 tools/patch_linux.py

export PUID="$(id -u)"
export PGID="$(id -g)"
export MFC_DATA_DIR="${MFC_DATA_DIR:-$HOME/.local/share/mfc-entidades}"
mkdir -p "$MFC_DATA_DIR"
echo "$MODE" > "$MFC_DATA_DIR/.engine"

if [ ! -e "$REPO_DIR/data" ]; then
    ln -s "$MFC_DATA_DIR" "$REPO_DIR/data"
fi

echo ""
if [ "$MODE" = "native" ]; then
    echo ">>> Paso 3/4: Preparando Runtime Nativo Portable (Apache 2.4 + PHP 5.6 sin root ni Docker)..."
    python3 tools/bootstrap_runtime.py --runtime-dir "$MFC_DATA_DIR/runtime"

    # Detener instancia previa si estaba corriendo antes de actualizar archivos de aplicación
    "$REPO_DIR/bin/mfc-entidades" stop >/dev/null 2>&1 || true

    rm -rf "$MFC_DATA_DIR/app"
    mkdir -p "$MFC_DATA_DIR/app/seed"
    cp -a "$REPO_DIR/build/htdocs" "$MFC_DATA_DIR/app/htdocs"
    mv "$MFC_DATA_DIR/app/htdocs/mfc-cliente/app/db" "$MFC_DATA_DIR/app/seed/db"
    mv "$MFC_DATA_DIR/app/htdocs/mfc-cliente/web/uploads" "$MFC_DATA_DIR/app/seed/uploads"
    mv "$MFC_DATA_DIR/app/htdocs/mfc-cliente/app/logs" "$MFC_DATA_DIR/app/seed/logs"
    mv "$MFC_DATA_DIR/app/htdocs/mfc-cliente/src/Incop/Mfc/xml" "$MFC_DATA_DIR/app/seed/xml"
else
    echo ">>> Paso 3/4: Construyendo imagen Docker (PHP 5.6 + Apache 2.4 + SQLite + Mcrypt + SSH2)..."
    if docker compose version >/dev/null 2>&1; then
        docker compose -f "$REPO_DIR/docker-compose.yml" build
    else
        docker-compose -f "$REPO_DIR/docker-compose.yml" build
    fi
fi

echo ""
echo ">>> Paso 4/4: Instalando comando 'mfc-entidades', lanzador de escritorio e iniciando servidor..."
mkdir -p "$HOME/.local/bin" \
         "$HOME/.local/share/icons/hicolor/256x256/apps" \
         "$HOME/.local/share/applications" \
         "$HOME/.config/systemd/user"

ln -sfn "$REPO_DIR/bin/mfc-entidades" "$HOME/.local/bin/mfc-entidades"

if [ "$MODE" = "native" ]; then
    cat > "$HOME/.config/systemd/user/mfc-entidades.service" <<EOF
[Unit]
Description=Módulo Facilitador de la Contratación Pública - Entidades (SERCOP)
After=network.target

[Service]
Type=simple
Environment="MFC_PORT=${MFC_PORT:-6012}"
Environment="MFC_DATA_DIR=$MFC_DATA_DIR"
ExecStart=$HOME/.local/bin/mfc-entidades foreground
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload >/dev/null 2>&1 || true
        systemctl --user enable mfc-entidades.service >/dev/null 2>&1 || true
    fi
fi

if [ -f "$REPO_DIR/build/mfc-entidades.png" ]; then
    cp -f "$REPO_DIR/build/mfc-entidades.png" "$HOME/.local/share/icons/hicolor/256x256/apps/mfc-entidades.png"
fi

cat > "$HOME/.local/share/applications/mfc-entidades.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=MFC - Entidades (SERCOP)
GenericName=Módulo Facilitador de la Contratación Pública
Comment=Elaboración de PAC, Pliegos y Calificación para Entidades Contratantes (SERCOP Ecuador)
Exec=$HOME/.local/bin/mfc-entidades open
Icon=$HOME/.local/share/icons/hicolor/256x256/apps/mfc-entidades.png
Terminal=false
Categories=Office;Finance;Government;
StartupNotify=true
EOF

chmod +x "$HOME/.local/share/applications/mfc-entidades.desktop"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi

MFC_ENGINE="$MODE" "$REPO_DIR/bin/mfc-entidades" start

echo ""
echo "=================================================================="
echo " INSTALACIÓN COMPLETADA CON ÉXITO (Modo: $MODE)"
echo "------------------------------------------------------------------"
echo " URL Local   : http://localhost:6012/mfc-cliente/web/app.php"
echo " Datos SQLite: $MFC_DATA_DIR/db/mfc.db"
echo " Comando CLI : mfc-entidades [open|start|stop|restart|status|backup]"
echo " Menú Linux  : Busque 'MFC - Entidades (SERCOP)' en sus aplicaciones"
echo "=================================================================="

if [ "$OPEN_AFTER" -eq 1 ]; then
    MFC_ENGINE="$MODE" "$REPO_DIR/bin/mfc-entidades" open
fi
