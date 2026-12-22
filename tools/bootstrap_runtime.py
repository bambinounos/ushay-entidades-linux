#!/usr/bin/env python3
"""
Constructor de Runtime Portable Linux (sin root, sin Docker, sin Wine) para
MFC - Entidades (SERCOP Ecuador).

Descarga por CDN (Fastly + Cloudflare) y verifica por SHA-256 los paquetes
oficiales .deb de Debian 12 (Bookworm) + Sury PHP (Apache 2.4 + mod_php5.6 +
las 22 extensiones requeridas sobre OpenSSL 3 / TLS moderno), ensamblando un
rootfs ligero y autónomo ejecutable en espacio de usuario mediante Bubblewrap.
"""

import argparse
import concurrent.futures
import gzip
import hashlib
import lzma
import os
import platform
import re
import shutil
import subprocess
import sys

ARCH_MAP = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
}


def detect_deb_arch() -> str:
    machine = platform.machine().lower()
    if machine not in ARCH_MAP:
        raise RuntimeError(
            f"Arquitectura '{machine}' no soportada por el runtime nativo Debian Bookworm + Sury PHP 5.6."
        )
    return ARCH_MAP[machine]


DEB_ARCH = detect_deb_arch()

REPOS = [
    ("https://deb.debian.org/debian", f"dists/bookworm/main/binary-{DEB_ARCH}/Packages.xz"),
    ("https://deb.debian.org/debian", f"dists/bookworm-updates/main/binary-{DEB_ARCH}/Packages.xz"),
    ("https://deb.debian.org/debian-security", f"dists/bookworm-security/main/binary-{DEB_ARCH}/Packages.xz"),
    ("https://packages.sury.org/php", f"dists/bookworm/main/binary-{DEB_ARCH}/Packages.gz"),
]

ROOT_PACKAGES = [
    "libc6",
    "libgcc-s1",
    "libstdc++6",
    "dash",
    "coreutils",
    "ca-certificates",
    "openssl",
    "media-types",
    "sqlite3",
    "apache2-bin",
    "libapache2-mod-php5.6",
    "php5.6-cli",
    "php5.6-common",
    "php5.6-bz2",
    "php5.6-curl",
    "php5.6-gd",
    "php5.6-intl",
    "php5.6-mbstring",
    "php5.6-mcrypt",
    "php5.6-mysql",
    "php5.6-soap",
    "php5.6-sqlite3",
    "php5.6-ssh2",
    "php5.6-xml",
    "php5.6-xmlrpc",
    "php5.6-xsl",
    "php5.6-zip",
]

SKIP_PACKAGES = {
    "debconf",
    "debconf-2.0",
    "ucf",
    "init-system-helpers",
    "lsb-base",
    "sysvinit-utils",
    "systemd",
    "systemd-sysv",
    "perl",
    "perl-base",
    "dpkg",
    "adduser",
    "passwd",
    "procps",
    "psmisc",
    "apache2-data",
    "apache2-utils",
    "php-common",
    "sed",
    "grep",
    "mawk",
    "gawk",
    "awk",
    "tar",
    "gzip",
    "bzip2",
    "xz-utils",
    "sensible-utils",
    "debianutils",
}


def curl_download(url: str, dest: str) -> None:
    tmp = dest + ".part"
    cmd = [
        "curl",
        "-4",
        "-fsSL",
        "--connect-timeout",
        "10",
        "--retry",
        "3",
        "-o",
        tmp,
        url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        # Fallback sin forzar IPv4 por si la red es IPv6 pura
        cmd_any = ["curl", "-fsSL", "--connect-timeout", "10", "--retry", "2", "-o", tmp, url]
        res2 = subprocess.run(cmd_any, capture_output=True, text=True)
        if res2.returncode != 0:
            raise RuntimeError(f"Error al descargar {url}: {res2.stderr.strip()}")
    os.replace(tmp, dest)


def open_compressed_text(path: str):
    if path.endswith(".xz"):
        return lzma.open(path, "rt", encoding="utf-8", errors="replace")
    return gzip.open(path, "rt", encoding="utf-8", errors="replace")


def load_package_index(cache_dir: str):
    os.makedirs(cache_dir, exist_ok=True)
    packages = {}
    provides = {}

    def dl_index(item):
        base_url, rel = item
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", base_url + "_" + rel)
        local_idx = os.path.join(cache_dir, slug)
        if not os.path.exists(local_idx):
            curl_download(f"{base_url}/{rel}", local_idx)
        return base_url, local_idx

    print("[1/5] Descargando índices CDN (Debian Bookworm + Sury PHP 5.6)...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        fetched = list(ex.map(dl_index, REPOS))

    for base_url, local_idx in fetched:
        with open_compressed_text(local_idx) as f:
            cur = {}
            last_key = None
            for line in f:
                line_r = line.rstrip("\n")
                if not line_r:
                    if "Package" in cur:
                        pkg_name = cur["Package"]
                        cur["_base_url"] = base_url
                        packages[pkg_name] = cur
                        if "Provides" in cur:
                            for prov in cur["Provides"].split(","):
                                pname = prov.strip().split()[0].split(":")[0]
                                if pname:
                                    provides.setdefault(pname, []).append(pkg_name)
                    cur = {}
                    last_key = None
                elif line_r[0] in (" ", "\t") and last_key:
                    cur[last_key] += " " + line_r.strip()
                elif ":" in line_r:
                    k, v = line_r.split(":", 1)
                    cur[k.strip()] = v.strip()
                    last_key = k.strip()
            if "Package" in cur:
                pkg_name = cur["Package"]
                cur["_base_url"] = base_url
                packages[pkg_name] = cur

    return packages, provides


def resolve_dependencies(packages: dict, provides: dict, roots: list) -> list:
    resolved = {}
    queue = list(roots)

    while queue:
        pkg = queue.pop(0).split(":")[0]
        if pkg in resolved or pkg in SKIP_PACKAGES:
            continue
        if pkg not in packages:
            if pkg in provides:
                cand = provides[pkg][0]
                if cand not in resolved and cand not in SKIP_PACKAGES:
                    queue.append(cand)
                continue
            raise RuntimeError(f"No se pudo resolver el paquete '{pkg}' en los índices.")

        meta = packages[pkg]
        resolved[pkg] = meta

        dep_fields = []
        if "Pre-Depends" in meta:
            dep_fields.append(meta["Pre-Depends"])
        if "Depends" in meta:
            dep_fields.append(meta["Depends"])

        for df in dep_fields:
            for group in df.split(","):
                group = group.strip()
                if not group:
                    continue
                alts = [a.strip().split()[0].split(":")[0] for a in group.split("|")]
                if any(a in SKIP_PACKAGES or a in resolved for a in alts):
                    continue
                chosen = None
                for a in alts:
                    if a in packages:
                        chosen = a
                        break
                    if a in provides:
                        chosen = provides[a][0]
                        break
                if chosen and chosen not in resolved and chosen not in SKIP_PACKAGES:
                    queue.append(chosen)

    return list(resolved.values())


def download_and_verify_debs(pkg_list: list, debs_dir: str) -> list:
    os.makedirs(debs_dir, exist_ok=True)
    print(f"[2/5] Descargando y verificando SHA-256 de {len(pkg_list)} paquetes .deb...")

    def dl_one(meta):
        fname = os.path.basename(meta["Filename"])
        dest = os.path.join(debs_dir, fname)
        expected_sha = meta["SHA256"].lower()
        if os.path.exists(dest):
            h = hashlib.sha256(open(dest, "rb").read()).hexdigest().lower()
            if h == expected_sha:
                return dest
        url = f"{meta['_base_url']}/{meta['Filename']}"
        curl_download(url, dest)
        actual_sha = hashlib.sha256(open(dest, "rb").read()).hexdigest().lower()
        if actual_sha != expected_sha:
            os.unlink(dest)
            raise RuntimeError(
                f"Fallo de integridad SHA-256 en {fname}: esperado {expected_sha}, recibido {actual_sha}"
            )
        return dest

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        deb_paths = list(ex.map(dl_one, pkg_list))
    return deb_paths


def extract_rootfs(deb_paths: list, rootfs_dir: str) -> None:
    print(f"[3/5] Ensamblando rootfs portable en {rootfs_dir}...")
    if os.path.exists(rootfs_dir):
        shutil.rmtree(rootfs_dir)
    os.makedirs(rootfs_dir, exist_ok=True)

    for d in ("usr/bin", "usr/sbin", "usr/lib", "usr/lib64", "etc", "var", "tmp", "run", "proc", "dev"):
        os.makedirs(os.path.join(rootfs_dir, d), exist_ok=True)
    for link_name, target in (
        ("bin", "usr/bin"),
        ("sbin", "usr/sbin"),
        ("lib", "usr/lib"),
        ("lib64", "usr/lib64"),
    ):
        lp = os.path.join(rootfs_dir, link_name)
        if not os.path.exists(lp):
            os.symlink(target, lp)

    for deb in deb_paths:
        subprocess.run(["dpkg-deb", "-x", deb, rootfs_dir], check=True)

    # Garantizar usrmerge intacto si dpkg-deb reemplazó algún symlink raíz por directorio
    for link_name, target in (
        ("bin", "usr/bin"),
        ("sbin", "usr/sbin"),
        ("lib", "usr/lib"),
        ("lib64", "usr/lib64"),
    ):
        lp = os.path.join(rootfs_dir, link_name)
        tp = os.path.join(rootfs_dir, target)
        if os.path.exists(lp) and not os.path.islink(lp):
            os.makedirs(tp, exist_ok=True)
            for item in os.listdir(lp):
                shutil.copytree(
                    os.path.join(lp, item),
                    os.path.join(tp, item),
                    symlinks=True,
                    dirs_exist_ok=True,
                ) if os.path.isdir(os.path.join(lp, item)) and not os.path.islink(os.path.join(lp, item)) else shutil.move(
                    os.path.join(lp, item),
                    os.path.join(tp, item),
                )
            shutil.rmtree(lp)
            os.symlink(target, lp)

    sh_path = os.path.join(rootfs_dir, "usr/bin/sh")
    if not os.path.exists(sh_path) and os.path.exists(os.path.join(rootfs_dir, "usr/bin/dash")):
        os.symlink("dash", sh_path)


def configure_php_and_apache(rootfs_dir: str, repo_root: str) -> None:
    print("[4/5] Configurando módulos PHP 5.6 (phpenmod) y servidor Apache 2.4 sin privilegios...")
    mods_avail = os.path.join(rootfs_dir, "etc/php/5.6/mods-available")
    os.makedirs(mods_avail, exist_ok=True)

    # En los paquetes Sury .deb sin postinst (ucf), las plantillas .ini vienen en /usr/share/php5.6-*/*/*.ini
    usr_share = os.path.join(rootfs_dir, "usr/share")
    for dp, _, fns in os.walk(usr_share):
        if "/php5.6-" not in dp:
            continue
        for fn in fns:
            if fn.endswith(".ini"):
                dst_ini = os.path.join(mods_avail, fn)
                if not os.path.exists(dst_ini):
                    shutil.copy2(os.path.join(dp, fn), dst_ini)

    php_ini_prod = os.path.join(rootfs_dir, "usr/lib/php/5.6/php.ini-production")
    for sapi in ("cli", "apache2"):
        sapi_dir = os.path.join(rootfs_dir, f"etc/php/5.6/{sapi}")
        conf_d = os.path.join(sapi_dir, "conf.d")
        os.makedirs(conf_d, exist_ok=True)
        if os.path.exists(php_ini_prod) and not os.path.exists(os.path.join(sapi_dir, "php.ini")):
            shutil.copy2(php_ini_prod, os.path.join(sapi_dir, "php.ini"))

        for ini_name in sorted(os.listdir(mods_avail)):
            if not ini_name.endswith(".ini"):
                continue
            ini_path = os.path.join(mods_avail, ini_name)
            txt = open(ini_path, "r", encoding="utf-8", errors="replace").read()
            m = re.search(r";\s*priority=(\d+)", txt)
            prio = m.group(1) if m else "20"
            link_path = os.path.join(conf_d, f"{prio}-{ini_name}")
            if not os.path.lexists(link_path):
                os.symlink(f"../../mods-available/{ini_name}", link_path)

        shutil.copy2(
            os.path.join(repo_root, "docker/php-mfc.ini"),
            os.path.join(conf_d, "99-mfc.ini"),
        )

    mime_path = os.path.join(rootfs_dir, "etc/mime.types")
    if not os.path.exists(mime_path) and os.path.exists("/etc/mime.types"):
        shutil.copy2("/etc/mime.types", mime_path)

    apache_dir = os.path.join(rootfs_dir, "etc/apache2")
    os.makedirs(apache_dir, exist_ok=True)

    httpd_conf = """ServerRoot "/etc/apache2"
ServerName 127.0.0.1
PidFile "/run/apache2/httpd.pid"
Mutex file:/run/apache2 default
Timeout 300
KeepAlive On
MaxKeepAliveRequests 100
KeepAliveTimeout 5
HostnameLookups Off

LoadModule mpm_prefork_module /usr/lib/apache2/modules/mod_mpm_prefork.so
StartServers 2
MinSpareServers 2
MaxSpareServers 5
MaxRequestWorkers 30
MaxConnectionsPerChild 0

LoadModule authn_core_module /usr/lib/apache2/modules/mod_authn_core.so
LoadModule authn_file_module /usr/lib/apache2/modules/mod_authn_file.so
LoadModule authz_core_module /usr/lib/apache2/modules/mod_authz_core.so
LoadModule authz_host_module /usr/lib/apache2/modules/mod_authz_host.so
LoadModule authz_user_module /usr/lib/apache2/modules/mod_authz_user.so
LoadModule access_compat_module /usr/lib/apache2/modules/mod_access_compat.so
LoadModule filter_module /usr/lib/apache2/modules/mod_filter.so
LoadModule mime_module /usr/lib/apache2/modules/mod_mime.so
LoadModule env_module /usr/lib/apache2/modules/mod_env.so
LoadModule headers_module /usr/lib/apache2/modules/mod_headers.so
LoadModule setenvif_module /usr/lib/apache2/modules/mod_setenvif.so
LoadModule dir_module /usr/lib/apache2/modules/mod_dir.so
LoadModule alias_module /usr/lib/apache2/modules/mod_alias.so
LoadModule rewrite_module /usr/lib/apache2/modules/mod_rewrite.so
LoadModule php5_module /usr/lib/apache2/modules/libphp5.6.so

TypesConfig /etc/mime.types
AddType application/x-compress .Z
AddType application/x-gzip .gz .tgz
AddType application/x-httpd-php .php

Listen 127.0.0.1:${MFC_PORT}

<Directory />
    Options FollowSymLinks
    AllowOverride None
    Require all denied
</Directory>

DocumentRoot "/var/www/htdocs"
<Directory "/var/www/htdocs">
    Options Indexes FollowSymLinks
    AllowOverride All
    Require all granted
    DirectoryIndex index.php index.html
</Directory>

<FilesMatch "^\\.ht">
    Require all denied
</FilesMatch>

ErrorLog "/var/log/apache2/error.log"
LogLevel warn
LogFormat "%h %l %u %t \\"%r\\" %>s %O" common
CustomLog "/var/log/apache2/access.log" common
"""
    with open(os.path.join(apache_dir, "mfc-httpd.conf"), "w", encoding="utf-8") as f:
        f.write(httpd_conf)


def verify_runtime(rootfs_dir: str) -> None:
    print("[5/5] Verificando las 22 extensiones PHP 5.6 y sintaxis de Apache 2.4 con bwrap...")
    os.makedirs(os.path.join(rootfs_dir, "run/apache2"), exist_ok=True)
    os.makedirs(os.path.join(rootfs_dir, "var/log/apache2"), exist_ok=True)
    os.makedirs(os.path.join(rootfs_dir, "var/www/htdocs"), exist_ok=True)

    php_check = (
        '$req = array("bz2","curl","dom","exif","ftp","gd","gettext","iconv","json",'
        '"mbstring","mcrypt","openssl","pdo_sqlite","SimpleXML","soap","sockets",'
        '"sqlite3","ssh2","xml","xmlrpc","xsl","zip"); '
        '$missing = array(); '
        'foreach ($req as $e) { if (!extension_loaded($e)) $missing[] = $e; } '
        'if ($missing) { fwrite(STDERR, "MISSING: " . implode(",", $missing) . "\\n"); exit(1); } '
        'echo "PHP " . PHP_VERSION . " (" . count($req) . "/22 extensiones OK)\\n";'
    )

    bwrap_base = [
        "bwrap",
        "--bind", rootfs_dir, "/",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
        "--ro-bind-try", "/etc/ssl/certs", "/etc/ssl/certs",
        "--setenv", "PATH", "/usr/sbin:/usr/bin:/sbin:/bin",
        "--setenv", "MFC_PORT", "6012",
    ]

    res_php = subprocess.run(
        bwrap_base + ["/usr/bin/php5.6", "-r", php_check],
        capture_output=True,
        text=True,
    )
    if res_php.returncode != 0:
        raise RuntimeError(f"Fallo verificación PHP 5.6:\n{res_php.stdout}\n{res_php.stderr}")
    print("  [+]", res_php.stdout.strip())

    res_apache = subprocess.run(
        bwrap_base + ["/usr/sbin/apache2", "-f", "/etc/apache2/mfc-httpd.conf", "-t"],
        capture_output=True,
        text=True,
    )
    if res_apache.returncode != 0:
        raise RuntimeError(f"Fallo verificación Apache 2.4:\n{res_apache.stdout}\n{res_php.stderr}\n{res_apache.stderr}")
    print("  [+] Apache 2.4:", (res_apache.stderr or res_apache.stdout).strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="Construye el runtime portable PHP 5.6 + Apache 2.4 para Linux.")
    parser.add_argument(
        "--runtime-dir",
        default=os.path.expanduser("~/.local/share/mfc-entidades/runtime"),
        help="Directorio donde instalar el runtime portable",
    )
    parser.add_argument("--force", action="store_true", help="Reconstruir aunque ya exista")
    args = parser.parse_args()

    for tool in ("bwrap", "dpkg-deb", "curl"):
        if not shutil.which(tool):
            print(f"ERROR: Falta '{tool}'. Instale bubblewrap, dpkg y curl.", file=sys.stderr)
            return 1

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    runtime_dir = os.path.abspath(args.runtime_dir)
    rootfs_dir = os.path.join(runtime_dir, "rootfs")
    cache_dir = os.path.join(runtime_dir, "cache")
    debs_dir = os.path.join(cache_dir, "debs")
    stamp_file = os.path.join(runtime_dir, ".ready_v1")

    if os.path.exists(stamp_file) and os.path.isdir(rootfs_dir) and not args.force:
        print(f"Runtime portable ya instalado y verificado en: {rootfs_dir}")
        return 0

    shutil.rmtree(cache_dir, ignore_errors=True)
    pkgs, provs = load_package_index(os.path.join(cache_dir, "lists"))
    resolved = resolve_dependencies(pkgs, provs, ROOT_PACKAGES)
    deb_paths = download_and_verify_debs(resolved, debs_dir)
    extract_rootfs(deb_paths, rootfs_dir)
    configure_php_and_apache(rootfs_dir, repo_root)
    verify_runtime(rootfs_dir)

    shutil.rmtree(cache_dir, ignore_errors=True)
    with open(stamp_file, "w", encoding="utf-8") as f:
        f.write("ok\n")

    print(f"OK: Runtime portable Linux listo en {rootfs_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
