# USHAY / MFC - Entidades para Linux (`v1.17.0`)

[![Licencia: MIT](https://img.shields.io/badge/Licencia-MIT-green.svg)](LICENSE)
[![Plataforma: Linux x86_64 | ARM64](https://img.shields.io/badge/Plataforma-Linux%20x86__64%20%7C%20ARM64-blue.svg)](#requisitos-en-linux)
[![MFC SERCOP: v1.17.0](https://img.shields.io/badge/SERCOP%20MFC-v1.17.0-orange.svg)](docs/ARQUITECTURA_Y_FORMATO_USHAY.md)
[![Compatibilidad SOCE: 100%](https://img.shields.io/badge/Compatibilidad%20SOCE-100%25-brightgreen.svg)](docs/ARQUITECTURA_Y_FORMATO_USHAY.md)

Ejecución **100% nativa en Linux `x86_64` y `ARM64 / aarch64` (sin Wine ni máquinas virtuales)** del **Módulo Facilitador de la Contratación Pública — Entidades Contratantes (`MFC v1.17.0`)** del SERCOP (Ecuador), con compatibilidad binaria y criptográfica al **100%** para generar e importar archivos `.ushay`, `pac.zip`, sincronizar el PAC en vivo desde el **Portal SOCE (`compraspublicas.gob.ec`)** y emitir reportes PDF oficiales listos para firmar con **FirmaEC**.

![Pantalla de Inicio MFC - Entidades corriendo nativamente en Linux](docs/images/mfc-inicio-linux.png)

---

## Características Principales

- **Doble motor a elección (Nativo sin Docker o Contenedor Docker):**
  | Modo | Requisitos | Consumo RAM | Ideal para |
  |---|---|---|---|
  | **Nativo Portable (`--mode native`)** *(por defecto)* | Sin `sudo`, sin Docker (`bubblewrap` + servicio `systemd --user`) | **~15 MB** activo / **0 MB** detenido | Laptops y escritorios Linux (Ubuntu, Debian, Mint, Fedora, Arch) |
  | **Docker (`--mode docker`)** | `docker` + `docker compose` | ~45 MB | Servidores o entornos estandarizados con Docker |
- **100% Compatible con el Portal SOCE:**
  - **Huella `SHA-512` `INTEGRIDAD` idéntica a Windows:** Calcula el hash del árbol `src/` oficial intacto antes de parchear, garantizando que todo pliego `.ushay` exportado tenga exactamente la misma firma de integridad que una instalación en `C:\mfc`.
  - **Cifrado Subasta Inversa (`MCRYPT_RIJNDAEL_128` CBC)** y formato `.ushay` / `pac.zip` intactos.
  - **Conexión SOAP y SFTP en vivo sobre OpenSSL 3 / TLS moderno:** Descarga partidas del PAC desde el SOCE (`swConsPAC.php`), sincroniza siglas institucionales (`swSiglasEntidad.php`), actualiza feriados nacionales (`swFeriados.php`) y verifica versiones (`sftpmfc.compraspublicas.gob.ec`).
- **Sin bloqueo a Microsoft Edge + Arranque instantáneo (`< 40 ms`):** Funciona en **Firefox, Chrome, Chromium, Brave, Edge** e incluso sin conexión a internet.
- **Compilador CLI Ultrarrápido para Agentes IA (`mfc-entidades compile` — Exclusivo de Linux):** Compila un expediente JSON completo (con 100+ sub-ítems técnicos atómicos, Vigencia Tecnológica, TDR, cronograma hábil y matriz sobre 100 puntos) a archivo `.ushay` + PDFs oficiales en **~5 segundos** (~220x más rápido que llenar pantallas en navegador), usando sandboxes efímeros del kernel Linux (`bubblewrap --ro-bind`) sin tocar ni bloquear tu sesión web activa en `:6012`.
- **Corrige bug de bloqueo tras actualizar feriados:** Evita el falso error *"Se ha modificado un archivo de parametrización"* (`TMEP_CHK_ARCH`) luego de sincronizar `feriados.xml` con el SERCOP.
- **Corrige bug histórico del SERCOP en PDF de Especificaciones Técnicas:** Añade el carácter `.` faltante en `mfc-reportes/libs/funcionesImprimir.php` para que `Tipo de procedimiento:` imprima `LICITACION` / `SUBASTA INVERSA` en lugar de `sin datos` en rojo (sin tocar `mfc-cliente/src/` ni alterar `INTEGRIDAD`).
- **100% Legal y Libre (`MIT`):** No redistribuye binarios ni código propietario del SERCOP; desempaqueta localmente el `.zip`/`.msi` oficial provisto por el usuario.

---

## Requisitos en Linux

1. **Paquetes base del sistema:**
   - **Ubuntu / Debian / Linux Mint:**
     ```bash
     sudo apt update && sudo apt install -y python3 7zip curl bubblewrap dpkg sqlite3
     ```
     *(En versiones anteriores de Ubuntu/Debian donde `7zip` se llame `p7zip-full`, usar `p7zip-full`).*
   - **Fedora:**
     ```bash
     sudo dnf install -y python3 p7zip p7zip-plugins curl bubblewrap dpkg sqlite
     ```
   - **Arch / Manjaro:**
     ```bash
     sudo pacman -S --needed python 7zip curl bubblewrap dpkg sqlite
     ```
2. **Instalador oficial del SERCOP:**
   Descargue **`setup_mfc_1.17.0_win8_11.zip`** desde la página oficial del [Módulo Facilitador de la Contratación Pública del SERCOP](https://portal.compraspublicas.gob.ec/sercop/modulo-facilitador-de-compra-publica/) y colóquelo en la carpeta de este proyecto o en `~/Descargas`.

---

## Instalación Rápida (1 Comando)

```bash
git clone https://github.com/bambinounos/ushay-entidades-linux.git
cd ushay-entidades-linux
chmod +x install.sh
./install.sh
```

### Opciones avanzadas de instalación
```bash
./install.sh --mode native                    # Modo nativo portable sin Docker ni sudo (predeterminado)
./install.sh --mode docker                    # Modo contenedor Docker Compose
./install.sh --input /ruta/a/setup_mfc.zip    # Indicar ruta específica al ZIP/MSI oficial del SERCOP
./install.sh --no-open                        # Instalar y levantar el servicio sin abrir navegador
```

---

## Uso Diario

Una vez instalado, puede abrirlo desde el menú de aplicaciones de su escritorio buscando **"MFC - Entidades (SERCOP)"** (se abrirá en una ventana dedicada estilo aplicación nativa) o desde la terminal con el comando `mfc-entidades`:

```bash
mfc-entidades open      # Inicia el servicio (si estaba detenido) y abre la ventana de MFC
mfc-entidades start     # Inicia el servidor en segundo plano (http://localhost:6012)
mfc-entidades stop      # Detiene el servidor (0 MB de consumo en reposo)
mfc-entidades restart   # Reinicia el servidor
mfc-entidades status    # Muestra el estado del servicio systemd --user / Docker
mfc-entidades compile   # Compila un pliego JSON -> .ushay + PDFs oficiales en ~5 segundos
mfc-entidades backup    # Genera un respaldo .tar.gz de su base SQLite y documentos adjuntos
mfc-entidades logs      # Muestra los logs en tiempo real de Apache y Symfony
```

*(Si `~/.local/bin` aún no está en su `PATH`, puede ejecutar `./bin/mfc-entidades` o cerrar y volver a abrir su sesión).*

**URL directa en cualquier navegador:**
`http://localhost:6012/mfc-cliente/web/` *(o `http://localhost:6012/`)*

---

## Persistencia de Datos y Respaldos

Toda su información institucional (Datos de la Entidad, PAC, Pliegos, Ofertas cargadas, Calificaciones y PDFs adjuntos) se almacena de forma segura en su directorio de usuario, separada del código del proyecto:

```text
~/.local/share/mfc-entidades/
├── db/mfc.db            # Base de datos SQLite 3 (86 tablas)
├── uploads/documents/   # Anexos de pliegos, PAC, ofertas, calificaciones y logo JPG
├── xml/                 # Catálogos XML y feriados sincronizados con el SERCOP
├── logs/                # Logs de aplicación
├── runtime/             # Runtime portable Debian Bookworm + PHP 5.6.40 + Apache 2.4
└── backups/             # Respaldos completos creados con 'mfc-entidades backup'
```

---

## Superpoder Exclusivo en Linux: Compilador CLI + Skill para Agentes IA (`~5 segundos`)

En Windows, el MFC oficial corre sobre un único servicio Apache monolítico bloqueando una sola base `C:\Mfc\...`, obligando a llenar decenas de formularios clic por clic (~25–40 minutos por pliego, o ~20+ minutos incluso con agentes de navegador).

En **Linux**, `ushay-entidades-linux` aprovecha **namespaces de usuario del kernel Linux (`bubblewrap --ro-bind` + `tmpfs`)** (o contenedores efímeros Docker) para incluir un **compilador híbrido por línea de comandos**:

```bash
# Compilar un pliego completo con 27 sub-ítems atómicos y Vigencia Tecnológica en ~5 segundos:
mfc-entidades compile examples/licitacion_maquinaria_vt_subitems.json -o ./salida_pliego

# Compilar una Subasta Inversa Electrónica (con cifrado Rijndael-128 del presupuesto):
mfc-entidades compile examples/subasta_inversa_bienes.json -o ./salida_subasta

# Compilar e importar automáticamente el .ushay a tu bandeja web activa en localhost:6012:
mfc-entidades compile mi_pliego.json -o ./salida_pliego --import-to-ui
```

### ¿Qué hace internamente `mfc-entidades compile`?
1. **Aislamiento total (`0` interferencia con `:6012`):** Lee los datos de tu Entidad Contratante y tu PAC desde `mfc.db` en modo **solo lectura (`?mode=ro`)**, monta el runtime en `--ro-bind` y levanta un Apache 2.4 + PHP 5.6 efímero en un puerto libre aleatorio sobre `/tmp`. Puedes compilar 5 pliegos en paralelo mientras otra persona trabaja en `http://localhost:6012`.
2. **100% Validación y Exportación Oficial SERCOP:** Ejecuta `NumerosALetras.php`, calcula el umbral VAE ponderado, patrimonio, días hábiles del cronograma (saltando fines de semana y `feriados.xml`), pasa obligatoriamente por el `ValidacionController` oficial de Symfony, exporta el `.ushay` con huella `SHA-512` `INTEGRIDAD` oficial y renderiza los 3 reportes PDF oficiales en TCPDF (`Pliego_Oficial.pdf`, `Especificaciones_Tecnicas.pdf` / `Terminos_Referencia.pdf` y `Partidas_PAC.pdf`).
3. **Desglose Atómico de Sub-Ítems para Calificación Limpia (`1.1`, `1.2`, `1.3`...):**
   - Cuando un humano o un agente de navegador intenta ahorrar clics agrupando varios requisitos por subsistema en una sola fila (ej. meter 7 datos de *Motor* en una sola celda), luego **se vuelve muy difícil calificar `Cumple / No Cumple`** en `USHAY Calificación` porque el sistema genera una sola casilla para todo el grupo.
   - Con `mfc-entidades compile`, definir **100+ sub-ítems atómicos toma 2 milisegundos**: usa `grupos_sub_items` o `sub_items` (con soporte completo para las 5 columnas oficiales: *Atributo*, *Requisito*, *Condición*, *Cantidad* y *Unidad*) y el compilador genera automáticamente cada fila individual (`1.1 MOTOR - Cilindraje`, `1.2 MOTOR - Potencia neta`, etc.) e incluso separa pares `Parámetro: Valor; ...` agrupados por error.

### Conectar con Agentes de IA (Claude Code, Antigravity, Cursor, Codex, OpenCode)

El repositorio incluye una **Skill lista para agentes** en [`skills/mfc-pliego/SKILL.md`](skills/mfc-pliego/SKILL.md) y plantillas completas en [`examples/`](examples/). Basta con enlazar la carpeta `skills/mfc-pliego` en el directorio de skills de tu agente IA para pedirle en lenguaje natural: *"Pásame este TDR y estudio de mercado a archivo `.ushay` y PDFs con sub-ítems desglosados uno por uno"*.

*(Además, como la interfaz web local en `http://localhost:6012` responde en `< 40 ms` sobre HTML estándar sin bloqueos de Edge, también puedes automatizar pantallas puntuales con **Playwright** cuando lo necesites).*

---

## Documentación Técnica Profunda

Consulte [**docs/ARQUITECTURA_Y_FORMATO_USHAY.md**](docs/ARQUITECTURA_Y_FORMATO_USHAY.md) para revisar la especificación completa de:
- Estructura interna de tablas SQLite y catálogos XML.
- Formato binario `.ushay` (`info.ushay`, particionamiento, `zip.info` y `proceso.xml`).
- Algoritmo de cifrado `Rijndael-128 / AES-128-CBC` de presupuestos de Subasta Inversa.
- Cálculo de la huella `SHA-512` `TMEP_CONTRATACIONES.INTEGRIDAD`.
- Endpoints SOAP y SFTP del SERCOP.

---

## Desinstalación

```bash
./uninstall.sh
```
*(Elimina el servicio, contenedor y accesos directos conservando intactos sus datos y respaldos en `~/.local/share/mfc-entidades/`).*

---

## Licencia

Distribuido bajo la licencia **MIT** — ver [LICENSE](LICENSE). Este proyecto es una herramienta independiente de interoperabilidad creada para la comunidad ecuatoriana de software libre y no tiene afiliación oficial con el SERCOP.
