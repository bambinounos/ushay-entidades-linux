#!/usr/bin/env python3
"""
Publica el código, tag v1.0.0 y GitHub Release oficial (con paquete .tar.gz
adjunto) en https://github.com/bambinounos/ushay-entidades-linux una vez creado
el repositorio vacío en GitHub.
"""

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REPO_SLUG = os.environ.get("GITHUB_REPO", "bambinounos/ushay-entidades-linux")
TAG = os.environ.get("RELEASE_TAG", "v1.2.0")

RELEASE_NOTES = """## 🇪🇨 MFC / USHAY - Entidades para Linux (`v1.2.0` — Compatible con SERCOP `v1.17.0` x86_64 & ARM64)

Versión para la comunidad ecuatoriana que permite ejecutar de forma **100% nativa en Linux `x86_64` y `ARM64 / aarch64` (sin Wine ni máquinas virtuales)** el **Módulo Facilitador de la Contratación Pública — Entidades Contratantes (`v1.17.0`)** del SERCOP, manteniendo **100% de compatibilidad binaria y criptográfica** con el Portal **SOCE (`compraspublicas.gob.ec`)**.

### ✨ Lo más destacado
- **Doble motor de ejecución (`./install.sh`):**
  - **Modo Nativo Portable (`--mode native`, por defecto):** corre en espacio de usuario con `Bubblewrap + Apache 2.4 + PHP 5.6.40` sobre `OpenSSL 3` y `systemd --user` (`~15 MB` de RAM, **sin requerir Docker ni permisos `sudo`**).
  - **Modo Contenedor (`--mode docker`):** listo con `Dockerfile` (`debian:bookworm-slim` + Sury PHP 5.6) y `docker-compose.yml`.
- **Extractor MSI nativo (`tools/extract_msi.py`):** desempaqueta los `6.121` archivos del `setup_mfc_1.17.0_win8_11.zip` oficial en Linux usando Python 3 + `7z` (sin redistribuir binarios con copyright estatal).
- **100% de compatibilidad con el Portal SOCE:**
  - Preserva al bit la huella oficial `SHA-512` de `TMEP_CONTRATACIONES.INTEGRIDAD` (`38d369ba...`).
  - Cifrado `MCRYPT_RIJNDAEL_128` CBC intacto en presupuestos de Subasta Inversa Electrónica y formato `.ushay` / `pac.zip`.
  - Sincronización SOAP y SFTP verificada en vivo contra `compraspublicas.gob.ec` (descarga de PAC, siglas institucionales, versión vigente y feriados nacionales).
- **Sin bloqueo a Microsoft Edge + Fix de `TMEP_CHK_ARCH`:** funciona en Firefox, Chrome, Chromium, Brave, modo WebApp de escritorio y automatización con Playwright en `< 40 ms`, corrigiendo además el bloqueo de parametrización tras actualizar feriados.

### 🚀 Instalación rápida
1. Descargue `ushay-entidades-linux-v1.2.0.tar.gz` (o clone el repositorio) y coloque `setup_mfc_1.17.0_win8_11.zip` del SERCOP en la carpeta o en `~/Descargas`.
2. Ejecute:
   ```bash
   chmod +x install.sh
   ./install.sh
   ```
"""


def get_github_token() -> str:
    env_tok = os.environ.get("GITHUB_TOKEN")
    if env_tok:
        return env_tok
    p = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        check=True,
    )
    creds = dict(line.split("=", 1) for line in p.stdout.strip().splitlines() if "=" in line)
    tok = creds.get("password", "")
    if not tok:
        raise RuntimeError("No se encontró token de GitHub en git credential ni en GITHUB_TOKEN.")
    return tok


def main() -> int:
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    os.chdir(repo_root)

    print(f"[1/3] Subiendo rama 'main' y tag '{TAG}' a https://github.com/{REPO_SLUG}.git ...")
    subprocess.run(["git", "push", "-u", "origin", "main", "--tags"], check=True)

    token = get_github_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ushay-entidades-linux-release",
    }

    print(f"[2/3] Creando GitHub Release '{TAG}'...")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO_SLUG}/releases",
        data=json.dumps(
            {
                "tag_name": TAG,
                "target_commitish": "main",
                "name": f"{TAG} — MFC Entidades (SERCOP v1.17.0) Nativo en Linux x86_64/ARM64 & Docker",
                "body": RELEASE_NOTES,
                "draft": False,
                "prerelease": False,
            }
        ).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        print(f"ERROR GitHub API ({e.code}): {err}", file=sys.stderr)
        return 1

    print("  [+] Release publicado:", rel["html_url"])
    asset_name = f"ushay-entidades-linux-{TAG}.tar.gz"
    upload_url = rel["upload_url"].split("{")[0] + f"?name={asset_name}"

    print(f"[3/3] Generando y adjuntando paquete {asset_name}...")
    with tempfile.TemporaryDirectory() as td:
        tar_path = os.path.join(td, asset_name)
        subprocess.run(
            [
                "git",
                "archive",
                "--format=tar.gz",
                f"--prefix=ushay-entidades-linux-{TAG}/",
                "-o",
                tar_path,
                TAG,
            ],
            check=True,
        )
        tar_bytes = open(tar_path, "rb").read()
        ureq = urllib.request.Request(
            upload_url,
            data=tar_bytes,
            headers={**headers, "Content-Type": "application/gzip"},
            method="POST",
        )
        with urllib.request.urlopen(ureq, timeout=60) as uresp:
            asset = json.loads(uresp.read().decode("utf-8"))
            print(f"  [+] Asset subido: {asset['browser_download_url']} ({asset['size']} bytes)")

    print("OK: Publicación de código, documentación y Release en GitHub completada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
