#!/usr/bin/env python3
"""
Compilador Híbrido Ultrarrápido de Pliegos MFC - Entidades (SERCOP v1.17.0)
===========================================================================
Herramienta CLI nativa para Linux (compatible con agentes IA y automatización)
que convierte un expediente JSON estructurado en:
  1. Archivo oficial `contratacion_<tipo>.ushay` (100% compatible con Portal SOCE,
     huella SHA-512 INTEGRIDAD oficial de Windows v1.17.0, cifrado Rijndael-128
     en Subasta Inversa y manifiesto MD5 zip.info).
  2. Reportes PDF oficiales generados por el motor TCPDF interno de SERCOP
     (Pliego Condiciones Particulares, Especificaciones Técnicas / TDR y Partidas PAC).

Ventaja exclusiva en Linux:
  - Utiliza namespaces del kernel Linux (`bubblewrap` con `--ro-bind` y `/tmp` tmpfs,
    o contenedor efímero Docker si se instaló en modo `--mode docker`) para levantar
    un servidor Apache 2.4 + PHP 5.6 aislado en un puerto libre aleatorio.
  - Lee la Entidad Contratante y su PAC desde `mfc.db` en modo SOLO LECTURA (`?mode=ro`),
    permitiendo compilar múltiples pliegos en paralelo en ~5 segundos sin bloquear ni
    interferir jamás con la interfaz web activa en `http://localhost:6012`.
  - Desglose Atómico de Sub-Ítems (`TMEP_ESPE_TEC_DET`): soporta decenas o cientos de
    sub-ítems atómicos (`1.1`, `1.2`, `1.3`...) con sus 5 columnas oficiales
    (Atributo, Requisito, Condición, Cantidad y Unidad) y aplana automáticamente
    jerarquías por subsistema (`grupos_sub_items`) para que la Comisión Técnica
    pueda calificar `Cumple / No Cumple` fila por fila en USHAY Calificación.
"""

import argparse
import base64
import datetime
import hashlib
import html
import http.cookiejar
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile

TIPO_PLIEGO_MAP = {
    "BIE.SIE": ("BIE", "PLI.SUBINV", "Subasta Inversa"),
    "SER.SIE": ("SER", "PLI.SUBINV", "Subasta Inversa"),
    "FAR.SIE": ("BIE", "PLI.SUBINV", "Subasta Inversa"),
    "BIE.LCT": ("BIE", "PLI.LICBIESER", "Licitación de Bienes y Servicios"),
    "SER.LCT": ("SER", "PLI.LICBIESER", "Licitación de Bienes y Servicios"),
    "SEG.LCTS": ("SER", "PLI.LICBIESER", "Licitación de Bienes y Servicios"),
    "OBR.LCT": ("OBR", "PLI.LICOBR", "Licitación de Obras"),
    "CON.CP": ("CON", "PLI.CONCONPUB", "Consultoría Concurso Público"),
    "BIE.COT": ("BIE", "PLI.COTBIESER", "Cotización Bienes y Servicios"),
    "SER.COT": ("SER", "PLI.COTBIESER", "Cotización Bienes y Servicios"),
    "OBR.COT": ("OBR", "PLI.COTOBR", "Cotización de Obras"),
    "BIE.MEC": ("BIE", "PLI.MENBIESER", "Menor Cuantía Bienes y Servicios"),
    "SER.MEC": ("SER", "PLI.MENBIESER", "Menor Cuantía Bienes y Servicios"),
    "OBR.MEC": ("OBR", "PLI.MENOBR", "Menor Cuantía de Obras"),
    "CON.LIC": ("CON", "PLI.CONLISCOR", "Consultoría Lista Corta"),
    "CON.CD": ("CON", "PLI.CONCONDIR", "Consultoría Contratación Directa"),
}

FORMA_PAGO_NOMBRES = {
    "ANTI": "ANTICIPO",
    "PCES": "PAGO CONTRA ENTREGA",
    "PPPL": "PAGO POR PLANILLA",
    "P30D": "PAGO A 30 DÍAS",
    "P45D": "PAGO A 45 DÍAS",
    "ORTR": "OTRA",
}

INICIO_PLAZO_NOMBRES = {
    "1": "A PARTIR DEL DÍA SIGUIENTE A LA SUSCRIPCIÓN DEL CONTRATO",
    "2": "DESDE LA FECHA DE NOTIFICACIÓN QUE EL ANTICIPO SE ENCUENTRA DISPONIBLE",
    "3": "DESDE CUALQUIER OTRA CONDICIÓN DE ACUERDO A LA NATURALEZA DEL CONTRATO",
}

_CPCS_RAW_CACHE = {}


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def detect_engine(mfc_data_dir: str, requested_engine: str = "auto") -> str:
    if requested_engine in ("native", "docker"):
        return requested_engine
    engine_file = os.path.join(mfc_data_dir, ".engine")
    if os.path.isfile(engine_file):
        val = open(engine_file, "r", encoding="utf-8").read().strip()
        if val in ("native", "docker"):
            return val
    if os.path.isdir(os.path.join(mfc_data_dir, "runtime", "rootfs")):
        return "native"
    return "docker"


def load_feriados(xml_dir: str) -> set:
    fpath = os.path.join(xml_dir, "feriados.xml")
    holidays = set()
    if not os.path.exists(fpath):
        return holidays
    raw = urllib.parse.unquote_plus(open(fpath, "r", encoding="utf-8", errors="replace").read())
    root = ET.fromstring(raw)
    for node in root.findall(".//feriado/fecha"):
        val = (node.text or "").strip()
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                dt = datetime.datetime.strptime(val, fmt).date()
                holidays.add(dt)
                break
            except ValueError:
                pass
    return holidays


def next_business_day(start_date: datetime.date, days_to_add: int, holidays: set) -> datetime.date:
    cur = start_date
    if days_to_add == 0:
        while cur.weekday() >= 5 or cur in holidays:
            cur += datetime.timedelta(days=1)
        return cur
    added = 0
    while added < days_to_add:
        cur += datetime.timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays:
            added += 1
    return cur


def lookup_cpc_info(xml_dir: str, cpc9: str) -> dict:
    """Busca descripción CPC9, CPC5, descripción CPC5 y umbral VAE en cpcs.xml."""
    cpc9 = str(cpc9).strip().zfill(9)
    cpc5 = cpc9[:5]
    info = {
        "cpc9": cpc9,
        "cpc9_desc": f"BIEN/SERVICIO CPC {cpc9}",
        "cpc5": cpc5,
        "cpc5_desc": f"LOTE CPC {cpc5}",
        "umbral_vae": "0.00",
    }
    cpcs_path = os.path.join(xml_dir, "cpcs.xml")
    if not os.path.exists(cpcs_path):
        return info

    if cpcs_path not in _CPCS_RAW_CACHE:
        _CPCS_RAW_CACHE[cpcs_path] = open(cpcs_path, "r", encoding="utf-8", errors="replace").read()
    raw = _CPCS_RAW_CACHE[cpcs_path]

    m9 = re.search(
        rf"<codigo>{re.escape(cpc9)}</codigo>\s*<(?:nombre|descripcion)>(.*?)</(?:nombre|descripcion)>"
        rf"(?:\s*<umbral>(.*?)</umbral>)?",
        raw,
        re.DOTALL,
    )
    if m9:
        info["cpc9_desc"] = html.unescape(m9.group(1).strip())
        if m9.group(2):
            info["umbral_vae"] = m9.group(2).strip()

    m5 = re.search(
        rf"<codigo>{re.escape(cpc5)}</codigo>\s*<(?:nombre|descripcion)>(.*?)</(?:nombre|descripcion)>",
        raw,
        re.DOTALL,
    )
    if m5:
        info["cpc5_desc"] = html.unescape(m5.group(1).strip())
    elif info["cpc9_desc"]:
        info["cpc5_desc"] = info["cpc9_desc"]
    return info


def php_valor_en_letras(engine: str, rootfs: str, app_htdocs: str, amount: float, docker_image: str) -> str:
    """Invoca NumerosALetras::ValorEnLetras() oficial de SERCOP dentro de PHP 5.6."""
    code = (
        'require_once "/var/www/htdocs/mfc-cliente/src/Incop/Mfc/Utils/NumerosALetras.php"; '
        '$n = new \\Incop\\Mfc\\Utils\\NumerosALetras(); '
        f'echo $n->ValorEnLetras({amount:.5f}, "dólares");'
    )
    if engine == "native":
        cmd = [
            "bwrap",
            "--ro-bind", rootfs, "/",
            "--proc", "/proc",
            "--dev", "/dev",
            "--ro-bind", app_htdocs, "/var/www/htdocs",
            "/usr/bin/php5.6", "-r", code,
        ]
    else:
        cmd = [
            "docker", "run", "--rm",
            "--entrypoint", "php5.6",
            docker_image, "-r", code,
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def extract_seed_from_docker(docker_image: str, sandbox_dir: str) -> str:
    """Extrae seed db/xml y huella INTEGRIDAD desde la imagen Docker cuando no hay runtime nativo."""
    cid = subprocess.check_output(["docker", "create", docker_image], text=True).strip()
    try:
        subprocess.run(
            ["docker", "cp", f"{cid}:/opt/mfc-seed/db/mfc.db", os.path.join(sandbox_dir, "db", "mfc.db")],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not os.path.isdir(os.path.join(sandbox_dir, "xml")):
            subprocess.run(
                ["docker", "cp", f"{cid}:/opt/mfc-seed/xml", os.path.join(sandbox_dir, "xml")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        carga_tmp = os.path.join(sandbox_dir, "CargaArchivosController.php")
        subprocess.run(
            [
                "docker",
                "cp",
                f"{cid}:/var/www/htdocs/mfc-cliente/src/Incop/Mfc/PliegosBundle/Controller/CargaArchivosController.php",
                carga_tmp,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        m_hash = re.search(r"LINUX_OFFICIAL_INTEGRIDAD \*/ \$integridad = '([0-9a-f]{128})'", open(carga_tmp).read())
        os.unlink(carga_tmp)
        return m_hash.group(1) if m_hash else ""
    finally:
        subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def copy_readonly_entity_and_pac(live_db: str, sandbox_db: str) -> None:
    """Copia TMEP_INSTITUCIONES y TMEP_PAC_SOCE desde la BD activa en modo read-only."""
    if not os.path.exists(live_db):
        return
    src_uri = f"file:{urllib.parse.quote(live_db)}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True, timeout=5.0)
    dst_conn = sqlite3.connect(sandbox_db)

    for table in ("TMEP_INSTITUCIONES", "TMEP_PAC_SOCE"):
        rows = src_conn.execute(f"SELECT * FROM {table}").fetchall()
        if rows:
            cols = [d[0] for d in src_conn.execute(f"SELECT * FROM {table} LIMIT 1").description]
            dst_conn.execute(f"DELETE FROM {table}")
            placeholders = ",".join(["?"] * len(cols))
            col_names = ",".join(cols)
            dst_conn.executemany(
                f"INSERT INTO {table} ({col_names}) VALUES ({placeholders})",
                rows,
            )
    dst_conn.commit()
    src_conn.close()
    dst_conn.close()


def _sanitize_mfc_text(val) -> str:
    """
    El frontend del MFC bloquea '<' y '>' porque mfc-reportes (TCPDF::writeHTML con fuente
    core 'helvetica' ISO-8859-1) concatena celdas sin htmlspecialchars() y sin glifos Unicode
    matemáticos ('≤'/'≥' salen como '?'). Reemplazamos por texto legal limpio en español.
    """
    if val is None:
        return ""
    s = str(val)
    s = re.sub(r"\s*<=\s*", " menor o igual a ", s)
    s = re.sub(r"\s*>=\s*", " mayor o igual a ", s)
    s = re.sub(r"\s*<\s*", " menor a ", s)
    s = re.sub(r"\s*>\s*", " mayor a ", s)
    return re.sub(r" {2,}", " ", s).strip()


def _sanitize_spec_recursive(obj):
    if isinstance(obj, dict):
        return {k: (v if k == "ruta" else _sanitize_spec_recursive(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_spec_recursive(x) for x in obj]
    if isinstance(obj, str):
        return _sanitize_mfc_text(obj)
    return obj


def _format_subitem_qty(val) -> str:
    if val is None or str(val).strip() == "":
        return ""
    num = float(val)
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}"


def _coerce_mfc_bool(val, default: int = 1) -> int:
    """
    Convierte valores booleanos, enteros o cadenas legadas a 1/0 estricto compatible
    con columnas PostgreSQL `boolean` del Portal SOCE (ej. TMEP_ESPE_TEC_VT.RECOMPRA,
    REPOSICION_TEMPORAL, MANTENIMIENTO_PREV, MANTENIMIENTO_CORR).
    """
    if val is None:
        return int(bool(default))
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val != 0 else 0
    s = str(val).strip().lower()
    if not s:
        return 0
    if re.match(r"^(0|false|f|no\b|n/a\b|na\b|ningun[oa]?\b|sin\b)", s):
        return 0
    return 1


def _coerce_mfc_int_str(val, default: int = 5) -> str:
    """Extrae un entero limpio en formato string para columnas numéricas/enteras (ej. TIEMPO_VIDA_UTIL)."""
    if val is None:
        return str(default)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return str(int(val))
    m = re.search(r"-?\d+", str(val))
    return m.group(0) if m else str(default)


def _coerce_mfc_opt_decimal_str(val):
    """
    Sanitiza campos decimales opcionales cortos como TMEP_INDICEPATRIMONIO.INDICADOR
    (campoDecimal maxlength=5, enteros=2, decimales=2 en IndicePatrimonioType.php).
    Retorna None si recibe prosa descriptiva para evitar SQLSTATE[22P02] en PostgreSQL.
    """
    if val is None:
        return None
    s = str(val).strip().replace(",", ".")
    if not s:
        return None
    if re.fullmatch(r"-?\d{1,2}(\.\d{1,2})?", s):
        return s
    return None


def _parse_iso_or_mfc_date(val: str) -> datetime.date:
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Formato de fecha inválido '{val}' (use YYYY-MM-DD o YYYY/MM/DD).")


def _count_business_days_between(d_start: datetime.date, d_end: datetime.date, holidays: set) -> int:
    if d_end <= d_start:
        return 0
    days = 0
    cur = d_start
    while cur < d_end:
        cur += datetime.timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays:
            days += 1
    return days


def normalize_and_flatten_sub_items(
    item_spec: dict,
    item_ordinal: int,
    desc_item: str,
    tipo_compra: str,
    auto_split_grouped: bool = True,
) -> tuple:
    """
    Normaliza y aplana los sub-ítems de una Especificación Técnica (`TMEP_ESPE_TEC_DET`)
    para garantizar filas 100% atómicas (`1.1`, `1.2`, `1.3`...) fáciles de ofertar y
    calificar (`Cumple / No Cumple`) en USHAY Ofertas y USHAY Calificación.

    Soporta:
      - `sub_items` (recomendado) o `atributos` (alias retrocompatible)
      - `grupos_sub_items`: `[{"grupo": "MOTOR", "sub_items": [...]}]` -> aplana a `"MOTOR - <caracteristica>"`
      - Sub-ítems con `cantidad` (`VALOR_CANTIDAD`) y `unidad` (`VALOR_UNIDAD`) para kits, accesorios o desgloses
      - Desglose automático opcional (`auto_split_grouped=True`) cuando un agente agrupa múltiples pares
        `"Parámetro: Valor; Parámetro2: Valor2"` en una sola celda.
    """
    max_car_len = 150 if tipo_compra == "BIE" else 10000
    raw_entries = []
    warnings = []
    auto_splits = 0

    # 1. Recolectar desde grupos_sub_items (si existe)
    for grp in item_spec.get("grupos_sub_items", []):
        g_name = (grp.get("grupo") or grp.get("categoria") or "").strip()
        children = grp.get("sub_items") or grp.get("items") or grp.get("atributos") or []
        for ch in children:
            entry = dict(ch)
            if g_name and not entry.get("categoria") and not entry.get("grupo"):
                entry["categoria"] = g_name
            raw_entries.append(entry)

    # 2. Recolectar desde sub_items / atributos (soportando también nodos anidados con sub_items)
    direct_list = item_spec.get("sub_items") or item_spec.get("atributos") or []
    for entry in direct_list:
        nested = entry.get("sub_items") or entry.get("items")
        if nested and isinstance(nested, list):
            g_name = (entry.get("grupo") or entry.get("categoria") or entry.get("caracteristica") or "").strip()
            for ch in nested:
                sub_e = dict(ch)
                if g_name and not sub_e.get("categoria") and not sub_e.get("grupo"):
                    sub_e["categoria"] = g_name
                raw_entries.append(sub_e)
        else:
            raw_entries.append(dict(entry))

    if not raw_entries:
        raw_entries = [
            {
                "caracteristica": "Especificación técnica requerida",
                "requisito": desc_item,
                "condicion": "Cumplimiento obligatorio",
            }
        ]

    atomic_rows = []
    for entry in raw_entries:
        cat = (entry.get("categoria") or entry.get("grupo") or "").strip()
        car = (entry.get("caracteristica") or entry.get("atributo") or entry.get("nombre") or "").strip()
        req = str(entry.get("requisito", "")).strip()
        cond = str(entry.get("condicion", "")).strip()
        cant = _format_subitem_qty(entry.get("cantidad"))
        unid = str(entry.get("unidad", "")).strip()

        full_car = f"{cat} - {car}" if (cat and car and not car.upper().startswith(cat.upper())) else (car or cat or "Parámetro")

        # Detectar si un agente agrupó varios pares "Subparámetro: Requisito; Subparámetro2: Requisito2" en una sola fila
        segments = [s.strip() for s in re.split(r"[;\n]+", req) if s.strip()]
        kv_pairs = []
        if len(segments) >= 2 and not cant:
            all_kv = True
            for seg in segments:
                if ":" in seg:
                    k_part, v_part = seg.split(":", 1)
                    if 2 <= len(k_part.strip()) <= 65 and len(v_part.strip()) >= 1:
                        kv_pairs.append((k_part.strip(), v_part.strip()))
                    else:
                        all_kv = False
                        break
                else:
                    all_kv = False
                    break
            if not all_kv:
                kv_pairs = []

        if auto_split_grouped and len(kv_pairs) >= 2:
            auto_splits += len(kv_pairs) - 1
            for k_part, v_part in kv_pairs:
                split_car = f"{full_car} - {k_part}"[:max_car_len]
                atomic_rows.append(
                    {
                        "caracteristica": split_car,
                        "requisito": v_part,
                        "condicion": cond,
                        "cantidad": "",
                        "unidad": "",
                    }
                )
            continue

        if len(segments) >= 3 or len(req) > 260:
            warnings.append(
                f"Ítem {item_ordinal} ('{full_car[:60]}'): el requisito contiene múltiples cláusulas agrupadas "
                f"({len(segments)} segmentos / {len(req)} caracteres). En USHAY Calificación se recomienda "
                f"desglosar cada parámetro técnico en su propio sub-ítem atómico (1.1, 1.2, 1.3...)."
            )

        atomic_rows.append(
            {
                "caracteristica": full_car[:max_car_len],
                "requisito": req if req else ("Según especificación" if not cant else ""),
                "condicion": cond,
                "cantidad": cant,
                "unidad": unid,
            }
        )

    return atomic_rows, warnings, auto_splits


def populate_sqlite_pliego(
    sandbox_dir: str,
    spec: dict,
    engine: str,
    rootfs: str,
    app_htdocs: str,
    docker_image: str,
    auto_split_grouped: bool = True,
) -> tuple:
    db_path = os.path.join(sandbox_dir, "db", "mfc.db")
    xml_dir = os.path.join(sandbox_dir, "xml")
    uploads_pliegos = os.path.join(sandbox_dir, "uploads", "documents", "pliegos")
    os.makedirs(uploads_pliegos, exist_ok=True)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # 1. Entidad Contratante (usar override del JSON o la ya copiada de mfc.db)
    if "institucion" in spec and spec["institucion"]:
        inst_in = spec["institucion"]
        prev_inst = cur.execute("SELECT RUC FROM TMEP_INSTITUCIONES LIMIT 1").fetchone()
        if prev_inst and str(prev_inst["RUC"] or "").strip() != str(inst_in["ruc"]).strip():
            cur.execute("DELETE FROM TMEP_PAC_SOCE")
        tiene_del = 1 if inst_in.get("tiene_delegado") else 0
        cur.execute("DELETE FROM TMEP_INSTITUCIONES")
        cur.execute(
            """INSERT INTO TMEP_INSTITUCIONES (
                ID, RUC, NOMBRE_ENTID_CONTRAT, PROVINCIA_COD, CANTON_COD, PARROQUIA_COD,
                PROVINCIA_NOMBRE, CANTON_NOMBRE, PARROQUIA_NOMBRE,
                CALLE_PRINCIPAL, INTERSECCION, NUMERO, REFERENCIAS_CERCANAS,
                CEDULA_MAX_AUTOR, NOMBRE_MAX_AUTOR, CARGO_MAX_AUTOR,
                TIENE_DELEGADO, CEDULA_DELEGADO, NOMBRE_DELEGADO, CARGO_DELEGADO,
                NUMERO_RESOLUCION, FECHA_RESOLUCION, ESIGEF, PREFIJO
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                inst_in["ruc"],
                inst_in["nombre"],
                inst_in.get("provincia_cod", "17"),
                inst_in.get("canton_cod", "17-01"),
                inst_in.get("parroquia_cod", "17-01-50"),
                inst_in.get("provincia_nombre", "PICHINCHA"),
                inst_in.get("canton_nombre", "QUITO"),
                inst_in.get("parroquia_nombre", "QUITO"),
                inst_in["calle_principal"],
                inst_in["interseccion"],
                inst_in.get("numero", "S/N"),
                inst_in.get("referencia", "EDIFICIO INSTITUCIONAL"),
                inst_in["cedula_maxima_autoridad"],
                inst_in["nombre_maxima_autoridad"],
                inst_in["cargo_maxima_autoridad"],
                tiene_del,
                inst_in.get("cedula_delegado") if tiene_del else None,
                inst_in.get("nombre_delegado") if tiene_del else None,
                inst_in.get("cargo_delegado") if tiene_del else None,
                inst_in.get("numero_resolucion") if tiene_del else None,
                inst_in.get("fecha_resolucion") if tiene_del else None,
                1 if inst_in.get("esigef") else 0,
                inst_in["prefijo"],
            ),
        )

    inst = cur.execute("SELECT * FROM TMEP_INSTITUCIONES LIMIT 1").fetchone()
    if not inst or not inst["RUC"]:
        raise RuntimeError(
            "No hay Datos de la Entidad Contratante en mfc.db ni bloque 'institucion' en el JSON."
        )

    proc = spec["proceso"]
    tipo_contratacion = proc["tipo_contratacion"].strip().upper()
    if tipo_contratacion not in TIPO_PLIEGO_MAP:
        raise ValueError(
            f"tipo_contratacion '{tipo_contratacion}' no reconocido. Opciones: {sorted(TIPO_PLIEGO_MAP.keys())}"
        )
    tipo_compra_def, tipo_pliego_def, cat_pliego_nombre = TIPO_PLIEGO_MAP[tipo_contratacion]
    tipo_compra = proc.get("tipo_compra", tipo_compra_def).strip().upper()
    tipo_pliego = proc.get("tipo_pliego", tipo_pliego_def).strip().upper()

    today_str = datetime.date.today().strftime("%Y-%m-%d")
    cod_unico = hashlib.md5(f"{inst['RUC']}-{uuid.uuid4()}".encode()).hexdigest()

    # Limpiar contrataciones previas del sandbox aislado para compilar limpio
    cur.execute("DELETE FROM TMEP_CONTRATACIONES")
    cur.execute("DELETE FROM TMEP_REQUERIMIENTOS")
    cur.execute("DELETE FROM TMEP_PLIEGOS")

    # 2. TMEP_CONTRATACIONES
    cur.execute(
        """INSERT INTO TMEP_CONTRATACIONES (
            INSTITUCION_ID, CAT_PLIEGO_ID, FECHA, COD_PROC, DESCRIPCION,
            ACTIVO, CAT_PLIEGO_NOMBRE, ESTADO
        ) VALUES (?, ?, ?, ?, ?, 1, ?, 'PLI')""",
        (
            inst["ID"],
            tipo_pliego,
            today_str,
            cod_unico,
            proc.get("descripcion_interna", proc["objeto_contratacion"][:120]),
            cat_pliego_nombre,
        ),
    )
    contra_id = cur.lastrowid

    # Calcular Presupuesto Referencial Total (PRT)
    et_items = spec.get("especificaciones_tecnicas", [])
    serv_items = spec.get("presupuesto_servicio", [])
    if tipo_compra in ("BIE", "OBR") and et_items:
        prt_total = round(sum(float(it["cantidad"]) * float(it["precio_unitario"]) for it in et_items), 5)
    elif serv_items:
        prt_total = round(sum(float(it["cantidad"]) * float(it["precio_unitario"]) for it in serv_items), 5)
    else:
        prt_total = round(float(proc["presupuesto_referencial_total"]), 5)

    inicio_cod = str(proc.get("inicio_plazo", "1"))
    inicio_nombre = INICIO_PLAZO_NOMBRES.get(inicio_cod, INICIO_PLAZO_NOMBRES["1"])
    func = proc.get("funcionario_area_requirente", {})

    # 3. TMEP_REQUERIMIENTOS
    tipo_bien_serv = proc.get("tipo_bien_servicio", "NOR" if "SIE" in tipo_contratacion else "NONOR")
    cur.execute(
        """INSERT INTO TMEP_REQUERIMIENTOS (
            CONTRATACION_ID, TIPO_COMPRA, TIPO_CONTRATACION, JUSTIFICACION_TIPO_CONTRATACION,
            AREA_REQUIRENTE, CED_RESP_AREA, NOMB_RESP_AREA,
            CED_RESP_SOLICITUD, RESP_SOLICITUD, CED_RESP_APROBACION, RESP_APROBACION,
            OBJETO_CONTRATACION, ANTECEDENTES, SIT_ACTUAL, DESC_PROCESO,
            TIPO_BIEN_SERVICIO, PLAZO_EJEC, UNIDAD_PLAZO_EJEC, TIPO_PLAZ_EJEC, TIPO_PLAZ_EJEC_NOMBRE,
            VIGENCIA_OFERTA, TIPO_AJUD, REAJ_PREC, FORMU_REAJ_PREC,
            PROYECTO_BID, BID_CONT_PREST, BID_NUM_OPER,
            PRO_INVERSION, NOMBRE_PRO_INVERSION, CUP,
            FECHA, DESAGRE_TECNO, SERVICIO_INCLUYE_BIEN, TIPO_PLIEGO,
            CONTEMPLA_VEHICULO, CODIGO_PROCESO_VEHICULO, VARIACION_PUJA,
            COSTO_LEVANTAMIENTO_TEXTO, PRT, PRT_LIMITE, PRECALIFICACION,
            USA_CPC_CE, CIRCUNSCRIPCION_AMAZONICA, UMBRAL
        ) VALUES (
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, 'D', ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?, '0', ?,
            ?, ?, ?,
            ?, ?, ?, 0,
            '0', ?, '0.00'
        )""",
        (
            contra_id,
            tipo_compra,
            tipo_contratacion,
            proc.get("justificacion", "Contratación planificada en el PAC institucional conforme a la LOSNCP."),
            func.get("area", "ÁREA REQUIRENTE INSTITUCIONAL"),
            func.get("cedula", inst["CEDULA_MAX_AUTOR"]),
            func.get("nombre", inst["NOMBRE_MAX_AUTOR"]),
            func.get("cedula_solicitud", func.get("cedula", inst["CEDULA_MAX_AUTOR"])),
            func.get("nombre_solicitud", func.get("nombre", inst["NOMBRE_MAX_AUTOR"])),
            func.get("cedula_aprobacion", inst["CEDULA_MAX_AUTOR"]),
            func.get("nombre_aprobacion", inst["NOMBRE_MAX_AUTOR"]),
            proc["objeto_contratacion"],
            proc.get("antecedentes", proc["objeto_contratacion"]),
            proc.get("situacion_actual", proc["objeto_contratacion"]),
            proc.get("descripcion_proceso", proc["objeto_contratacion"]),
            tipo_bien_serv,
            int(proc.get("plazo_ejecucion_dias", 30)),
            inicio_cod,
            inicio_nombre,
            int(proc.get("vigencia_oferta_dias", 90)),
            proc.get("tipo_adjudicacion", "T"),
            "1" if proc.get("reajuste_precios") else "0",
            proc.get("formula_reajuste", ""),
            1 if proc.get("proyecto_bid") else 0,
            proc.get("bid_contrato_prestamo", ""),
            proc.get("bid_numero_operacion", ""),
            "1" if proc.get("proyecto_inversion") else "0",
            proc.get("nombre_proyecto_inversion", ""),
            proc.get("cup", ""),
            today_str,
            float(proc.get("desagregacion_tecnologica", 100 if tipo_contratacion == "OBR.LCT" else 0)),
            tipo_pliego,
            "1" if proc.get("contempla_vehiculo") else "0",
            proc.get("codigo_proceso_vehiculo", ""),
            float(proc.get("variacion_puja_porcentaje", 1.0 if "SIE" in tipo_contratacion else 0)),
            float(proc.get("costo_levantamiento_texto", 0)),
            f"{prt_total:.5f}",
            f"{prt_total:.5f}",
            "1" if proc.get("circunscripcion_amazonica") else "0",
        ),
    )
    req_id = cur.lastrowid

    # 4. Partidas PAC y Lotes
    partidas_in = spec.get("partidas_pac", [])
    if not partidas_in:
        raise ValueError("Debe especificar al menos una partida en 'partidas_pac'.")

    partida_id_map = {}
    for idx, part in enumerate(partidas_in, 1):
        cpc9_info = lookup_cpc_info(xml_dir, part["cpc9"])
        cpc9 = cpc9_info["cpc9"]
        cpc5 = cpc9_info["cpc5"]
        num_partida = str(part["partida"]).strip()
        monto_lote = round(float(part.get("monto_comprometido", prt_total)), 5)
        valor_pac = round(float(part.get("valor_pac", max(monto_lote, prt_total))), 5)
        desc_partida = part.get("descripcion_partida", proc["objeto_contratacion"])
        desc_lote = part.get("descripcion_lote") or f"LOTE {idx}: {desc_partida[:120]}"
        if desc_lote.strip().upper() == cpc9_info["cpc5_desc"].strip().upper():
            desc_lote = f"LOTE {idx} - {desc_lote}"

        pac_row = cur.execute(
            "SELECT * FROM TMEP_PAC_SOCE WHERE PARTIDA = ? AND CPC = ? LIMIT 1",
            (num_partida, cpc9),
        ).fetchone()
        if pac_row:
            clave_pac = pac_row["CLAVE"]
        else:
            tcompra_map = {
                "BIE": ("7004", "BIEN"),
                "OBR": ("7005", "OBRAS"),
                "SER": ("7006", "SERVICIO"),
                "CON": ("7007", "CONSULTORÍA"),
            }
            tc_cod, tc_des = tcompra_map.get(tipo_compra, ("7004", "BIEN"))
            proc_soce_map = {
                "BIE.SIE": ("27", "SUBASTA INVERSA ELECTRONICA"),
                "FAR.SIE": ("27", "SUBASTA INVERSA ELECTRONICA"),
                "SER.SIE": ("15", "SUBASTA INVERSA ELECTRONICA"),
                "BIE.LCT": ("29", "LICITACION"),
                "SER.LCT": ("7", "LICITACION"),
                "SEG.LCTS": ("50", "LICITACION DE SEGUROS"),
                "OBR.LCT": ("10", "LICITACION"),
                "CON.CP": ("42", "CONCURSO PUBLICO"),
            }
            p_cod, p_nom = proc_soce_map.get(
                tipo_contratacion,
                ("27" if "SIE" in tipo_contratacion else "29", cat_pliego_nombre.upper()),
            )
            if tipo_compra in ("OBR", "CON"):
                prod_cod, prod_nom = ("7052", "NO APLICA")
            elif str(tipo_bien_serv).upper() == "NOR":
                prod_cod, prod_nom = ("7050", "NORMALIZADO")
            else:
                prod_cod, prod_nom = ("7051", "NO NORMALIZADO")
            tp_in = str(
                part.get(
                    "tipo_presupuesto",
                    "PROYECTO DE INVERSION" if proc.get("proyecto_inversion", True) else "GASTO CORRIENTE",
                )
            ).upper()
            if "CORRIENTE" in tp_in or part.get("tipo_presupuesto_cod") == "7003":
                tpres_cod, tpres_nom = ("7003", "GASTO CORRIENTE")
            else:
                tpres_cod, tpres_nom = ("7002", "PROYECTO DE INVERSIÓN")
            c1 = 1 if part.get("cuatrimestre1", True) else 0
            c2 = 1 if part.get("cuatrimestre2", True) else 0
            c3 = 1 if part.get("cuatrimestre3", True) else 0
            clave_pac = f"{num_partida}.{cpc9}.{tc_cod}.{datetime.datetime.now().strftime('%d.%m.%Y.%H.%M.%S')}.{idx}"
            cur.execute(
                """INSERT INTO TMEP_PAC_SOCE (
                    CLAVE, PARTIDA, CPC, CPC_DESC, TIPO_COMPRA_COD, TIPO_COMPRA_DES,
                    DESCRIPCION, CANTIDAD, UNIDAD, COSTO_UNITARIO, COSTO_TOTAL,
                    CUATRIMESTRE1, CUATRIMESTRE2, CUATRIMESTRE3,
                    TIPO_REGIMEN_COD, TIPO_REGIMEN, FONDOS_BID,
                    TIPO_PRESUPUESTO_COD, TIPO_PRESUPUESTO, TIPO_PRODUCTO_COD, TIPO_PRODUCTO,
                    PROCEDIMIENTO_COD, PROCEDIMIENTO, CONSOLIDADO
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'unidad', ?, ?, ?, ?, ?, '7000', 'COMUN', 0, ?, ?, ?, ?, ?, ?, 0)""",
                (
                    clave_pac,
                    num_partida,
                    cpc9,
                    cpc9_info["cpc9_desc"],
                    tc_cod,
                    tc_des,
                    desc_partida,
                    f"{valor_pac:.5f}",
                    f"{valor_pac:.5f}",
                    c1,
                    c2,
                    c3,
                    tpres_cod,
                    tpres_nom,
                    prod_cod,
                    prod_nom,
                    p_cod,
                    p_nom,
                ),
            )

        cur.execute(
            "INSERT INTO TMEP_PAC_SOCE_CONTRA (CLAVE_PAC_SOCE, CONTRATACION_ID, CONSOLIDADO) VALUES (?, ?, 0)",
            (clave_pac, contra_id),
        )

        cpc_bien_val = (
            _coerce_mfc_bool(part["cpc_bien"], default=0)
            if "cpc_bien" in part and part["cpc_bien"] is not None
            else None
        )
        cur.execute(
            """INSERT INTO TMEP_MAT_PRES_REF (
                REQUERIMIENTO_ID, PARTIDA_CUENTA, PRU, CPC5, CPC5_DESC, PRT,
                DESCRIPCION_PARTIDA, CPC9, CPC9_DESC, VALOR_PAC, TIPO_COMPRA,
                PARTIDA_PRESUPUESTARIA, DESCRIPCION_LOTE, ORDEN
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                num_partida,
                f"{monto_lote:.5f}",
                cpc5,
                cpc9_info["cpc5_desc"],
                f"{monto_lote:.5f}",
                desc_partida,
                cpc9,
                cpc9_info["cpc9_desc"],
                f"{valor_pac:.5f}",
                tipo_compra,
                cpc_bien_val,
                desc_lote,
                idx,
            ),
        )
        mat_id = cur.lastrowid
        partida_id_map[idx] = mat_id
        partida_id_map[cpc5] = mat_id
        partida_id_map[cpc9] = mat_id

    # 5. Formas de Pago
    formas_pago = spec.get(
        "formas_pago",
        [
            {"tipo": "ANTI", "porcentaje": 0, "descripcion": ""},
            {"tipo": "PCES", "porcentaje": 100, "descripcion": "100% contra entrega recepción definitiva a satisfacción"},
        ],
    )
    anticipo_pct = 0.0
    has_anti_row = False
    for idx, fp in enumerate(formas_pago, 1):
        tp = fp["tipo"].strip().upper()
        pct = float(fp["porcentaje"])
        if tp == "ANTI":
            has_anti_row = True
            anticipo_pct = pct
        cur.execute(
            """INSERT INTO TMEP_MAT_FORMAS_PAGO (
                REQUERIMIENTO_ID, TIPO_PAGO, VALOR_PAGO, DESCRIPCION_PAGO, NUMERO_FASE, TIPO_PAGO_NOMBRE
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                tp,
                str(int(pct) if pct.is_integer() else pct),
                fp.get("descripcion", ""),
                idx,
                FORMA_PAGO_NOMBRES.get(tp, "OTRA"),
            ),
        )
    if not has_anti_row:
        cur.execute(
            """INSERT INTO TMEP_MAT_FORMAS_PAGO (
                REQUERIMIENTO_ID, TIPO_PAGO, VALOR_PAGO, DESCRIPCION_PAGO, NUMERO_FASE, TIPO_PAGO_NOMBRE
            ) VALUES (?, 'ANTI', '0', '', 0, 'ANTICIPO')""",
            (req_id,),
        )

    # 6. Especificaciones Técnicas, Sub-Ítems Atómicos (TMEP_ESPE_TEC_DET) y Vigencia Tecnológica
    seen_et_descs = set()
    total_sub_items = 0
    total_auto_splits = 0
    sub_item_warnings = []

    for ordinal, it in enumerate(et_items, 1):
        cpc9_info = lookup_cpc_info(xml_dir, it.get("cpc9", partidas_in[0]["cpc9"]))
        cant = float(it["cantidad"])
        p_unit = float(it["precio_unitario"])
        subtot = round(cant * p_unit, 5)
        peso_rel = round((subtot / prt_total) * 100, 5) if prt_total > 0 else 100.0
        umbral_pct = round(float(cpc9_info["umbral_vae"]) * 100, 2)
        vae_pond = round((umbral_pct * peso_rel) / 100.0, 2)

        desc_item = it["descripcion"].strip()
        if desc_item in seen_et_descs:
            desc_item = f"{desc_item} (ÍTEM {ordinal})"
        seen_et_descs.add(desc_item)

        lote_ref = it.get("lote", 1)
        id_partida = partida_id_map.get(lote_ref) or partida_id_map.get(cpc9_info["cpc5"]) or partida_id_map[1]
        vt_flag = 1 if it.get("vigencia_tecnologica") else 0
        cpc_rel = it.get("cpc_relacionado_mantenimiento", cpc9_info["cpc9"] if vt_flag else "")

        atomic_rows, w_list, n_splits = normalize_and_flatten_sub_items(
            it, ordinal, desc_item, tipo_compra, auto_split_grouped=auto_split_grouped
        )
        sub_item_warnings.extend(w_list)
        total_auto_splits += n_splits
        total_sub_items += len(atomic_rows)

        # Activar dinámicamente las banderas de columnas de sub-ítems usadas en este ítem
        flag_req = 1 if any(r["requisito"] for r in atomic_rows) else 0
        flag_cond = 1 if any(r["condicion"] for r in atomic_rows) else 0
        flag_cant_det = 1 if any(r["cantidad"] for r in atomic_rows) else 0
        flag_unid_det = 1 if any(r["unidad"] for r in atomic_rows) else 0
        if not (flag_req or flag_cond or flag_cant_det or flag_unid_det):
            flag_req = 1

        cur.execute(
            """INSERT INTO TMEP_ESPE_TECNICAS (
                REQUERIMIENTO_ID, ORDINAL, DESCRIPCION, CANTIDAD, UNIDADES,
                PRECIO_REF_UNITARIO, PRECIO_REF_SUBTOTAL, CPC_NIVEL9, CPC_NIVEL5,
                REQUISITO, CONDICION, CANTIDAD_DETALLE, UNIDAD,
                VIGENCIA_TECNOLOGICA, PESO_REL_RUBRO, AGREGADO_EC_RUBRO, AGREGADO_EC_PONDER,
                CPC9_DESCRIPCION, CPC_RELACIONADO, TIPO_COMPRA, ID_PARTIDA, VAE_PONDERADO
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                ordinal,
                desc_item,
                f"{cant:.5f}",
                it.get("unidad", "u"),
                f"{p_unit:.5f}",
                f"{subtot:.5f}",
                cpc9_info["cpc9"],
                cpc9_info["cpc5"],
                flag_req,
                flag_cond,
                flag_cant_det,
                flag_unid_det,
                vt_flag,
                f"{peso_rel:.5f}",
                f"{umbral_pct:.2f}",
                f"{vae_pond:.2f}",
                cpc9_info["cpc9_desc"],
                cpc_rel,
                tipo_compra,
                id_partida,
                f"{vae_pond:.2f}",
            ),
        )
        et_id = cur.lastrowid

        for det_ord, attr in enumerate(atomic_rows, 1):
            cur.execute(
                """INSERT INTO TMEP_ESPE_TEC_DET (
                    ESPECIFICACION_ID, CARACTERISTICA, ORDINAL,
                    VALOR_REQUISITO, VALOR_CONDICION, VALOR_CANTIDAD, VALOR_UNIDAD
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    et_id,
                    attr["caracteristica"],
                    det_ord,
                    attr["requisito"],
                    attr["condicion"],
                    attr["cantidad"],
                    attr["unidad"],
                ),
            )

        if vt_flag:
            vt = it.get("datos_vigencia_tecnologica", {})
            cur.execute(
                """INSERT INTO TMEP_ESPE_TEC_VT (
                    ESPECIFICACION_ID, TIEMPO_VIDA_UTIL, RECOMPRA, REPOSICION_TEMPORAL,
                    GARANTIA_TEC_FAB, GARANTIA_TEC_VU, MANTENIMIENTO_CORR, MANTENIMIENTO_PREV
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    et_id,
                    _coerce_mfc_int_str(vt.get("tiempo_vida_util_anios", 5), default=5),
                    _coerce_mfc_bool(vt.get("recompra", True), default=1),
                    _coerce_mfc_bool(vt.get("reposicion_temporal", True), default=1),
                    vt.get(
                        "garantia_tecnica_fabricante",
                        "Garantía técnica del fabricante vigente desde la entrega-recepción.",
                    ),
                    vt.get(
                        "garantia_tecnica_vida_util",
                        "Garantía técnica durante toda la vida útil del bien.",
                    ),
                    _coerce_mfc_bool(vt.get("mantenimiento_correctivo", True), default=1),
                    _coerce_mfc_bool(vt.get("mantenimiento_preventivo", True), default=1),
                ),
            )

    # 7. TDR y Presupuesto (para SER / CON o desagregación OBR)
    if tipo_compra in ("SER", "CON") or "tdr" in spec:
        tdr = spec.get("tdr", {})
        cur.execute(
            """INSERT INTO TMEP_TDRS (
                REQUERIMIENTO_ID, ANTECEDENTES, OBJETIVOS, ALCANCE, METO_TRABAJO,
                INFO_DISP_ENTIDAD, PROD_SERV_ESPERADOS, TIPO_EJECUCION,
                PERSONAL_TECNICO_TEXT, CONDICIONES_PAGO, RECURSOS_TEXT
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                tdr.get("antecedentes", proc.get("antecedentes", proc["objeto_contratacion"])),
                tdr.get("objetivos", f"Ejecutar satisfactoriamente: {proc['objeto_contratacion']}"),
                tdr.get("alcance", proc["objeto_contratacion"]),
                tdr.get("metodologia_trabajo", "Conforme a los Términos de Referencia y normativa aplicable."),
                tdr.get("informacion_disponible", "Expediente técnico proporcionado por el Administrador del Contrato."),
                tdr.get("productos_esperados", proc["objeto_contratacion"]),
                tdr.get("tipo_ejecucion", "total"),
                tdr.get("personal_tecnico_recursos", "Personal técnico y equipamiento requerido en los pliegos."),
                tdr.get("condiciones_pago", "Conforme a la cláusula de forma de pago del contrato."),
                tdr.get("recursos", ""),
            ),
        )

    if tipo_compra in ("SER", "CON", "OBR"):
        items_pres = serv_items if serv_items else et_items
        cur.execute(
            "INSERT INTO TMEP_PRESUPUESTO (PRECIO_TOTAL, REQUERIMIENTO_ID) VALUES (?, ?)",
            (f"{prt_total:.5f}", req_id),
        )
        pres_id = cur.lastrowid
        for num, pit in enumerate(items_pres, 1):
            cant = float(pit["cantidad"])
            p_uni = float(pit["precio_unitario"])
            p_glo = round(cant * p_uni, 5)
            cur.execute(
                """INSERT INTO TMEP_PRESUPUESTO_DET (
                    PRESUPUESTO_ID, RUBRO_DESCRIPCION, UNIDAD, CANTIDAD,
                    PRECIO_VALOR_UNI, PRECIO_VALOR_GLO, NUMERO, CODIGO_UNIDAD
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                (
                    pres_id,
                    pit["descripcion"],
                    pit.get("unidad", "unidad"),
                    f"{cant:.5f}",
                    f"{p_uni:.5f}",
                    f"{p_glo:.5f}",
                    num,
                ),
            )

    # 8. Condiciones Particulares del Pliego
    cp = spec.get("condiciones_particulares", {})
    letras = php_valor_en_letras(engine, rootfs, app_htdocs, prt_total, docker_image)
    prefijo = inst["PREFIJO"] or "ENT"
    anio = datetime.date.today().year
    sigla_tipo = {"PLI.SUBINV": "SIE", "PLI.LICBIESER": "LICBS", "PLI.LICOBR": "LICO", "PLI.CONCONPUB": "CCP"}.get(
        tipo_pliego, "PROC"
    )
    codigo_proceso = proc.get("codigo_proceso", f"{sigla_tipo}-{prefijo}-{anio}-00001")
    if str(anio) in codigo_proceso:
        tail = codigo_proceso.split(str(anio), 1)[1]
        if "-" in tail and not tail.split("-", 1)[1].isdigit():
            raise ValueError(
                f"codigo_proceso '{codigo_proceso}' inválido en MFC: el secuencial después de '{anio}-' debe ser numérico (ej. 00001 o 002)."
            )

    dir_ent = cp.get("direccion_entrega_ofertas", {})
    dir_ape = cp.get("direccion_apertura_ofertas", {})

    mfc_version = "1.17.0"
    ver_xml_path = os.path.join(xml_dir, "version.xml")
    if os.path.isfile(ver_xml_path):
        m_ver = re.search(
            r"<version[^>]*>\s*([^<\s]+)\s*</version>",
            open(ver_xml_path, "r", encoding="utf-8", errors="replace").read(),
        )
        if m_ver:
            mfc_version = m_ver.group(1).strip()

    cur.execute(
        """INSERT INTO TMEP_PLIEGOS (
            REQUERIMIENTO_ID, CODIGO_PROCESO, PRESUPUESTO_REFERENCIAL_NUMEROS, PRESUPUESTO_REFERENCIAL_LETRAS,
            PAGO_ANTICIPO, CIUDAD_CONVOCATORIA, PROVINCIA_COD, CANTON_COD, PARROQUIA_COD,
            CALLE_PRINCIPAL_APERTURA_OFERTAS, CALLE_SECUNDARIA_APERTURA_OFERTAS, NUMERO_APERTURA_OFERTAS, REFERENCIA,
            CALLE_PRINCIPAL_ENTREGA_OFERTAS, CALLE_SECUNDARIA_ENTREGA_OFERTAS, NUMERO_ENTREGA_OFERTAS, REFERENCIA_ENTREGA_OFERTAS,
            COSTO_PLIEGO, FIRMA, TIPO_CONSULTORIA_COD, TIPO_CONSULTORIA_DES,
            OBLIGACIONES_ADICIONALES_CONTRATANTE, OBLIGACIONES_ADICIONALES_CONTRATISTA,
            OBLIGACIONES_ADICIONALES_ADJUDICATARIO, CONDICION_ADICIONAL_PRECIO_OFERTA,
            TIENE_EXTRANJERO, DESCRIPCION_PLAZO_TERMINO_RECEPCION
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
        (
            req_id,
            codigo_proceso,
            f"{prt_total:.5f}",
            letras,
            f"{anticipo_pct:.2f}",
            mfc_version,
            cp.get("provincia_cod", inst["PROVINCIA_COD"]),
            cp.get("canton_cod", inst["CANTON_COD"]),
            cp.get("parroquia_cod", inst["PARROQUIA_COD"]),
            dir_ape.get("calle_principal", inst["CALLE_PRINCIPAL"]),
            dir_ape.get("calle_secundaria", inst["INTERSECCION"]),
            dir_ape.get("numero", inst["NUMERO"] or "S/N"),
            dir_ape.get("referencia", inst["REFERENCIAS_CERCANAS"] or "OFICINAS DE LA ENTIDAD CONTRATANTE"),
            dir_ent.get("calle_principal", inst["CALLE_PRINCIPAL"]),
            dir_ent.get("calle_secundaria", inst["INTERSECCION"]),
            dir_ent.get("numero", inst["NUMERO"] or "S/N"),
            dir_ent.get("referencia", "A TRAVÉS DEL PORTAL COMPRAS PÚBLICAS SOCE / " + (inst["REFERENCIAS_CERCANAS"] or "ENTIDAD")),
            proc.get("firma_pliego", "AUT"),
            cp.get("tipo_consultoria_cod", "FIR.CON" if tipo_compra == "CON" else ""),
            cp.get("tipo_consultoria_des", "FIRMAS CONSULTORAS" if tipo_compra == "CON" else ""),
            cp.get("obligaciones_adicionales_contratante", "Designar oportunamente al Administrador del Contrato y brindar las facilidades para la ejecución contractual."),
            cp.get("obligaciones_adicionales_contratista", "Cumplir cabalmente con las especificaciones técnicas, garantías y plazos establecidos en el pliego y contrato."),
            cp.get("obligaciones_transferencia_tecnologica", ""),
            cp.get("condicion_adicional_precio_oferta", ""),
            cp.get("descripcion_plazo_termino_recepcion", "15 días término a partir de la solicitud del contratista." if tipo_compra in ("OBR", "CON") else ""),
        ),
    )
    pliego_id = cur.lastrowid

    oblig = cp.get("obligaciones", {})
    cur.execute(
        """INSERT INTO TMEP_OBLIGACIONES (
            REQUERIMIENTO_ID, NUMERO_DIAS_SOLUCION, PERIODO_PLANILLAS,
            NUMERO_DIAS_CELEBRAR_CONTRATO, NUMERO_DIAS_ENTREGA_FISCAL,
            NUMERO_DIAS_APROBACION, NUMERO_DIAS_DOCUMENTOS, MATERIALES_EQUIPO
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            req_id,
            int(oblig.get("dias_solucion_peticiones", 5)),
            oblig.get("periodo_planillas", "MEN" if tipo_compra == "OBR" else ""),
            int(oblig.get("dias_celebrar_contrato", 15)),
            int(oblig.get("dias_entrega_fiscalizacion", 5 if tipo_compra == "OBR" else 0)) or None,
            int(oblig.get("dias_aprobacion_planilla", 5 if tipo_compra == "OBR" else 0)) or None,
            int(oblig.get("dias_documentos", 10 if tipo_compra in ("OBR", "CON") else 0)) or None,
            oblig.get("materiales_equipo", "Alojamiento y bodegaje en obra" if tipo_compra == "OBR" else ""),
        ),
    )

    indices = cp.get(
        "indices_financieros",
        [
            {
                "tipo": "Índice de Solvencia",
                "valor": 1.0,
                "medio": "Mayor o igual a 1,0. Declaración de Impuesto a la Renta del último ejercicio fiscal exigido.",
            },
            {
                "tipo": "Índice de Endeudamiento",
                "valor": 1.5,
                "medio": "Menor a 1,5. Declaración de Impuesto a la Renta del último ejercicio fiscal exigido.",
            },
        ],
    )
    for orden_idx, ind in enumerate(indices, 1):
        tipo_ind = str(ind["tipo"]).strip()
        desc_raw = str(ind.get("descripcion") or "").strip()
        # En TmepIndicePatrimonio.orm.xml, DESCRIPCION tiene length=1 (catálogo de operador)
        # e INDICADOR es decimal(4,2) usado solo cuando TIPO_INDICE == 'O'. En pliegos reales
        # aceptados por SOCE ambos van vacíos ('') para Solvencia y Endeudamiento.
        desc_db = desc_raw if (desc_raw and len(desc_raw) <= 1) else None
        raw_ind = ind.get("indicador")
        ind_db = _coerce_mfc_opt_decimal_str(raw_ind) if tipo_ind == "O" else None
        medio_txt = str(ind.get("medio") or "Declaración de Impuesto a la Renta").strip()
        if (
            raw_ind is not None
            and _coerce_mfc_opt_decimal_str(raw_ind) is None
            and str(raw_ind).strip()
            and str(raw_ind).strip().lower() not in medio_txt.lower()
        ):
            medio_txt = f"{str(raw_ind).strip()}. {medio_txt}"
        val_num = float(ind["valor"])
        val_db = int(val_num) if val_num.is_integer() else val_num
        cur.execute(
            """INSERT INTO TMEP_INDICEPATRIMONIO (
                PLIEGOS_ID, DESCRIPCION, VALOR, MEDIO, ORDEN, TIPO_INDICE, INDICADOR
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                pliego_id,
                desc_db,
                val_db,
                medio_txt,
                orden_idx,
                tipo_ind,
                ind_db,
            ),
        )

    # 9. Requisitos Mínimos
    rm = spec.get("requisitos_minimos", {})
    cur.execute(
        """INSERT INTO TMEP_REQUISITOS_MINIMOS (
            REQUERIMIENTO_ID, OBSERVACION_INTEGRIDAD_OFERTA, PATRIMONIO
        ) VALUES (?, ?, ?)""",
        (
            req_id,
            rm.get(
                "observacion_integridad_oferta",
                "La integridad de la oferta consiste en la verificación de la presentación de los formularios y requisitos mínimos previstos en el pliego, firmados electrónicamente.",
            ),
            rm.get("patrimonio", 0),
        ),
    )

    for ord_eq, eq in enumerate(rm.get("equipo_minimo", []), 1):
        cur.execute(
            """INSERT INTO TMEP_EQUIPOMINIMO (
                REQUERIMIENTO_ID, DESCRIPCION, CANTIDAD, EQUIPOESPECIAL,
                CARACTERISTICAS, NUMERO_MATRICULA, ORDEN
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                eq["descripcion"],
                int(eq.get("cantidad", 1)),
                eq.get("equipo_especial", "N"),
                eq.get("caracteristicas", eq["descripcion"])[:150],
                eq.get("numero_matricula", ""),
                ord_eq,
            ),
        )

    for ord_pt, pt in enumerate(rm.get("personal_tecnico", []), 1):
        cur.execute(
            """INSERT INTO TMEP_PERSONALTECNICO (
                REQUERIMIENTO_ID, CARGO, INSTRUMENTO, NIVEL_ESTUDIO, DESCRIPCION, CANTIDAD, ORDEN
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                pt["cargo"],
                pt.get("instrumento", "Título registrado en SENESCYT y certificados laborales"),
                pt.get("nivel_estudio", "TERCER NIVEL CON TÍTULO"),
                pt.get("titulacion", pt["cargo"]),
                int(pt.get("cantidad", 1)),
                ord_pt,
            ),
        )
        pt_id = cur.lastrowid
        exp_pt = pt.get("experiencia")
        if exp_pt:
            cur.execute(
                """INSERT INTO TMEP_EXPEPERSTECN (
                    PERSONALTECNICO_ID, DESCRIPCION, TIEMPO_MINIMO, TIPO_TIEMPO_MINIMO,
                    NUMERO_PROYECTOS, MONTO_PROYECTOS, ORDEN
                ) VALUES (?, ?, ?, ?, ?, ?, 1)""",
                (
                    pt_id,
                    exp_pt["descripcion"],
                    int(exp_pt.get("tiempo_minimo", 1)),
                    exp_pt.get("unidad_tiempo", "años"),
                    int(exp_pt.get("numero_proyectos", 1)),
                    float(exp_pt.get("monto_proyectos", round(prt_total * 0.10, 2))),
                ),
            )

    for ord_ex, ex in enumerate(rm.get("experiencia", []), 1):
        es_monto = "1" if ex.get("valor_monto_minimo", 0) else "0"
        permite = "1" if ex.get("permite_alcanzar_monto", True) else "0"
        cur.execute(
            """INSERT INTO TMEP_EXPERIENCIA (
                REQUERIMIENTO_ID, TIPO, TEMPORALIDAD, DESCRIPCION, NUMERO_PROYECTOS,
                ES_MONTO_CONTRACTUAL, VALOR_MONTO_MINIMO, PERMITE_ALCANZAR_MONTO,
                CONTRATOS_PERMITIDOS, MONTO_MINIMO_POR_CONTRATO, ORDEN
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                req_id,
                ex.get("tipo", "G"),
                int(ex.get("temporalidad_anios", 15)),
                ex["descripcion"],
                int(ex.get("numero_proyectos", 1)),
                es_monto,
                float(ex.get("valor_monto_minimo", round(prt_total * 0.10, 2))),
                permite,
                int(ex.get("contratos_permitidos", 2)),
                float(ex.get("monto_minimo_por_contrato", round(prt_total * 0.05, 2))),
                ord_ex,
            ),
        )

    for ord_mc, mc in enumerate(rm.get("metodologia_cronograma", []), 1):
        cur.execute(
            "INSERT INTO TMEP_METCRONEJEC (REQUERIMIENTO_ID, ORDEN, DESCRIPCION) VALUES (?, ?, ?)",
            (req_id, ord_mc, mc["descripcion"] if isinstance(mc, dict) else str(mc)),
        )

    for ord_op, op in enumerate(rm.get("otros_parametros", []), 1):
        cur.execute(
            """INSERT INTO TMEP_OTROSPARAMETROS (
                REQUERIMIENTO_ID, ORDEN, NOMBRE, DESCRIPCION, INDICADOR, MEDIO
            ) VALUES (?, ?, ?, '', 'otro', ?)""",
            (
                req_id,
                ord_op,
                op["nombre"],
                op.get("medio", op.get("descripcion", "Certificado / compromiso firmado")),
            ),
        )

    # 10. Archivos Adjuntos (TMEP_ARCHIVOS -> incluidos en .ushay + MD5 en zip.info)
    used_stored_names = set()
    for adj in spec.get("archivos_adjuntos", []):
        src_file = os.path.abspath(os.path.expanduser(adj["ruta"]))
        if not os.path.isfile(src_file):
            raise FileNotFoundError(f"Archivo adjunto no encontrado: {src_file}")
        if os.path.getsize(src_file) > 10_000_000:
            raise ValueError(f"El adjunto {src_file} supera el límite de 10 MB por archivo del SERCOP.")
        vis_name = adj.get("nombre_visible") or os.path.basename(src_file)
        base_stem, ext = os.path.splitext(vis_name)
        ext = ext.lower()
        # MFC exige un único punto '.' y solo letras, números, espacios, '_' o '-' en el nombre visible
        clean_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", base_stem).strip("_") or "ANEXO"
        vis_name_clean = f"{clean_stem}{ext}"
        stored_name = f"{contra_id}-{vis_name_clean}"
        if stored_name in used_stored_names:
            stored_name = f"{contra_id}-{uuid.uuid4().hex[:6]}_{vis_name_clean}"
        used_stored_names.add(stored_name)
        shutil.copy2(src_file, os.path.join(uploads_pliegos, stored_name))
        cur.execute(
            """INSERT INTO TMEP_ARCHIVOS (
                CONTRATACION_ID, ARCHIVO, NOMBRE_VISIBLE_ARCHIVO, DESCRIPCION, OFERTA, PAC, TIPO
            ) VALUES (?, ?, ?, ?, 0, 0, 'PLI')""",
            (
                contra_id,
                stored_name,
                vis_name_clean,
                adj.get("descripcion", vis_name_clean),
            ),
        )

    conn.commit()
    conn.close()
    subitems_summary = {
        "items_principales": len(et_items),
        "sub_items_atomicos_totales": total_sub_items,
        "sub_items_desglosados_automaticamente": total_auto_splits,
        "advertencias_agrupacion": sub_item_warnings,
    }
    return contra_id, subitems_summary


def populate_cronograma_and_valoracion_sqlite(sandbox_dir: str, contra_id: int, spec: dict) -> None:
    """
    Tras el seeding automático de TMEP_CRONDETALLE y TMEP_VALORACION_DET hecho por
    los controladores Symfony (/pliegos/cronograma y /pliegos/evaluacion/ofertas),
    completa las fechas hábiles válidas y la matriz de 100 puntos con metodología.
    """
    db_path = os.path.join(sandbox_dir, "db", "mfc.db")
    xml_dir = os.path.join(sandbox_dir, "xml")
    holidays = load_feriados(xml_dir)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    req = cur.execute(
        "SELECT * FROM TMEP_REQUERIMIENTOS WHERE CONTRATACION_ID = ?", (contra_id,)
    ).fetchone()
    req_id = req["ID"]
    tipo_pliego = req["TIPO_PLIEGO"]

    # 1. Completar fechas de TMEP_CRONDETALLE respetando feriados, fines de semana y días mínimos
    cron = cur.execute(
        "SELECT * FROM TMEP_CRONOGRAMA WHERE REQUERIMIENTO_ID = ?", (req_id,)
    ).fetchone()
    if cron:
        cron_cfg = spec.get("cronograma", {})
        if "fecha_publicacion" in cron_cfg:
            pub_date = _parse_iso_or_mfc_date(cron_cfg["fecha_publicacion"])
        else:
            pub_date = datetime.date.today() + datetime.timedelta(days=1)
        pub_date = next_business_day(pub_date, 0, holidays)
        default_hora = cron_cfg.get("hora_publicacion", "13:00")
        hora_etapa = cron_cfg.get("hora_etapas", "17:00")
        explicit_stages = {int(k): v for k, v in cron_cfg.get("etapas_por_orden", {}).items()}
        # CronogramaController.php solo habilita etapas CONVALIDACION='S' en PLI.SUBINV
        include_convalidacion = bool(
            cron_cfg.get("incluir_etapas_convalidacion", tipo_pliego == "PLI.SUBINV")
        )

        detalles = cur.execute(
            "SELECT * FROM TMEP_CRONDETALLE WHERE CRONOGRAMA_ID = ? ORDER BY ORDEN ASC",
            (cron["ID"],),
        ).fetchall()

        stage_dates = {}
        stage_conv = {}
        for det in detalles:
            orden = int(det["ORDEN"])
            conv_flag = (det["CONVALIDACION"] or "").strip().upper()
            if conv_flag == "S" and not include_convalidacion and orden not in explicit_stages:
                cur.execute(
                    "UPDATE TMEP_CRONDETALLE SET FECHA = '', HORA = '', NUMERO_DIAS = NULL WHERE ID = ?",
                    (det["ID"],),
                )
                continue

            ant_orden = int(det["ANTERIOR"] or (orden - 1))
            if orden in explicit_stages:
                st_d = _parse_iso_or_mfc_date(explicit_stages[orden]["fecha"])
                st_h = explicit_stages[orden].get("hora", hora_etapa)
            elif orden == 1:
                st_d = pub_date
                st_h = default_hora
            else:
                base_date, base_hora = stage_dates.get(ant_orden, stage_dates[max(stage_dates.keys())])
                min_val = int(det["MINIMO"] or 1)
                tipo_min = (det["TIPO_MINIMO"] or "D").strip().upper()
                if tipo_min == "D":
                    max_val = int(det["MAXIMO"]) if str(det["MAXIMO"] or "").isdigit() and int(det["MAXIMO"]) > 0 else None
                    add_days = min_val if (max_val and min_val >= max_val) else max(min_val, 1)
                    st_d = next_business_day(base_date, add_days, holidays)
                    if (orden - 1) in stage_dates and stage_conv.get(orden - 1) == conv_flag:
                        prev_branch_next = next_business_day(stage_dates[orden - 1][0], 1, holidays)
                        if st_d < prev_branch_next:
                            st_d = prev_branch_next
                    st_h = hora_etapa
                elif tipo_min in ("H", "M"):
                    bh, bm = [int(x) for x in base_hora.split(":")[:2]]
                    delta_h = min_val if tipo_min == "H" else 1
                    if bh + delta_h <= 19:
                        st_d = base_date
                        st_h = f"{bh + delta_h:02d}:{bm:02d}"
                    else:
                        st_d = next_business_day(base_date, 1, holidays)
                        st_h = "10:00"
                else:
                    st_d = next_business_day(base_date, max(min_val, 1), holidays)
                    st_h = hora_etapa

            stage_dates[orden] = (st_d, st_h)
            stage_conv[orden] = conv_flag
            if orden == 1:
                num_dias = None
            else:
                ref_orden = ant_orden if ant_orden in stage_dates else 1
                num_dias = _count_business_days_between(stage_dates[ref_orden][0], st_d, holidays)
            cur.execute(
                "UPDATE TMEP_CRONDETALLE SET FECHA = ?, HORA = ?, NUMERO_DIAS = ? WHERE ID = ?",
                (st_d.strftime("%Y/%m/%d"), st_h, num_dias, det["ID"]),
            )

        cur.execute(
            "UPDATE TMEP_CRONOGRAMA SET HORA_INICIO = ?, TIPO_SELECCIONADO = 'SN' WHERE ID = ?",
            (default_hora, cron["ID"]),
        )

    # 2. Completar puntajes y metodología de TMEP_VALORACION y TMEP_VALORACION_DET
    val = cur.execute(
        "SELECT * FROM TMEP_VALORACION WHERE REQUERIMIENTO_ID = ? AND TIPO_PLIEGO = ?",
        (req_id, tipo_pliego),
    ).fetchone()
    if val:
        eval_cfg = spec.get("evaluacion_puntaje", {})
        criterios = cur.execute(
            "SELECT * FROM TMEP_VALORACION_DET WHERE VALORACION_ID = ? ORDER BY ID ASC",
            (val["ID"],),
        ).fetchall()

        if tipo_pliego == "PLI.LICBIESER":
            defaults_by_code = {"1": 10, "2": 15, "3": 10, "5": 0, "6": 55, "12": 10}
        elif tipo_pliego == "PLI.LICOBR":
            defaults_by_code = {"1": 10, "2": 20, "5": 0, "6": 55, "8": 5, "14": 10}
        elif tipo_pliego == "PLI.CONCONPUB":
            defaults_by_code = {"1": 20, "2": 40, "4": 25, "11": 10, "10": 5, "5": 0}
        else:
            defaults_by_code = {"1": 10, "2": 15, "3": 5, "5": 0, "6": 55}

        user_scores = {str(k): int(v) for k, v in eval_cfg.get("puntajes_por_codigo", {}).items()}
        friendly_map = {
            "experiencia_general": "1",
            "experiencia_especifica": "2",
            "experiencia_personal_tecnico": "4" if tipo_pliego == "PLI.CONCONPUB" else "3",
            "otros_parametros": "5",
            "oferta_economica": "6",
            "equipo_disponible": "10",
            "metodologia": "11",
        }
        for fk, code in friendly_map.items():
            if fk in eval_cfg:
                user_scores[code] = int(eval_cfg[fk])

        user_metodologia = {str(k): str(v) for k, v in eval_cfg.get("metodologia_por_codigo", {}).items()}
        for fk, code in friendly_map.items():
            if f"metodologia_{fk}" in eval_cfg:
                user_metodologia[code] = str(eval_cfg[f"metodologia_{fk}"])

        default_metodologia = {
            "1": "Se otorgará el máximo puntaje a quien acredite el mayor monto acumulado en experiencia general por encima del requisito mínimo obligatorio, y a los demás oferentes se asignará puntaje directamente proporcional conforme normativa SERCOP.",
            "2": "Se otorgará el máximo puntaje a quien acredite el mayor monto acumulado en experiencia específica por encima del requisito mínimo obligatorio, y a los demás oferentes se asignará puntaje directamente proporcional.",
            "3": "Se evaluará de forma directamente proporcional el monto o tiempo adicional acreditado por el personal técnico clave sobre el mínimo exigido en los requisitos mínimos.",
            "4": "Se evaluará la experiencia adicional acreditada por el personal técnico clave conforme a los criterios de proporcionalidad establecidos en la Codificación de Resoluciones del SERCOP.",
            "5": "Se asignará el puntaje conforme al cumplimiento de los parámetros objetivos definidos por la entidad contratante.",
            "6": "Se otorgará el máximo puntaje a la oferta económica más baja que cumpla los requisitos mínimos, y a las demás ofertas se asignará puntaje inversamente proporcional al precio ofertado.",
            "8": "Asignación proporcional según porcentaje de subcontratación con MYPES y actores de la Economía Popular y Solidaria conforme normativa vigente.",
            "10": "Asignación proporcional según disponibilidad y características de los instrumentos y equipos acreditados.",
            "11": "Evaluación técnica de coherencia, alcance, programación y asignación de recursos del plan de trabajo y metodología propuesta.",
            "12": "Asignación proporcional según el porcentaje de Valor Agregado Ecuatoriano (VAE) declarado y verificado conforme metodología oficial del SERCOP.",
            "14": "Asignación conforme al porcentaje de participación ecuatoriana acreditado según normativa vigente del SERCOP.",
        }

        subtotal_g1 = 0
        total_all = 0
        subtotal_row_id = None
        subtotal_limit = None
        allow_custom_range = bool(eval_cfg.get("permitir_rango_personalizado", False))
        pts_otros = 0

        for c in criterios:
            cod = str(c["CODIGO"])
            if cod == "0":
                subtotal_row_id = c["ID"]
                subtotal_limit = int(c["LIMITE"]) if str(c["LIMITE"] or "").isdigit() else None
                continue
            if c["FIJO"] == "S":
                pts = int(c["VALOR"] or c["MAXIMO"] or 0)
            else:
                pts = user_scores.get(cod, defaults_by_code.get(cod, int(c["MINIMO"] or 0)))
                min_pts = int(c["MINIMO"]) if str(c["MINIMO"] or "").isdigit() else None
                max_pts = int(c["MAXIMO"]) if str(c["MAXIMO"] or "").isdigit() else None
                if not allow_custom_range:
                    if min_pts is not None and pts < min_pts:
                        raise ValueError(
                            f"Puntaje inválido en '{c['NOMBRE']}' (código {cod}): {pts} pts es menor al mínimo de valoracion.xml ({min_pts} pts). "
                            "Si cuenta con Resolución motivada bajo Art. 84 RGLOSNCP, active 'permitir_rango_personalizado': true."
                        )
                    if max_pts is not None and pts > max_pts:
                        raise ValueError(
                            f"Puntaje inválido en '{c['NOMBRE']}' (código {cod}): {pts} pts supera el máximo de valoracion.xml ({max_pts} pts). "
                            "Si cuenta con Resolución motivada bajo Art. 84 RGLOSNCP, active 'permitir_rango_personalizado': true."
                        )
            if cod == "5":
                pts_otros = pts
            msg_pliego = (
                user_metodologia.get(cod)
                or (c["MENSAJE_PLIEGO"] or "").strip()
                or (default_metodologia.get(cod, "") if pts > 0 else "No aplica asignación de puntaje para este parámetro.")
            )
            cur.execute(
                "UPDATE TMEP_VALORACION_DET SET VALOR = ?, MENSAJE_PLIEGO = ? WHERE ID = ?",
                (pts, msg_pliego, c["ID"]),
            )
            if str(c["GRUPO"]) == "1":
                subtotal_g1 += pts
            total_all += pts

        # Poblar subtabla TMEP_VALORACION_OTR si existen subcriterios de "Otros parámetros resueltos por la entidad"
        cur.execute("DELETE FROM TMEP_VALORACION_OTR WHERE VALORACION_ID = ?", (val["ID"],))
        det_otros = eval_cfg.get("detalle_otros_parametros", [])
        if pts_otros > 0 and not det_otros:
            det_otros = [
                {
                    "nombre": "Parámetro adicional resuelto por la entidad contratante",
                    "valor": pts_otros,
                    "descripcion": user_metodologia.get("5") or default_metodologia["5"],
                    "codigo_soce": "",
                }
            ]
        if det_otros:
            sum_otros = sum(int(x["valor"]) for x in det_otros)
            if sum_otros != pts_otros:
                raise ValueError(
                    f"La suma de 'detalle_otros_parametros' ({sum_otros} pts) no coincide con 'otros_parametros' ({pts_otros} pts)."
                )
            for idx_o, o_it in enumerate(det_otros):
                cur.execute(
                    """INSERT INTO TMEP_VALORACION_OTR (
                        VALORACION_ID, NUMERO, NOMBRE, DESCRIPCION, CODIGO_SOCE, VALOR
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        val["ID"],
                        int(o_it.get("numero", 0)),
                        o_it["nombre"],
                        o_it.get("descripcion", ""),
                        o_it.get("codigo_soce", ""),
                        int(o_it["valor"]),
                    ),
                )

        if subtotal_row_id is not None:
            if subtotal_limit is not None and subtotal_g1 != subtotal_limit:
                raise ValueError(
                    f"El Subtotal del Grupo 1 suma {subtotal_g1} puntos, pero valoracion.xml del SERCOP exige exactamente {subtotal_limit} puntos."
                )
            cur.execute(
                "UPDATE TMEP_VALORACION_DET SET VALOR = ? WHERE ID = ?",
                (subtotal_g1, subtotal_row_id),
            )

        peso_tec = int(eval_cfg.get("peso_oferta_tecnica", 80 if tipo_pliego == "PLI.CONCONPUB" else 0))
        peso_eco = int(eval_cfg.get("peso_oferta_economica", 20 if tipo_pliego == "PLI.CONCONPUB" else 0))
        cur.execute(
            """UPDATE TMEP_VALORACION
               SET TOTAL = ?, SUBTOTAL = ?, PESO_OFERTA_TECNICA = ?, PESO_OFERTA_ECONOMICA = ?
               WHERE ID = ?""",
            (total_all, subtotal_g1, peso_tec or None, peso_eco or None, val["ID"]),
        )

    conn.commit()
    conn.close()


class EphemeralMfcServer:
    """Levanta Apache 2.4 + PHP 5.6 aislado (vía Bubblewrap nativo o Docker efímero) sobre un puerto libre."""

    def __init__(
        self,
        engine: str,
        rootfs: str,
        app_htdocs_template: str,
        sandbox_dir: str,
        docker_image: str = "ushay-mfc-entidades:1.17.0",
    ):
        self.engine = engine
        self.rootfs = rootfs
        self.app_htdocs_template = app_htdocs_template
        self.sandbox_dir = sandbox_dir
        self.docker_image = docker_image
        self.port = find_free_port()
        self.proc = None
        self.container_name = f"mfc-compile-{uuid.uuid4().hex[:10]}"
        self.base_url = f"http://127.0.0.1:{self.port}/mfc-cliente/web"

    def __enter__(self):
        for d in (
            "cache",
            "run",
            "apache-logs",
            "logs",
            "uploads/documents/calificacion",
            "uploads/documents/ofertas",
            "uploads/documents/pac",
            "uploads/documents/pliegos",
        ):
            os.makedirs(os.path.join(self.sandbox_dir, d), exist_ok=True)
        for lf in ("prod.log", "dev.log", "Mfc-Cliente.log"):
            open(os.path.join(self.sandbox_dir, "logs", lf), "a").close()

        db_file = os.path.join(self.sandbox_dir, "db", "mfc.db")
        if os.path.exists(db_file):
            c_chk = sqlite3.connect(db_file)
            c_chk.execute("DELETE FROM TMEP_CHK_ARCH")
            c_chk.commit()
            c_chk.close()

        if self.engine == "native":
            cmd = [
                "bwrap",
                "--die-with-parent",
                "--ro-bind", self.rootfs, "/",
                "--proc", "/proc",
                "--dev", "/dev",
                "--tmpfs", "/tmp",
            ]
            if os.path.isdir(os.path.join(self.rootfs, "var/lib/php/sessions")):
                cmd.extend(["--tmpfs", "/var/lib/php/sessions"])
            cmd.extend([
                "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
                "--ro-bind-try", "/etc/hosts", "/etc/hosts",
                "--ro-bind-try", "/etc/ssl/certs", "/etc/ssl/certs",
                "--ro-bind", self.app_htdocs_template, "/var/www/htdocs",
                "--bind", self.sandbox_dir, "/data",
                "--bind", os.path.join(self.sandbox_dir, "run"), "/run/apache2",
                "--bind", os.path.join(self.sandbox_dir, "apache-logs"), "/var/log/apache2",
                "--setenv", "PATH", "/usr/sbin:/usr/bin:/sbin:/bin",
                "--setenv", "TZ", "America/Guayaquil",
                "--setenv", "MFC_PORT", str(self.port),
                "/usr/sbin/apache2", "-f", "/etc/apache2/mfc-httpd.conf", "-DFOREGROUND",
            ])
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cmd = [
                "docker", "run", "--rm", "-d",
                "--name", self.container_name,
                "-p", f"127.0.0.1:{self.port}:6012",
                "-e", f"PUID={os.getuid()}",
                "-e", f"PGID={os.getgid()}",
                "-e", "TZ=America/Guayaquil",
                "-v", f"{self.sandbox_dir}:/data",
                self.docker_image,
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{self.base_url}/", timeout=2) as r:
                    if r.status == 200:
                        return self
            except Exception:
                time.sleep(0.1)
        self.close()
        raise RuntimeError(f"No se pudo iniciar la instancia efímera de Apache/MFC ({self.engine}).")

    def close(self):
        if self.engine == "native":
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        else:
            subprocess.run(
                ["docker", "rm", "-f", self.container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def parse_validation_errors(html_text: str) -> list:
    if "La información se encuentra validada, puede continuar" in html_text:
        return []
    errors = []
    clean = re.sub(r"\s+", " ", html_text)
    for m in re.finditer(r"<li>(.*?)</li>", clean):
        item = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        if item and not any(
            nav in item
            for nav in (
                "Asistencia Técnica",
                "Manuales",
                "Videos",
                "Preguntas Frecuentes",
                "Informe de Logs del Sistema",
            )
        ):
            errors.append(html.unescape(item))
    return errors


# Columnas donde el *.orm.xml del cliente MFC declara type="decimal" pero en PostgreSQL del SOCE
# son VARCHAR (verificado contra pliegos reales aceptados por SOCE).
_ORM_CLIENT_STRING_OVERRIDES = {
    ("TMEP_CONTRATACIONES", "CAT_PLIEGO_ID"),
    ("TMEP_INDICEPATRIMONIO", "MEDIO"),
}

# Columnas numéricas cifradas con Rijndael-128 (Base64 URL-safe) exclusivamente en PLI.SUBINV.
_SIE_ENCRYPTED_COLS = {
    ("TMEP_PAC_SOCE", "COSTO_UNITARIO"),
    ("TMEP_PAC_SOCE", "COSTO_TOTAL"),
    ("TMEP_MAT_PRES_REF", "PRU"),
    ("TMEP_MAT_PRES_REF", "PRT"),
    ("TMEP_REQUERIMIENTOS", "PRT"),
    ("TMEP_PLIEGOS", "PRESUPUESTO_REFERENCIAL_NUMEROS"),
    ("TMEP_ESPE_TECNICAS", "PRECIO_REF_UNITARIO"),
    ("TMEP_ESPE_TECNICAS", "PRECIO_REF_SUBTOTAL"),
    ("TMEP_PRESUPUESTO", "PRECIO_TOTAL"),
    ("TMEP_PRESUPUESTO_DET", "PRECIO_VALOR_UNI"),
    ("TMEP_PRESUPUESTO_DET", "PRECIO_VALOR_GLO"),
}

# Esquema mínimo integrado de respaldo para columnas críticas PostgreSQL del Portal SOCE.
_BUILTIN_POSTGRES_COLUMN_TYPES = {
    "TMEP_ESPE_TEC_VT": {
        "ID": "integer",
        "ESPECIFICACION_ID": "integer",
        "TIEMPO_VIDA_UTIL": "integer",
        "RECOMPRA": "boolean",
        "REPOSICION_TEMPORAL": "boolean",
        "MANTENIMIENTO_CORR": "boolean",
        "MANTENIMIENTO_PREV": "boolean",
        "GARANTIA_TEC_FAB": "string",
        "GARANTIA_TEC_VU": "string",
    },
    "TMEP_MAT_PRES_REF": {
        "ID": "integer",
        "REQUERIMIENTO_ID": "integer",
        "PARTIDA_PRESUPUESTARIA": "boolean",
        "VALOR_PAC": "decimal",
        "ORDEN": "integer",
    },
    "TMEP_INDICEPATRIMONIO": {
        "ID": "integer",
        "PLIEGOS_ID": "integer",
        "VALOR": "decimal",
        "ORDEN": "integer",
        "INDICADOR": "decimal",
    },
}

_ORM_SCHEMA_CACHE = {}


def _load_mfc_orm_schema(orm_src_dir: str = "") -> dict:
    cache_key = orm_src_dir or "__builtin__"
    if cache_key in _ORM_SCHEMA_CACHE:
        return _ORM_SCHEMA_CACHE[cache_key]

    schema = {t: {c: {"type": tp, "length": None} for c, tp in cols.items()} for t, cols in _BUILTIN_POSTGRES_COLUMN_TYPES.items()}
    if orm_src_dir and os.path.isdir(orm_src_dir):
        for root_dir, _, files in os.walk(orm_src_dir):
            for fname in files:
                if not fname.endswith(".orm.xml"):
                    continue
                tree = ET.parse(os.path.join(root_dir, fname))
                for ent in tree.getroot():
                    if not ent.tag.endswith("entity"):
                        continue
                    tname = ent.attrib.get("table", "").upper()
                    if not tname:
                        continue
                    tcols = schema.setdefault(tname, {})
                    for ch in ent:
                        tag = ch.tag.split("}")[-1]
                        if tag in ("id", "field"):
                            col = ch.attrib.get("column", ch.attrib.get("name", "")).upper()
                            ctype = "string" if (tname, col) in _ORM_CLIENT_STRING_OVERRIDES else ch.attrib.get("type", "string")
                            # TIEMPO_VIDA_UTIL en ORM es string pero en PostgreSQL/negocio debe ser entero limpio
                            if (tname, col) == ("TMEP_ESPE_TEC_VT", "TIEMPO_VIDA_UTIL"):
                                ctype = "integer"
                            tcols[col] = {
                                "type": ctype,
                                "length": ch.attrib.get("length"),
                            }
    _ORM_SCHEMA_CACHE[cache_key] = schema
    return schema


def validate_proceso_xml_postgres_types(xml_raw: str, orm_src_dir: str = "") -> dict:
    """
    Valida que todas las celdas de `proceso.xml` cumplan estrictamente con los tipos
    de datos PostgreSQL del Portal SOCE (`boolean`, `integer`, `decimal`), previniendo
    excepciones `SQLSTATE[22P02]: Invalid text representation` al subir el `.ushay`.
    """
    schema = _load_mfc_orm_schema(orm_src_dir)
    root = ET.fromstring(xml_raw.encode("latin1"))

    is_subinv = False
    for req_row in root.findall("./TABLE[@NAME='TMEP_REQUERIMIENTOS']/ROW"):
        tp_node = req_row.find("TIPO_PLIEGO")
        if tp_node is not None and tp_node.text:
            tp_val = base64.b64decode(tp_node.text.strip()).decode("latin1").strip()
            if tp_val == "PLI.SUBINV":
                is_subinv = True

    violations = []
    checked_cells = 0
    checked_tables = 0

    for tbl in root.findall("TABLE"):
        tname = tbl.attrib.get("NAME", "").upper()
        tcols = schema.get(tname, {})
        checked_tables += 1
        for r_idx, row in enumerate(tbl.findall("ROW"), 1):
            for cell in row:
                col = cell.tag.upper()
                b64 = (cell.text or "").strip()
                if not b64:
                    continue
                val = base64.b64decode(b64).decode("utf-8", errors="replace")
                if val == "":
                    continue
                checked_cells += 1

                if (tname, col) == ("TMEP_INDICEPATRIMONIO", "DESCRIPCION") and len(val) > 1:
                    violations.append(
                        f"{tname}[{r_idx}].{col}: longitud {len(val)} excede varchar(1) de PostgreSQL ({val[:50]!r})"
                    )
                    continue

                cinfo = tcols.get(col)
                if not cinfo:
                    continue
                if is_subinv and (tname, col) in _SIE_ENCRYPTED_COLS:
                    continue

                ctype = cinfo["type"]
                if ctype == "boolean":
                    if val not in ("0", "1", "true", "false", "t", "f"):
                        violations.append(
                            f"{tname}[{r_idx}].{col} (boolean): valor inválido para PostgreSQL -> {val[:80]!r}"
                        )
                elif ctype in ("integer", "smallint", "bigint"):
                    # SQLite exporta INSTITUCION_ID como '1.0' en TMEP_CONTRATACIONES cuando la columna tiene afinidad REAL
                    if (tname, col) == ("TMEP_CONTRATACIONES", "INSTITUCION_ID") and re.fullmatch(r"\d+\.0", val):
                        continue
                    if not re.fullmatch(r"-?\d+", val):
                        violations.append(
                            f"{tname}[{r_idx}].{col} ({ctype}): valor inválido para PostgreSQL -> {val[:80]!r}"
                        )
                elif ctype in ("decimal", "float"):
                    if not re.fullmatch(r"-?\d+(\.\d+)?", val):
                        violations.append(
                            f"{tname}[{r_idx}].{col} ({ctype}): valor inválido para PostgreSQL -> {val[:80]!r}"
                        )

    if violations:
        raise RuntimeError(
            "Validación estricta PostgreSQL SOCE falló en proceso.xml (evitando SQLSTATE[22P02]):\n  - "
            + "\n  - ".join(violations)
        )
    return {"tables_checked": checked_tables, "non_empty_cells_checked": checked_cells}


def verify_ushay_integrity(ushay_path: str, expected_integridad: str, orm_src_dir: str = "") -> dict:
    raw = open(ushay_path, "rb").read()
    if b"sercop" not in raw[:120]:
        raise RuntimeError("El archivo generado no contiene la firma cabecera 'info.ushay:...sercop'.")
    header, zip_bytes = raw.split(b"sercop", 1)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        if "proceso.xml" not in names or "zip.info" not in names:
            raise RuntimeError(f"ZIP interno incompleto: {names}")
        zip_info = zf.read("zip.info").decode("ascii")
        task_code = zip_info[0]
        expected_hashes = sorted(set(base64.b64decode(zip_info[1:]).decode("ascii").split()))
        actual_hashes = sorted(
            set(hashlib.md5(zf.read(n)).hexdigest() for n in names if n != "zip.info")
        )
        if expected_hashes != actual_hashes:
            raise RuntimeError(
                f"Descuadre MD5 en zip.info: esperado={expected_hashes}, real={actual_hashes}"
            )

        xml_raw = zf.read("proceso.xml").decode("latin1")
        m_int = re.search(r"<INTEGRIDAD>(.*?)</INTEGRIDAD>", xml_raw)
        if not m_int:
            raise RuntimeError("No se encontró el nodo <INTEGRIDAD> en proceso.xml")
        actual_int = base64.b64decode(m_int.group(1)).decode("ascii")
        if expected_integridad and actual_int != expected_integridad:
            raise RuntimeError(
                f"Huella INTEGRIDAD no coincide con oficial: {actual_int} != {expected_integridad}"
            )

        pg_audit = validate_proceso_xml_postgres_types(xml_raw, orm_src_dir=orm_src_dir)

        return {
            "header": header.decode("ascii", errors="replace"),
            "task_code": task_code,
            "inner_files": names,
            "md5_count": len(actual_hashes),
            "integridad_sha512": actual_int,
            "postgres_type_audit": pg_audit,
            "size_bytes": len(raw),
        }


def import_ushay_into_live_ui(ushay_path: str, live_url: str, descripcion_interna: str) -> str:
    """Importa el archivo .ushay compilado hacia la interfaz web activa."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    opener.open(f"{live_url}/", timeout=5).read()
    carga_html = opener.open(f"{live_url}/pliegos/carga/contratacion", timeout=5).read().decode("utf-8", errors="replace")
    m_tok = re.search(r'name="token"\s+value="([^"]+)"', carga_html) or re.search(r"token\s*:\s*['\"]([^'\"]+)['\"]", carga_html)
    token = m_tok.group(1) if m_tok else "1"

    boundary = f"----MfcBoundary{uuid.uuid4().hex}"
    fname = os.path.basename(ushay_path)
    file_bytes = open(ushay_path, "rb").read()

    body = io.BytesIO()
    body.write(f"--{boundary}\r\n".encode())
    body.write(b'Content-Disposition: form-data; name="token"\r\n\r\n')
    body.write(f"{token}\r\n".encode())
    body.write(f"--{boundary}\r\n".encode())
    body.write(f'Content-Disposition: form-data; name="FileInput-{token}"; filename="{fname}"\r\n'.encode())
    body.write(b"Content-Type: application/octet-stream\r\n\r\n")
    body.write(file_bytes)
    body.write(f"\r\n--{boundary}--\r\n".encode())

    req_up = urllib.request.Request(
        f"{live_url}/pliegos/creacion/subida",
        data=body.getvalue(),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    up_resp = json.loads(opener.open(req_up, timeout=15).read().decode("utf-8"))

    form_data = urllib.parse.urlencode(
        {
            "data[reusar]": "false",
            "data[descripcion]": descripcion_interna,
        }
    ).encode("utf-8")
    req_save = urllib.request.Request(
        f"{live_url}/pliegos/creacion/pliego",
        data=form_data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    save_resp = json.loads(opener.open(req_save, timeout=15).read().decode("utf-8"))
    msg_clean = re.sub(r"<[^>]+>", " ", save_resp.get("response", "")).strip()
    return f"Subida={up_resp.get('pSubidas')}/{up_resp.get('pTotal')} | Resultado='{msg_clean}'"


def compile_pliego(
    spec_path: str,
    output_dir: str,
    mfc_data_dir: str,
    import_to_ui: bool = False,
    live_url: str = "http://localhost:6012/mfc-cliente/web",
    requested_engine: str = "auto",
    docker_image: str = "ushay-mfc-entidades:1.17.0",
    auto_split_grouped: bool = True,
) -> dict:
    t0 = time.time()
    spec = _sanitize_spec_recursive(json.load(open(spec_path, "r", encoding="utf-8")))
    engine = detect_engine(mfc_data_dir, requested_engine)

    rootfs = os.path.join(mfc_data_dir, "runtime", "rootfs")
    app_htdocs = os.path.join(mfc_data_dir, "app", "htdocs")
    seed_db = os.path.join(mfc_data_dir, "app", "seed", "db", "mfc.db")
    live_db = os.path.join(mfc_data_dir, "db", "mfc.db")
    live_xml = os.path.join(mfc_data_dir, "xml")

    if engine == "native" and (not os.path.isdir(rootfs) or not os.path.isdir(app_htdocs)):
        raise RuntimeError(
            f"No se encontró el runtime nativo de mfc-entidades en {mfc_data_dir}. "
            "Ejecute './install.sh' primero o use '--engine docker'."
        )

    os.makedirs(output_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mfc_compile_") as sandbox_dir:
        os.makedirs(os.path.join(sandbox_dir, "db"), exist_ok=True)
        os.makedirs(os.path.join(sandbox_dir, "uploads", "documents"), exist_ok=True)

        if engine == "native":
            shutil.copy2(seed_db, os.path.join(sandbox_dir, "db", "mfc.db"))
            shutil.copytree(live_xml, os.path.join(sandbox_dir, "xml"))
            carga_ctrl = os.path.join(
                app_htdocs,
                "mfc-cliente/src/Incop/Mfc/PliegosBundle/Controller/CargaArchivosController.php",
            )
            m_hash = re.search(
                r"LINUX_OFFICIAL_INTEGRIDAD \*/ \$integridad = '([0-9a-f]{128})'",
                open(carga_ctrl).read(),
            )
            expected_integridad = m_hash.group(1) if m_hash else ""
        else:
            if os.path.isdir(live_xml):
                shutil.copytree(live_xml, os.path.join(sandbox_dir, "xml"))
            expected_integridad = extract_seed_from_docker(docker_image, sandbox_dir)

        # Copiar entidad contratante y PAC en modo SOLO LECTURA desde la BD principal
        copy_readonly_entity_and_pac(live_db, os.path.join(sandbox_dir, "db", "mfc.db"))

        # Copiar logo institucional si existe
        conn_tmp = sqlite3.connect(os.path.join(sandbox_dir, "db", "mfc.db"))
        row_logo = conn_tmp.execute("SELECT LOGO_PATH FROM TMEP_INSTITUCIONES LIMIT 1").fetchone()
        conn_tmp.close()
        if row_logo and row_logo[0]:
            src_logo = os.path.join(mfc_data_dir, "uploads", "documents", row_logo[0])
            if os.path.isfile(src_logo):
                shutil.copy2(src_logo, os.path.join(sandbox_dir, "uploads", "documents", row_logo[0]))

        # Poblar SQLite del sandbox con desglose atómico de sub-ítems
        contra_id, subitems_audit = populate_sqlite_pliego(
            sandbox_dir=sandbox_dir,
            spec=spec,
            engine=engine,
            rootfs=rootfs,
            app_htdocs=app_htdocs,
            docker_image=docker_image,
            auto_split_grouped=auto_split_grouped,
        )

        tipo_compra = spec["proceso"].get(
            "tipo_compra", TIPO_PLIEGO_MAP[spec["proceso"]["tipo_contratacion"].upper()][0]
        ).upper()

        # Levantar servidor Apache + Symfony efímero aislado
        with EphemeralMfcServer(engine, rootfs, app_htdocs, sandbox_dir, docker_image) as srv:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

            # 1. Hidratar sesión Symfony y calcular umbral VAE, Cronograma, Patrimonio y Valoración
            opener.open(f"{srv.base_url}/", timeout=5).read()
            opener.open(f"{srv.base_url}/pliegos/edicion/{contra_id}/0", timeout=5).read()
            opener.open(f"{srv.base_url}/pliegos/datosGenerales", timeout=5).read()
            if tipo_compra in ("BIE", "OBR"):
                opener.open(f"{srv.base_url}/pliegos/tdr/especificaciones", timeout=5).read()
            opener.open(f"{srv.base_url}/pliegos/cronograma", timeout=5).read()
            rm_html = opener.open(f"{srv.base_url}/pliegos/requisitosMinimos", timeout=5).read().decode("utf-8", errors="replace")
            m_rm_tok = re.search(
                r'name="incop_mfc_pliegosbundle_tmeprequisitosminimos\[_token\]"\s+value="([^"]+)"',
                rm_html,
            )
            obs_int = spec.get("requisitos_minimos", {}).get(
                "observacion_integridad_oferta",
                "La integridad de la oferta consiste en la verificación de la presentación de los formularios y requisitos mínimos previstos en el pliego, firmados electrónicamente.",
            )
            rm_post = {
                "accion": "validar",
                "incop_mfc_pliegosbundle_tmeprequisitosminimos[observacionIntegridadOferta]": obs_int,
            }
            if m_rm_tok:
                rm_post["incop_mfc_pliegosbundle_tmeprequisitosminimos[_token]"] = m_rm_tok.group(1)
            opener.open(
                urllib.request.Request(
                    f"{srv.base_url}/pliegos/requisitosMinimos",
                    data=urllib.parse.urlencode(rm_post).encode("utf-8"),
                    method="POST",
                ),
                timeout=5,
            ).read()
            opener.open(f"{srv.base_url}/pliegos/evaluacion/ofertas", timeout=5).read()

            # 2. Completar fechas calculadas del Cronograma y matriz de 100 puntos de Valoración
            populate_cronograma_and_valoracion_sqlite(sandbox_dir, contra_id, spec)

            # 3. Ejecutar Compuerta de Validación Oficial del SERCOP (/pliegos/validacion)
            val_html = opener.open(f"{srv.base_url}/pliegos/validacion", timeout=10).read().decode("utf-8", errors="replace")
            val_errors = parse_validation_errors(val_html)
            if val_errors:
                raise ValueError(
                    "El motor oficial de validación del SERCOP rechazó el pliego:\n  - "
                    + "\n  - ".join(val_errors)
                )

            # 4. Exportar archivo oficial .ushay (/pliegos/archivos/zip/G)
            cod_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", spec["proceso"].get("codigo_proceso", "pliego"))
            resp_ushay = opener.open(f"{srv.base_url}/pliegos/archivos/zip/G", timeout=20)
            cd_header = resp_ushay.headers.get("Content-Disposition", "")
            m_fn = re.search(r"filename=([^;]+)", cd_header)
            official_fn = m_fn.group(1).strip() if m_fn else "contratacion.ushay"
            ext = ".zip" if official_fn.endswith(".zip") else ".ushay"
            ushay_out = os.path.join(output_dir, f"{cod_slug}_{official_fn}")
            with open(ushay_out, "wb") as f:
                f.write(resp_ushay.read())

            orm_src_dir = os.path.join(app_htdocs, "mfc-cliente", "src") if os.path.isdir(app_htdocs) else ""
            ushay_audit = (
                verify_ushay_integrity(ushay_out, expected_integridad, orm_src_dir=orm_src_dir)
                if ext == ".ushay"
                else {"size_bytes": os.path.getsize(ushay_out)}
            )

            # 5. Generar Reportes PDF Oficiales del SERCOP (TCPDF)
            pdfs = {}
            report_targets = [
                ("pliego_condiciones_particulares", f"{srv.base_url}/reporte/pliego", f"{cod_slug}_Pliego_Oficial.pdf"),
                ("partidas_pac", f"{srv.base_url}/reporte/pliego/ush_pliegos_lista_pacs", f"{cod_slug}_Partidas_PAC.pdf"),
            ]
            if tipo_compra in ("BIE", "OBR"):
                report_targets.append(
                    ("especificaciones_tecnicas", f"{srv.base_url}/reporte/pliego/ush_pliegos_et", f"{cod_slug}_Especificaciones_Tecnicas.pdf")
                )
            else:
                report_targets.append(
                    ("terminos_referencia", f"{srv.base_url}/reporte/pliego/ush_pliegos_tdr", f"{cod_slug}_Terminos_Referencia.pdf")
                )

            for key, rurl, rname in report_targets:
                pdf_bytes = opener.open(rurl, timeout=20).read()
                eof_idx = pdf_bytes.rfind(b"%%EOF")
                if pdf_bytes.startswith(b"%PDF") and eof_idx != -1:
                    pdf_bytes = pdf_bytes[: eof_idx + 5] + b"\n"
                if pdf_bytes.startswith(b"%PDF"):
                    p_out = os.path.join(output_dir, rname)
                    with open(p_out, "wb") as pf:
                        pf.write(pdf_bytes)
                    pdfs[key] = p_out

    ui_import_status = None
    if import_to_ui:
        desc_ui = spec["proceso"].get("descripcion_interna", spec["proceso"]["objeto_contratacion"][:100])
        ui_import_status = import_ushay_into_live_ui(ushay_out, live_url, desc_ui)

    elapsed = round(time.time() - t0, 2)
    return {
        "status": "OK",
        "engine": engine,
        "elapsed_seconds": elapsed,
        "codigo_proceso": spec["proceso"].get("codigo_proceso"),
        "ushay_file": ushay_out,
        "ushay_audit": ushay_audit,
        "sub_items_audit": subitems_audit,
        "pdf_reports": pdfs,
        "ui_import": ui_import_status,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="mfc-entidades compile",
        description="Compila un expediente JSON a archivo .ushay 100% válido + PDFs oficiales del SERCOP en ~5 segundos.",
    )
    parser.add_argument("input_json", help="Ruta al archivo JSON de definición del pliego")
    parser.add_argument("-o", "--output-dir", default="./salida_mfc", help="Carpeta donde guardar el .ushay y los PDFs")
    parser.add_argument(
        "--mfc-data-dir",
        default=os.environ.get("MFC_DATA_DIR", os.path.expanduser("~/.local/share/mfc-entidades")),
        help="Directorio de datos/runtime de mfc-entidades",
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "native", "docker"],
        default="auto",
        help="Motor efímero de compilación (por defecto detecta 'native' bwrap o 'docker')",
    )
    parser.add_argument(
        "--no-auto-split",
        action="store_true",
        help="Desactiva la separación automática de pares 'Parámetro: Valor; ...' agrupados en una celda",
    )
    parser.add_argument(
        "--import-to-ui",
        action="store_true",
        help="Importar automáticamente el .ushay generado hacia la interfaz web activa en localhost:6012",
    )
    parser.add_argument(
        "--live-url",
        default=f"http://localhost:{os.environ.get('MFC_PORT', '6012')}/mfc-cliente/web",
        help="URL de la instancia MFC activa (usada solo con --import-to-ui)",
    )
    args = parser.parse_args()

    try:
        result = compile_pliego(
            spec_path=args.input_json,
            output_dir=args.output_dir,
            mfc_data_dir=args.mfc_data_dir,
            import_to_ui=args.import_to_ui,
            live_url=args.live_url,
            requested_engine=args.engine,
            auto_split_grouped=not args.no_auto_split,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except Exception as e:
        print(f"ERROR COMPILANDO PLIEGO:\n{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
