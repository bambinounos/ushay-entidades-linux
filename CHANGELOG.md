# Changelog

Todos los cambios notables de `ushay-entidades-linux` se documentan en este archivo.

## [v1.0.0] - 2026-12-09

### Lanzamiento Inicial para la Comunidad
- **Extractor MSI 100% nativo en Linux (`tools/extract_msi.py`):** Decodifica directamente las tablas binarias del instalador oficial `setup_mfc_1.16.0_win8_11.msi` usando Python 3 + `7z` (sin Wine ni `msitools`), reconstruyendo los `6.206` archivos y el ícono de escritorio.
- **Paridad criptográfica al 100% con el Portal SOCE (`tools/patch_linux.py`):**
  - Captura previa y preservación exacta de la huella `SHA-512` oficial `TMEP_CONTRATACIONES.INTEGRIDAD` (`066bdbbf...`).
  - Soporte íntegro del cifrado `MCRYPT_RIJNDAEL_128` CBC para presupuestos de Subasta Inversa Electrónica y empaquetado `.ushay` / `pac.zip`.
- **Doble motor de ejecución en Linux (`install.sh` + `bin/mfc-entidades`):**
  - **Modo Nativo Portable (`native`, predeterminado):** Runtime autónomo en espacio de usuario basado en Bubblewrap (`bwrap`) + Apache 2.4 + PHP 5.6 (paquetes oficiales Debian Bookworm + Sury verificados por `SHA-256`, OpenSSL 3 / TLS moderno, `~15 MB` de RAM) integrado con `systemd --user` (`mfc-entidades.service`), sin requerir Docker ni permisos `sudo`.
  - **Modo Contenedor (`docker`):** `Dockerfile` (`debian:bookworm-slim` + Sury PHP 5.6) y `docker-compose.yml` con healthcheck y mapeo de `PUID`/`PGID`.
- **Correcciones de compatibilidad Linux y mejoras sobre upstream:**
  - Eliminación del bloqueo artificial a Microsoft Edge y de la consulta bloqueante a `learn.microsoft.com` en cada carga de inicio (habilita Firefox, Chrome, Chromium, Brave y automatización con Playwright incluso sin conexión).
  - Corrección de bug upstream en `importarFeriadosDesdeWS()` que provocaba bloqueo de `revisionChkArch()` (`TMEP_CHK_ARCH`) tras actualizar `feriados.xml` desde el servicio SOAP del SERCOP.
  - Adaptación POSIX de limpieza de caché, rutas temporales SFTP y cálculo `md5_file()`.
- **Integración de escritorio Linux:** Lanzador `.desktop`, ícono de alta resolución, apertura en ventana dedicada (`--app`) y comando `mfc-entidades` (`open`, `start`, `stop`, `restart`, `status`, `logs`, `backup`).
- **Validación E2E real contra SERCOP / SOCE 2026:** Verificados registro institucional, actualización de versión/feriados 2026, sincronización de siglas SOAP (`swSiglasEntidad.php`) y descarga en vivo de partidas del PAC 2026 (`swConsPAC.php`).
