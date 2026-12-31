#!/usr/bin/env bash
set -euo pipefail

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

# Alinear UID/GID de www-data con el usuario del host para evitar archivos bloqueados por root
if [ "$(id -g www-data)" != "$PGID" ]; then
    groupmod -o -g "$PGID" www-data
fi
if [ "$(id -u www-data)" != "$PUID" ]; then
    usermod -o -u "$PUID" www-data
fi

mkdir -p /data/db \
         /data/uploads/documents/calificacion \
         /data/uploads/documents/ofertas \
         /data/uploads/documents/pac \
         /data/uploads/documents/pliegos \
         /data/logs \
         /data/xml

# 1. Inicializar base SQLite solo en la primera ejecución (preserva datos del usuario)
if [ ! -f /data/db/mfc.db ]; then
    echo "[MFC-Linux] Inicializando base de datos SQLite mfc.db..."
    cp -a /opt/mfc-seed/db/mfc.db /data/db/mfc.db
fi

# 2. Inicializar catálogos XML (y actualizar todos los catálogos si cambió la versión MFC)
SEED_VER="$(sed -n 's/.*<version[^>]*>[[:space:]]*\([^<[:space:]]*\)[[:space:]]*<\/version>.*/\1/p' /opt/mfc-seed/xml/version.xml 2>/dev/null | head -n 1)"
LIVE_VER="$(sed -n 's/.*<version[^>]*>[[:space:]]*\([^<[:space:]]*\)[[:space:]]*<\/version>.*/\1/p' /data/xml/version.xml 2>/dev/null | head -n 1)"
if [ ! -f /data/xml/version.xml ] || { [ -n "$SEED_VER" ] && [ "$SEED_VER" != "$LIVE_VER" ]; }; then
    echo "[MFC-Linux] Sincronizando catálogos XML oficiales del SERCOP (${LIVE_VER:-inicial} -> ${SEED_VER})..."
    cp -af /opt/mfc-seed/xml/. /data/xml/
else
    # Copiar únicamente archivos XML nuevos que no existan aún en el volumen
    cp -an /opt/mfc-seed/xml/. /data/xml/ || true
fi

# 3. Limpiar tabla TMEP_CHK_ARCH al arrancar para que revisionChkArch() recalcule SHA-1 válidos
sqlite3 /data/db/mfc.db "DELETE FROM TMEP_CHK_ARCH;" 2>/dev/null || true

# 4. Asegurar archivos de log esperados por DefaultController::borrarLog() y generarLogError()
for logfile in prod.log dev.log Mfc-Cliente.log; do
    touch "/data/logs/$logfile"
done

# 5. Enlazar directorios persistentes hacia la aplicación Symfony
rm -rf /var/www/htdocs/mfc-cliente/app/db \
       /var/www/htdocs/mfc-cliente/web/uploads \
       /var/www/htdocs/mfc-cliente/app/logs \
       /var/www/htdocs/mfc-cliente/src/Incop/Mfc/xml \
       /var/www/htdocs/mfc-cliente/app/cache/*

ln -sfn /data/db      /var/www/htdocs/mfc-cliente/app/db
ln -sfn /data/uploads /var/www/htdocs/mfc-cliente/web/uploads
ln -sfn /data/logs    /var/www/htdocs/mfc-cliente/app/logs
ln -sfn /data/xml     /var/www/htdocs/mfc-cliente/src/Incop/Mfc/xml

mkdir -p /var/www/htdocs/mfc-cliente/app/cache
chown -R www-data:www-data /data /var/www/htdocs/mfc-cliente/app/cache /var/log/apache2

echo "[MFC-Linux] Módulo Facilitador de la Contratación Pública - Entidades listo en http://127.0.0.1:6012/mfc-cliente/web/app.php"
exec "$@"
