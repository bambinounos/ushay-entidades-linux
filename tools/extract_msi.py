#!/usr/bin/env python3
"""
Extractor nativo en Linux para el instalador MSI del Módulo Facilitador de la
Contratación Pública - Entidades (SERCOP Ecuador).

No requiere Wine ni msitools: decodifica directamente las tablas binarias del
archivo Compound MSI (!_StringPool, !_StringData, !_Columns, !Directory,
!Component, !File, !Property) extraídas con 7-Zip, reconstruye el 100% del
árbol instalado y calcula el hash SHA-512 oficial de INTEGRIDAD antes de
aplicar cualquier parche para Linux.
"""

import argparse
import glob
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile


def find_installer(repo_root: str, explicit_path: str = None) -> str:
    if explicit_path:
        if not os.path.exists(explicit_path):
            raise FileNotFoundError(f"No existe el archivo especificado: {explicit_path}")
        return os.path.abspath(explicit_path)

    search_dirs = [
        repo_root,
        os.path.expanduser("~/Descargas"),
        os.path.expanduser("~/Downloads"),
    ]
    patterns = ["setup_mfc_*_win*.zip", "setup_mfc_*.zip", "setup_mfc_*.msi"]
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        for pat in patterns:
            matches = sorted(glob.glob(os.path.join(d, pat)), reverse=True)
            if matches:
                return os.path.abspath(matches[0])

    raise FileNotFoundError(
        "No se encontró setup_mfc_*.zip ni setup_mfc_*.msi.\n"
        "Coloque el archivo ZIP oficial del SERCOP en la raíz de este repositorio "
        "o páselo con --input /ruta/a/setup_mfc_1.16.0_win8_11.zip"
    )


def parse_string_pool(msi_dir: str) -> dict:
    pool_path = os.path.join(msi_dir, "!_StringPool")
    data_path = os.path.join(msi_dir, "!_StringData")
    pool = open(pool_path, "rb").read()
    data = open(data_path, "rb").read()

    cp, flags = struct.unpack("<HH", pool[:4])
    long_refs = bool(flags & 0x8000)
    if long_refs:
        raise RuntimeError("MSI con referencias de string de 3 bytes no soportado en este parser.")

    encoding = f"cp{cp}" if cp and cp != 65001 else "utf-8"
    try:
        b"test".decode(encoding)
    except LookupError:
        encoding = "cp1252"

    strings = {0: ""}
    pos = 4
    idx = 1
    dpos = 0
    while pos < len(pool):
        length, refcnt = struct.unpack("<HH", pool[pos : pos + 4])
        pos += 4
        if length == 0 and refcnt == 0:
            strings[idx] = ""
            idx += 1
            continue
        if length == 0 and refcnt > 0:
            high_len = refcnt
            low_len, _ = struct.unpack("<HH", pool[pos : pos + 4])
            pos += 4
            real_len = (high_len << 16) | low_len
        else:
            real_len = length
        raw = data[dpos : dpos + real_len]
        dpos += real_len
        strings[idx] = raw.decode(encoding, errors="replace")
        idx += 1

    if dpos != len(data):
        raise RuntimeError(f"Desfase al leer !_StringData: leídos {dpos} de {len(data)} bytes")
    return strings


def parse_schema(msi_dir: str, strings: dict) -> dict:
    col_raw = open(os.path.join(msi_dir, "!_Columns"), "rb").read()
    nrows = len(col_raw) // 8
    c_table = struct.unpack(f"<{nrows}H", col_raw[0 : 2 * nrows])
    c_num = struct.unpack(f"<{nrows}H", col_raw[2 * nrows : 4 * nrows])
    c_name = struct.unpack(f"<{nrows}H", col_raw[4 * nrows : 6 * nrows])
    c_type = struct.unpack(f"<{nrows}H", col_raw[6 * nrows : 8 * nrows])

    schema = {}
    for i in range(nrows):
        t = strings[c_table[i]]
        num = c_num[i] & 0x7FFF
        name = strings[c_name[i]]
        tp = c_type[i]
        schema.setdefault(t, []).append((num, name, tp))
    for t in schema:
        schema[t].sort(key=lambda x: x[0])
    return schema


def read_msi_table(msi_dir: str, schema: dict, strings: dict, tname: str) -> list:
    fpath = os.path.join(msi_dir, f"!{tname}")
    if not os.path.exists(fpath) or tname not in schema:
        return []
    raw = open(fpath, "rb").read()
    cols = schema[tname]
    row_width = 0
    col_specs = []
    for _, name, tp in cols:
        is_str = bool(tp & 0x0800)
        is_bin = (tp & 0x0FFF) == 0x0900
        if is_str or is_bin:
            w = 2
            kind = "str"
        else:
            sz = tp & 0xFF
            w = 4 if sz == 4 else 2
            kind = f"int{w}"
        col_specs.append((name, w, kind))
        row_width += w

    rcount = len(raw) // row_width
    if len(raw) % row_width != 0:
        raise RuntimeError(f"Tabla MSI {tname} corrupta: {len(raw)} % {row_width} != 0")

    offset = 0
    col_vals = {}
    for name, w, kind in col_specs:
        chunk = raw[offset : offset + w * rcount]
        offset += w * rcount
        if kind == "str":
            ids = struct.unpack(f"<{rcount}H", chunk)
            col_vals[name] = [strings.get(x, "") for x in ids]
        elif kind == "int2":
            vals = struct.unpack(f"<{rcount}H", chunk)
            col_vals[name] = [
                None if v == 0 else (v ^ 0x8000) if v >= 0x8000 else (v - 0x8000)
                for v in vals
            ]
        elif kind == "int4":
            vals = struct.unpack(f"<{rcount}I", chunk)
            col_vals[name] = [
                None
                if v == 0
                else (v ^ 0x80000000)
                if v >= 0x80000000
                else (v - 0x80000000)
                for v in vals
            ]

    return [{name: col_vals[name][r] for name, _, _ in col_specs} for r in range(rcount)]


def php_map(path: str, recursive: bool = True) -> list:
    """Replica exacta de MfcControlador::Map() + scandir() (orden ASCII)."""
    res = []
    entries = sorted(
        [e for e in os.listdir(path) if e not in (".", "..")],
        key=lambda s: s.encode("utf-8"),
    )
    for e in entries:
        full = os.path.join(path, e)
        if os.path.isdir(full):
            val = php_map(full, recursive) if recursive else 0
            res.append((e, val))
        elif os.path.isfile(full):
            res.append((e, os.path.getsize(full)))
    return res


def php_serialize(val) -> bytes:
    """Replica byte a byte el serialize() de PHP sobre el array devuelto por Map()."""
    if isinstance(val, int):
        return f"i:{val};".encode("utf-8")
    if isinstance(val, str):
        b = val.encode("utf-8")
        return f's:{len(b)}:"'.encode("utf-8") + b + b'";'
    if isinstance(val, list):
        out = [f"a:{len(val)}:{{".encode("utf-8")]
        for k, v in val:
            if isinstance(k, str) and k.isdigit() and (k == "0" or not k.startswith("0")):
                out.append(f"i:{int(k)};".encode("utf-8"))
            else:
                out.append(php_serialize(k))
            out.append(php_serialize(v))
        out.append(b"}")
        return b"".join(out)
    raise TypeError(f"Tipo no soportado en php_serialize: {type(val)}")


def compute_official_integridad(src_dir: str) -> str:
    serialized = php_serialize(php_map(src_dir, recursive=True))
    return hashlib.sha512(serialized).hexdigest()


def extract_icon(source_dir: str, out_png: str) -> None:
    ico_candidates = [
        os.path.join(source_dir, "mfc-inst.ico"),
        os.path.join(source_dir, "favicon.ico"),
    ]
    ico = next((p for p in ico_candidates if os.path.exists(p)), None)
    if not ico:
        return
    convert_bin = shutil.which("convert")
    if convert_bin:
        subprocess.run(
            [convert_bin, f"{ico}[0]", "-resize", "256x256", out_png],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if not os.path.exists(out_png):
        shutil.copy2(ico, out_png)


def main() -> int:
    parser = argparse.ArgumentParser(description="Extrae el MSI oficial de MFC-Entidades en Linux.")
    parser.add_argument("--input", help="Ruta al archivo setup_mfc_*.zip o *.msi")
    parser.add_argument("--output", default=None, help="Directorio build/ de salida")
    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    build_dir = os.path.abspath(args.output or os.path.join(repo_root, "build"))

    if not shutil.which("7z"):
        print("ERROR: Se requiere '7z' (p7zip-full / 7zip). Instale con: sudo apt install 7zip", file=sys.stderr)
        return 1

    installer_path = find_installer(repo_root, args.input)
    print(f"[1/5] Paquete oficial detectado: {installer_path}")

    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    os.makedirs(build_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mfc_msi_") as tmpdir:
        if installer_path.lower().endswith(".zip"):
            print("[2/5] Descomprimiendo contenedor ZIP...")
            with zipfile.ZipFile(installer_path, "r") as zf:
                msi_members = [m for m in zf.namelist() if m.lower().endswith(".msi")]
                if not msi_members:
                    raise RuntimeError("El archivo ZIP no contiene ningún instalador .msi")
                zf.extract(msi_members[0], tmpdir)
                msi_path = os.path.join(tmpdir, msi_members[0])
        else:
            msi_path = installer_path

        msi_streams_dir = os.path.join(tmpdir, "msi_streams")
        payload_dir = os.path.join(tmpdir, "cab_payload")
        os.makedirs(msi_streams_dir, exist_ok=True)
        os.makedirs(payload_dir, exist_ok=True)

        print("[3/5] Extrayendo tablas MSI y gabinete disk1.cab con 7z...")
        subprocess.run(
            ["7z", "x", "-y", msi_path, f"-o{msi_streams_dir}"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        cab_path = os.path.join(msi_streams_dir, "disk1.cab")
        if not os.path.exists(cab_path):
            raise RuntimeError("No se encontró disk1.cab dentro del MSI.")
        subprocess.run(
            ["7z", "x", "-y", cab_path, f"-o{payload_dir}"],
            check=True,
            stdout=subprocess.DEVNULL,
        )

        print("[4/5] Reconstruyendo jerarquía exacta de directorios desde tablas MSI...")
        strings = parse_string_pool(msi_streams_dir)
        schema = parse_schema(msi_streams_dir, strings)
        props = {
            r["Property"]: r["Value"]
            for r in read_msi_table(msi_streams_dir, schema, strings, "Property")
        }
        dirs = {
            r["Directory"]: r
            for r in read_msi_table(msi_streams_dir, schema, strings, "Directory")
        }

        def resolve_dir(dkey: str) -> str:
            parts = []
            seen = set()
            cur = dkey
            while cur and cur not in seen and cur in dirs:
                seen.add(cur)
                row = dirs[cur]
                dd = row["DefaultDir"]
                target_part = dd.split(":")[-1]
                long_name = target_part.split("|")[-1]
                if long_name and long_name != ".":
                    parts.append(long_name)
                cur = row["Directory_Parent"]
            parts.reverse()
            return "/".join(parts)

        dir_paths = {k: resolve_dir(k) for k in dirs}
        comps = {
            r["Component"]: r
            for r in read_msi_table(msi_streams_dir, schema, strings, "Component")
        }
        files = read_msi_table(msi_streams_dir, schema, strings, "File")

        tree_root = os.path.join(tmpdir, "tree")
        placed = 0
        missing = []
        for f in files:
            fid = f["File"]
            comp = comps[f["Component_"]]
            rel_dir = dir_paths[comp["Directory_"]]
            real_name = f["FileName"].split("|")[-1]
            src = os.path.join(payload_dir, fid)
            dst_dir = os.path.join(tree_root, rel_dir)
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, real_name)
            if os.path.exists(src):
                shutil.move(src, dst)
                placed += 1
            else:
                missing.append((fid, dst))

        if missing:
            raise RuntimeError(f"Faltan {len(missing)} archivos al reconstruir el MSI: {missing[:5]}")

        source_dir = os.path.join(tree_root, "SourceDir")
        htdocs_src = os.path.join(source_dir, "htdocs")
        if not os.path.isdir(os.path.join(htdocs_src, "mfc-cliente")):
            raise RuntimeError("No se encontró htdocs/mfc-cliente en el árbol reconstruido.")

        print("[5/5] Calculando hash SHA-512 oficial de INTEGRIDAD y preparando build/htdocs...")
        mfc_src_dir = os.path.join(htdocs_src, "mfc-cliente", "src")
        integridad_sha512 = compute_official_integridad(mfc_src_dir)

        shutil.move(htdocs_src, os.path.join(build_dir, "htdocs"))
        extract_icon(source_dir, os.path.join(build_dir, "mfc-entidades.png"))

        meta = {
            "product_name": props.get("ProductName", "MFC - Entidades"),
            "product_version": props.get("ProductVersion", "unknown"),
            "manufacturer": props.get("Manufacturer", "SERCOP"),
            "files_extracted": placed,
            "official_integridad_sha512": integridad_sha512,
            "source_archive": os.path.basename(installer_path),
        }
        with open(os.path.join(build_dir, "metadata.json"), "w", encoding="utf-8") as mf:
            json.dump(meta, mf, indent=2, ensure_ascii=False)
        with open(os.path.join(build_dir, "integridad.sha512"), "w", encoding="utf-8") as hf:
            hf.write(integridad_sha512 + "\n")

    print(
        f"OK: {meta['product_name']} v{meta['product_version']} extraído "
        f"({placed}/{len(files)} archivos).\n"
        f"Hash INTEGRIDAD oficial (SHA-512): {integridad_sha512[:32]}...{integridad_sha512[-16:]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
