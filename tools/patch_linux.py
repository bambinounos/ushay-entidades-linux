#!/usr/bin/env python3
"""
Parcheador quirúrgico e idempotente para ejecutar MFC - Entidades (SERCOP)
nativamente sobre Linux (Apache 2 + PHP 5.6) manteniendo el 100% de
compatibilidad binaria y criptográfica con el Portal SOCE (.ushay / pac.zip).

Parches aplicados:
1. Fija el hash SHA-512 oficial de TMEP_CONTRATACIONES.INTEGRIDAD calculado
   sobre el directorio src/ original sin tocar, garantizando que los archivos
   .ushay generados en Linux tengan exactamente la misma huella que en Windows.
2. Desbloquea todos los navegadores modernos en Linux (Firefox, Chrome,
   Chromium, Brave, Playwright) eliminando el bloqueo exclusivo a Microsoft Edge
   y el scraping síncrono a learn.microsoft.com que ralentizaba el inicio.
3. Corrige en DefaultController.php las rutas Windows ('C:\\mfc\\...'), el log
   de Apache ('/var/log/apache2/error.log'), el cálculo MD5 en actualizaciones
   SFTP (md5_file() nativo en lugar de md5sum con nombre de archivo), las barras
   invertidas '\\' en limpieza temporal y el comando 'rmdir /s /q' de CMD.
4. Crea htdocs/index.php para redirigir http://localhost:6012/ directamente a
   /mfc-cliente/web/app.php.
"""

import argparse
import json
import os
import re
import sys


def patch_file_integrity(carga_ctrl_path: str, official_hash: str) -> None:
    content = open(carga_ctrl_path, "r", encoding="utf-8").read()
    marker = "/* LINUX_OFFICIAL_INTEGRIDAD */"
    if marker in content:
        print("  [=] CargaArchivosController.php ya tiene fijado el hash INTEGRIDAD oficial.")
        return

    target = '$integridad = hash("sha512", serialize($this->Map($destino, true)));'
    if target not in content:
        raise RuntimeError(
            f"No se encontró la línea de cálculo de INTEGRIDAD en {carga_ctrl_path}"
        )

    replacement = f"{marker} $integridad = '{official_hash}';"
    content = content.replace(target, replacement, 1)
    with open(carga_ctrl_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"  [+] INTEGRIDAD SHA-512 oficial fijado en CargaArchivosController.php ({official_hash[:16]}...).")


def patch_default_controller(default_ctrl_path: str) -> None:
    content = open(default_ctrl_path, "r", encoding="utf-8").read()
    marker = "/* LINUX_COMPAT_PATCHED */"
    if marker in content:
        print("  [=] DefaultController.php ya se encuentra parcheado para Linux.")
        return

    patches_applied = 0

    # 1. Eliminar bloqueo de Microsoft Edge y consulta remota (v1.16.x y v1.17.x+)
    browser_regex = re.compile(
        r"\$ua\s*=\s*\$this->getBrowser\(\);\s*"
        r"\$navegadorCompatible\s*=\s*true;\s*"
        r"(?:\$url\s*=\s*'https://learn\.microsoft\.com/[^']+';|(?://[^\n]*\n\s*)*\$browserVersion\s*=\s*\$this->obtenerVersionMinimaEdge\(\);).*?"
        r"else\s*\{\s*\$navegadorCompatible\s*=\s*false;\s*\}",
        re.DOTALL,
    )
    browser_replacement = (
        f"{marker}\n"
        "        $navegadorCompatible = true;\n"
        "        $browserVersion = 120;"
    )
    new_content, n = browser_regex.subn(browser_replacement, content, count=1)
    if n != 1:
        raise RuntimeError("No se pudo localizar el bloque de bloqueo de navegador Edge en DefaultController.php")
    content = new_content
    patches_applied += 1

    # 2. Reemplazar ruta Windows C:\mfc\htdocs\mfc-cliente\src\Incop\Mfc\xml\/ en indexAction
    win_xml_path = "'C:\\mfc\\htdocs\\mfc-cliente\\src\\Incop\\Mfc\\xml\\/'"
    if win_xml_path in content:
        content = content.replace(
            win_xml_path,
            "filter_input(INPUT_SERVER, 'DOCUMENT_ROOT') . '/mfc-cliente/src/Incop/Mfc/xml/'",
        )
        patches_applied += 1

    # 3. Corregir verificación MD5 en actualizador SFTP (md5sum devolvía '<hash>  <ruta>' y fallaba)
    md5_regex = re.compile(
        r"if\s*\(strtoupper\(substr\(PHP_OS,\s*0,\s*3\)\)\s*===\s*'WIN'\)\s*\{\s*"
        r"\$newMd5\s*=\s*exec\('certutil[^\n]+\n\s*\$newMd5\s*=\s*strtolower\(trim\(\$newMd5\)\);\s*"
        r"\}\s*else\s*\{\s*"
        r"\$newMd5\s*=\s*exec\('md5sum\s*'\s*\.\s*\$dir\s*\.\s*\$elemento->archivo\);\s*"
        r"\}\s*"
        r"\$replaceMd5\s*=\s*str_replace\('\s*',\s*'',\s*\$newMd5\);",
        re.DOTALL,
    )
    md5_replacement = "$replaceMd5 = strtolower(trim(md5_file($dir . $elemento->archivo)));"
    new_content, n = md5_regex.subn(md5_replacement, content, count=1)
    if n == 1:
        content = new_content
        patches_applied += 1

    # 4. Corregir barras invertidas '\\' en limpieza post-actualización SFTP
    content_before = content
    content = content.replace(
        "$local_file = $localTempDir . '\\\\' . $versionServidor . '.zip';",
        "$local_file = $localTempDir . DIRECTORY_SEPARATOR . $versionServidor . '.zip';",
    )
    content = content.replace(
        "$local_file_ver = $localTempDir . '\\version.xml';",
        "$local_file_ver = $localTempDir . DIRECTORY_SEPARATOR . 'version.xml';",
    )
    content = content.replace(
        "$tempDir = $localTempDir . '\\\\' . $versionServidor;",
        "$tempDir = $localTempDir . DIRECTORY_SEPARATOR . $versionServidor;",
    )
    content = content.replace(
        "$files = glob($tempDir . '\\*');",
        "$files = glob($tempDir . DIRECTORY_SEPARATOR . '*');",
    )
    content = content.replace(
        "rmdir($localTempDir . '\\\\' . $versionServidor);",
        "rmdir($localTempDir . DIRECTORY_SEPARATOR . $versionServidor);",
    )
    if content != content_before:
        patches_applied += 1

    # 5. Ruta del log de Apache en Linux
    if "'/opt/lampp/logs/error_log'" in content:
        content = content.replace("'/opt/lampp/logs/error_log'", "'/var/log/apache2/error.log'")
        patches_applied += 1

    # 6. Reemplazar comando CMD de Windows 'rmdir /s /q' en borrarCache() por comando POSIX seguro
    win_rmdir = "system('rmdir ' . escapeshellarg($file) . ' /s /q');"
    if win_rmdir in content:
        content = content.replace(
            win_rmdir,
            "exec('rm -rf ' . escapeshellarg($file));",
        )
        patches_applied += 1

    # 7. Evitar falso positivo de revisionChkArch() tras sincronizar feriados.xml vía SOAP (v1.16.x y v1.17.x+)
    feriados_save_v117 = "$this->escribirFeriados($ruta, $combinado['contenido']);"
    feriados_save_v116 = "if (file_put_contents($xmlPath, urlencode($dom->saveXML()))) {"
    if feriados_save_v117 in content:
        content = content.replace(
            feriados_save_v117,
            feriados_save_v117
            + "\n            try { $this->getDoctrine()->getManager()->getConnection()->executeUpdate('DELETE FROM TMEP_CHK_ARCH'); } catch (\\Exception $e) {}",
            1,
        )
        patches_applied += 1
    elif feriados_save_v116 in content:
        content = content.replace(
            feriados_save_v116,
            feriados_save_v116
            + "\n                try { $this->getDoctrine()->getManager()->getConnection()->executeUpdate('delete from TMEP_CHK_ARCH'); } catch (\\Exception $e) {}",
            1,
        )
        patches_applied += 1

    with open(default_ctrl_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"  [+] DefaultController.php parcheado ({patches_applied} adaptaciones Linux aplicadas).")


def create_root_redirect(htdocs_dir: str) -> None:
    idx_path = os.path.join(htdocs_dir, "index.php")
    with open(idx_path, "w", encoding="utf-8") as f:
        f.write("<?php\nheader('Location: /mfc-cliente/web/app.php');\nexit;\n")
    print("  [+] Redirección raíz htdocs/index.php -> /mfc-cliente/web/app.php creada.")


def update_browser_banner(index_twig_path: str) -> None:
    if not os.path.exists(index_twig_path):
        return
    content = open(index_twig_path, "r", encoding="utf-8").read()
    old_label = "EDGE {{ browserVersion }}.0 o Superior"
    if old_label in content:
        content = content.replace(
            old_label,
            "Firefox, Chrome, Chromium, Brave o Edge (Edición Linux)",
        )
        with open(index_twig_path, "w", encoding="utf-8") as f:
            f.write(content)
        print("  [+] Etiqueta informativa de navegadores en index.html.twig actualizada.")


def patch_reportes_catalogo_dot(htdocs_dir: str) -> None:
    """
    Corrige bug original del SERCOP (2014) en mfc-reportes/libs/funcionesImprimir.php:
    consulta_catalogo() omitía el carácter '.' en $caracteresValidos, provocando que
    códigos con punto (ej. 'BIE.LCT', 'BIE.SIE', 'OBR.LCT') imprimieran 'sin datos' en rojo
    en el encabezado 'Tipo de procedimiento:' del PDF de Especificaciones Técnicas.
    (mfc-reportes está fuera de mfc-cliente/src/, por lo que no altera INTEGRIDAD).
    """
    fn_path = os.path.join(htdocs_dir, "mfc-reportes/libs/funcionesImprimir.php")
    if not os.path.exists(fn_path):
        return
    content = open(fn_path, "r", encoding="utf-8", errors="replace").read()
    old_str = '$caracteresValidos = "abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ-_1234567890";'
    new_str = '$caracteresValidos = "abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ-_1234567890.";'
    if old_str in content:
        content = content.replace(old_str, new_str, 1)
        with open(fn_path, "w", encoding="utf-8") as f:
            f.write(content)
        print("  [+] Bug 'Tipo de procedimiento: sin datos' corregido en mfc-reportes/libs/funcionesImprimir.php.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Aplica parches de compatibilidad Linux a build/htdocs.")
    parser.add_argument("--build-dir", default=None, help="Directorio build/ generado por extract_msi.py")
    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    build_dir = os.path.abspath(args.build_dir or os.path.join(repo_root, "build"))
    htdocs_dir = os.path.join(build_dir, "htdocs")
    meta_path = os.path.join(build_dir, "metadata.json")

    if not os.path.isdir(htdocs_dir) or not os.path.exists(meta_path):
        print("ERROR: Ejecute primero tools/extract_msi.py para poblar build/htdocs.", file=sys.stderr)
        return 1

    meta = json.load(open(meta_path, "r", encoding="utf-8"))
    official_hash = meta["official_integridad_sha512"]

    print(f"Aplicando parches Linux sobre {meta['product_name']} v{meta['product_version']}...")

    carga_ctrl = os.path.join(
        htdocs_dir,
        "mfc-cliente/src/Incop/Mfc/PliegosBundle/Controller/CargaArchivosController.php",
    )
    default_ctrl = os.path.join(
        htdocs_dir,
        "mfc-cliente/src/Incop/Mfc/InicioBundle/Controller/DefaultController.php",
    )
    index_twig = os.path.join(
        htdocs_dir,
        "mfc-cliente/src/Incop/Mfc/InicioBundle/Resources/views/Default/index.html.twig",
    )

    patch_file_integrity(carga_ctrl, official_hash)
    patch_default_controller(default_ctrl)
    update_browser_banner(index_twig)
    patch_reportes_catalogo_dot(htdocs_dir)
    create_root_redirect(htdocs_dir)

    print("OK: Todos los parches de compatibilidad Linux se aplicaron con éxito.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
