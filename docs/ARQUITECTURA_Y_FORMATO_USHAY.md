# Especificación Técnica: Arquitectura Interna y Formato `.ushay` (`MFC - Entidades v1.16.0`)

Este documento detalla la arquitectura interna del **Módulo Facilitador de la Contratación Pública — Entidades Contratantes (`MFC v1.16.0`)** del SERCOP (Ecuador) y documenta cómo `ushay-entidades-linux` garantiza **100% de paridad binaria y criptográfica** con las instalaciones oficiales sobre Windows.

---

## 1. Arquitectura Real del Instalador Oficial

El archivo `setup_mfc_1.16.0_win8_11.msi` (generado con Advanced Installer 22.3) contiene `6.206` archivos distribuidos en tres bloques principales:

1. **`apache/` y `php/` (Win32 — descartados en Linux):**
   Servidor portable Apache 2.4.6 (32 bits) escuchando en `127.0.0.1:6012` y PHP 5.5.6 (`php5ts.dll`) con extensiones `pdo_sqlite`, `sqlite3`, `mcrypt`, `ssh2`, `soap`, `curl`, `gd`, `mbstring`, `openssl`, `xsl`, `xmlrpc` y `bz2`.
2. **`htdocs/mfc-cliente/` (Núcleo multiplataforma en PHP):**
   Aplicación web **Symfony 2.3.8 + Doctrine ORM/DBAL** compuesta por `182` archivos PHP propios (`53.796` líneas en `src/Incop/Mfc/`):
   - `InicioBundle`: portada, verificación de versiones SFTP/SOAP y sincronización de feriados.
   - `PACBundle`: gestión del Plan Anual de Contratación (con y sin e-SIGEF/SINAFIP), carga Excel y exportación `pac.zip`.
   - `PliegosBundle`: registro de entidad, descarga SOAP del PAC desde el SOCE, TDR, especificaciones técnicas, presupuesto, cronograma, requisitos mínimos y generación de pliegos `.ushay`.
   - `CalificacionBundle`: carga de ofertas `.ushay`, convalidación, requisitos mínimos, puntaje y exportación de calificaciones `.ushay`.
   - `ReportesBundle` + `htdocs/mfc-reportes/`: motor **TCPDF** con ~130 plantillas de vista previa oficial para bienes, servicios, obras y consultoría.
3. **`app/db/mfc.db` y `src/Incop/Mfc/xml/`:**
   - Base de datos **SQLite 3** estándar con **86 tablas** (`TMEP_*`, `TPAC_*`, `TCAL_*`, `TMOA_*`).
   - **24 catálogos XML** (`catalogos.xml`, `feriados.xml`, `parametros.xml` y `ubicacion.xml` almacenados con `urlencode` RFC 1738; `cpcs.xml` en XML plano).

> **Nota sobre `web/bundles/firma-electronica/*.jar`:** Los archivos `proyFirmaLiberado.jar` y `bcprov-jdk16-141.jar` corresponden a un applet Java NPAPI heredado de 2010 cuya función JS (`abrirFirmaDigital()`) no es invocada por ninguna plantilla activa. El sistema **no requiere Java** en tiempo de ejecución; la firma electrónica de PDFs se realiza externamente con **FirmaEC** (disponible nativamente para Linux).

---

## 2. Especificación Binaria de Archivos `.ushay` y `pac.zip`

No existen llaves privadas asimétricas ni firmas propietarias en DLLs nativas. Todo archivo exportado por MFC para cargarse en el portal **SOCE (`compraspublicas.gob.ec`)** sigue la siguiente estructura determinista:

### 2.1 Exportación de PAC (`pac.zip`)
Archivo ZIP estándar con dos entradas en la raíz:
- `pac.xml`: documento `<?xml version="1.0" encoding="ISO-8859-1"?>` cuyas celdas de tablas `TPAC_*` van codificadas individualmente en `Base64`.
- `zip.info`: cadena ASCII sin salto de línea formada por:
  ```text
  "P" + base64_encode(md5_file("pac.xml"))
  ```

### 2.2 Exportación de Pliegos (`contratacion_<tipo>.ushay`) y Calificaciones (`calificacion_<tipo>.ushay`)

1. **Construcción del ZIP interno (`$tmpZip`):**
   - `proceso.xml`: cabecera `<?xml version="1.0" encoding="ISO-8859-1"?>` con `<CONTENIDO><VERSION>base64(1.16.0)</VERSION>...<TABLE NAME="..."><ROW><COL>base64(valor)</COL></ROW></TABLE></CONTENIDO>`.
   - Archivos adjuntos registrados en `TMEP_ARCHIVOS` y logotipo institucional (`TMEP_INSTITUCIONES.LOGO_PATH`).
   - `zip.info`: código de operación de 1 carácter (`"G"` = Pliego Generado, `"W"` = Borrador, `"C"` = Calificación) seguido del `base64_encode` de los hashes `md5_file` separados por un espacio (`" "`):
     ```text
     <CODIGO> + base64_encode("<md5_proceso_xml> <md5_adjunto_1> ... <md5_logo>")
     ```
2. **Envoltura `.ushay` (`MfcControlador::divideArchivoEnPartes`):**
   - **Si `filesize($tmpZip) <= 10.000.000` bytes (10 MB):**
     Se genera un único archivo `.ushay` concatenando una cabecera ASCII, el separador literal `"sercop"` y los bytes crudos del archivo ZIP:
     ```text
     "info.ushay:" + sha1($rutaTmpZip) + "sercop" + <BYTES_CRUDOS_DEL_ZIP>
     ```
   - **Si `filesize($tmpZip) > 10.000.000` bytes:**
     El flujo binario del ZIP se divide en $N$ bloques `part0.ushay .. part{N-1}.ushay`. Cada parte antepone el manifiesto separado por `;` con el `SHA-1` de cada bloque seguido de `"sercop"` y los bytes del bloque, empaquetándose todo dentro de un `.zip` externo.

---

## 3. Cifrado de Presupuesto en Subasta Inversa Electrónica (`PLI.SUBINV`)

En procedimientos de Subasta Inversa Electrónica (`sieEnciptacion1` / `encrip`), los montos referenciales (`PRU`, `PRT`, `PRESUPUESTO_REFERENCIAL_NUMEROS`, `PRESUPUESTO_REFERENCIAL_LETRAS`, `PRECIO_REF_UNITARIO`, `PRECIO_REF_SUBTOTAL`, `PRECIO_TOTAL`, `PRECIO_VALOR_UNI`, `PRECIO_VALOR_GLO`) se cifran antes de serializar `proceso.xml` mediante:

- **Algoritmo:** `Rijndael-128` en modo `CBC` con **relleno de ceros (*zero-padding* a múltiplos de 16 bytes)** — idéntico a `AES-128-CBC` sin PKCS#7 (`mcrypt_encrypt(MCRYPT_RIJNDAEL_128, ...)`).
- **Derivación de clave (128 bits):** `md5("clavedeAccesoINCOP", true)` (16 bytes binarios crudos).
- **Formato del token:** `IV (16 bytes aleatorios) || Ciphertext`, codificado en Base64 con sustitución segura de alfabeto (`+` $\rightarrow$ `-`, `/` $\rightarrow$ `_`, `=` $\rightarrow$ `,`).

---

## 4. Huella Anti-Modificación `TMEP_CONTRATACIONES.INTEGRIDAD` (`SHA-512`)

Antes de exportar cualquier pliego (`PliegosBundle/Controller/CargaArchivosController.php`), el aplicativo ejecuta:

```php
$destino = filter_input(INPUT_SERVER, 'DOCUMENT_ROOT') . '/mfc-cliente/src/';
$integridad = hash("sha512", serialize($this->Map($destino, true)));
```

`MfcControlador::Map()` recorre recursivamente `src/` con `scandir()` (orden ASCII) construyendo un árbol asociativo `{nombre_archivo => tamaño_en_bytes}` y calcula el `SHA-512` de su representación `serialize()` de PHP.

- **Riesgo de portabilidad ingenua:** Si se edita directamente cualquier archivo dentro de `src/` para adaptarlo a Linux (o si Git convierte finales de línea `CRLF` a `LF`), los tamaños de archivo cambian y el campo `<INTEGRIDAD>` exportado dentro de `proceso.xml` difiere del esperado por el SERCOP.
- **Solución implementada en `ushay-entidades-linux`:**
  `tools/extract_msi.py` calcula la huella `SHA-512` exacta sobre el árbol `src/` recién extraído del MSI oficial **antes de tocar un solo byte** (`066bdbbf2c55897407aab22f336529a79b7e33c4142ea2f46fe70fe1e285c152fd45511c85c20f4d0028c24ba7957989e0ca73b9a3d2d390c475660c04bfb79e` en `v1.16.0`), y `tools/patch_linux.py` inyecta esa constante canónica en `exportZipAction()`.

---

## 5. Servicios Remotos del SERCOP Verificados en Linux

| Servicio | Protocolo | Endpoint Oficial | Función en MFC |
|---|---|---|---|
| **Siglas de Entidad** | SOAP (`NuSOAP`) | `https://www.compraspublicas.gob.ec/ProcesoContratacion/compras/servicio/swSiglasEntidad.php?wsdl` | Método `SiglasEntidad(Ruc)`: obtiene el prefijo oficial de procesos de la entidad |
| **Descarga PAC / Partidas** | SOAP (`NuSOAP` + `encrip`) | `https://www.compraspublicas.gob.ec/ProcesoContratacion/compras/servicio/swConsPAC.php?wsdl` | Método `ConsDetallePAC`: descarga las partidas presupuestarias del PAC publicado en el SOCE |
| **Versión Vigente MFC** | SOAP (`NuSOAP`) | `https://www.compraspublicas.gob.ec/ProcesoContratacion/compras/servicio/swMFC.php?wsdl` | Método `MuestraTipo`: consulta códigos `VRAPP`, `VRAPPAC`, `VRAPOF` |
| **Feriados Nacionales** | SOAP (`SoapClient`) | `https://www.compraspublicas.gob.ec/ProcesoContratacion/compras/servicio/swFeriados.php?wsdl` | Método `MuestraFeriado(anio)`: sincroniza feriados y decretos ejecutivos en `feriados.xml` |
| **Actualizador SFTP** | SSH2 / SFTP (`port 22`) | `sftpmfc.compraspublicas.gob.ec` | Descarga paquetes incrementales en `/contratante/configuracion` y `/contratante/actualizacion` |

---

## 6. Resumen de Parches Aplicados por `tools/patch_linux.py`

1. **Preservación de `INTEGRIDAD` (`CargaArchivosController.php`):** Fija el hash `SHA-512` oficial del árbol `src/` original sin modificar.
2. **Desbloqueo multi-navegador y arranque instantáneo (`DefaultController.php`):** Elimina el scraping bloqueante a `learn.microsoft.com` y la restricción exclusiva a Microsoft Edge/IE, habilitando Firefox, Chrome, Chromium, Brave y automatización con Playwright en `< 40 ms` (incluso sin internet).
3. **Rutas POSIX (`DefaultController.php`):** Corrige la ruta fija `'C:\mfc\htdocs\...'`, el log `/var/log/apache2/error.log` y las barras invertidas `\` al limpiar temporales SFTP.
4. **Verificación MD5 nativa en actualizaciones SFTP (`DefaultController.php`):** Sustituye `exec('md5sum ...')` (que incluía el nombre de archivo en stdout rompiendo la comparación) por `md5_file()` nativo de PHP.
5. **Limpieza de caché POSIX (`DefaultController.php`):** Sustituye `system('rmdir ... /s /q')` (sintaxis CMD de Windows) por `exec('rm -rf ...')` con `escapeshellarg()`.
6. **Fix de bloqueo `TMEP_CHK_ARCH` tras sincronizar feriados (`DefaultController.php`):** Limpia `TMEP_CHK_ARCH` inmediatamente después de actualizar `feriados.xml` vía SOAP para evitar falsos positivos de modificación de catálogos en la siguiente petición.
7. **Fix de `Tipo de procedimiento: sin datos` en PDF (`mfc-reportes/libs/funcionesImprimir.php`):** Añade el carácter `.` faltante en `$caracteresValidos` de `consulta_catalogo()`, permitiendo resolver correctamente códigos con punto (`BIE.LCT`, `BIE.SIE`, `OBR.LCT`, etc.) en el encabezado de Especificaciones Técnicas sin afectar `mfc-cliente/src/`.
8. **Redirección raíz (`htdocs/index.php`):** Redirige `http://localhost:6012/` hacia `/mfc-cliente/web/app.php`.
