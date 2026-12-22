---
name: mfc-pliego
description: Compila pliegos oficiales del Módulo Facilitador de la Contratación Pública - Entidades (SERCOP MFC v1.16.0) en Linux directamente desde un archivo JSON estructurado en ~5 segundos mediante `mfc-entidades compile`, sin usar navegador ni clics manuales. Genera el archivo criptográfico `.ushay` 100% compatible con el Portal SOCE (huella SHA-512 oficial de Windows v1.16.0, cifrado Rijndael-128 de presupuesto en Subasta Inversa y manifiesto MD5 `zip.info`) junto con los reportes PDF oficiales en TCPDF. Aplica automáticamente el desglose atómico de sub-ítems (`1.1`, `1.2`, `1.3`...) para facilitar la calificación Cumple/No Cumple en USHAY. Úsalo cuando el usuario pida "generar pliego ushay", "compilar pliego MFC", "crear archivo .ushay", "pasar especificaciones/TDR a pliego SERCOP" o "armar pliego de subasta/licitación/consultoría".
license: MIT
metadata:
  author: ushay-entidades-linux
  version: "1.1.2"
---

# SERCOP MFC Entidades (Linux) — Compilador CLI de Pliegos (`.ushay` + PDFs)

Permite a agentes de IA y usuarios de Linux compilar expedientes completos de contratación pública del Ecuador en **~5 segundos** (`~220x` más rápido que automatizar un navegador pantalla por pantalla), ejecutando **el 100% de las validaciones oficiales de Symfony (`ValidacionController`)**, el exportador `.ushay` oficial y el motor TCPDF del propio SERCOP dentro de un sandbox efímero aislado (`bubblewrap` `--ro-bind` o Docker).

---

## Reglas de Oro para Agentes IA

1. **PROHIBIDO AGRUPAR SUB-ÍTEMS EN UNA SOLA CELDA (Regla de Calificación USHAY):**
   - En el sistema USHAY (`Ofertas` y `Calificación`), cada fila de `TMEP_ESPE_TEC_DET` (`1.1`, `1.2`, `1.3`, ..., `1.N`) genera una fila individual en el formulario del oferente y una casilla individual **`Cumple / No Cumple`** para la Comisión Técnica (`TmoaFormOferBienServ`).
   - **Nunca** agrupes varios requisitos técnicos en un solo bloque por subsistema (ej. *MAL:* `"caracteristica": "MOTOR", "requisito": "4 tiempos diésel; 4400 cc; 100 HP; 410 Nm"`). Eso vuelve muy difícil ofertar y calificar.
   - **Hazlo siempre atómico (1 fila por parámetro o componente):** Usa `grupos_sub_items` (`[{"grupo": "MOTOR", "sub_items": [{"caracteristica": "Potencia neta", "requisito": "Mínimo 100 HP"}, ...]}]`) o filas individuales en `sub_items`. Con `mfc-entidades compile`, insertar **150 sub-ítems atómicos toma 2 milisegundos** y el compilador los aplana automáticamente como `1.1 MOTOR - Potencia neta`, `1.2 MOTOR - Torque máximo`, etc.
   - Si un ítem incluye accesorios, repuestos, entregables o presentaciones cuantificables, incluye `"cantidad"` y `"unidad"` en el sub-ítem para habilitar las columnas `Cantidad` y `Unidad` del desglose técnico.
2. **Precios y presupuestos SIEMPRE SIN IVA:**
   - La suma `Σ(cantidad × precio_unitario)` de `especificaciones_tecnicas` (o `presupuesto_servicio`) debe coincidir al centavo con `monto_comprometido` de `partidas_pac` y no exceder `valor_pac`.
3. **Código de proceso con secuencial numérico:**
   - El sufijo posterior al año (`2026-`) debe ser numérico (`LICBS-GAD-2026-00001`, `SIE-GAD-2026-001`).
4. **Separación estricta `Cumple / No Cumple` vs `Por Puntaje` (Art. 265 RGLOSNCP):**
   - `requisitos_minimos.otros_parametros` (`TMEP_OTROSPARAMETROS`) genera filas en la tabla descalificante **`4.1.9 Cumple / No Cumple`** de Fase 1: coloca ahí **únicamente** compromisos mínimos obligatorios.
   - Los subcriterios opcionales puntuables de Fase 2 (ej. localidad, mejoras técnicas MVD) deben ir **exclusivamente** en `evaluacion_puntaje.detalle_otros_parametros` (`TMEP_VALORACION_OTR`: `[{"nombre", "valor", "descripcion"}]`), **nunca** duplicados en `requisitos_minimos.otros_parametros`.
   - El compilador valida estrictamente en Python los rangos `MINIMO`, `MAXIMO` y `LIMITE` de `valoracion.xml` (cerrando el punto ciego en PHP de `ValidacionController`), salvo que exista resolución motivada bajo `Art. 84 RGLOSNCP` y se active explícitamente `"permitir_rango_personalizado": true`.
   - El compilador sanitiza automáticamente `<`, `>`, `<=` y `>=` a prosa Latin-1 compatible con la fuente `helvetica` de TCPDF para evitar tablas truncadas o glifos `?` en los PDFs.
5. **Tipado estricto PostgreSQL del Portal SOCE (`TMEP_ESPE_TEC_VT`, `TMEP_MAT_PRES_REF`, `TMEP_INDICEPATRIMONIO`):**
   - Aunque SQLite local permite cadenas arbitrarias en columnas `BOOLEAN` o `NUMERIC`, el Portal SOCE inserta `proceso.xml` en **PostgreSQL (`mfc.tmep_*`)** y lanza `SQLSTATE[22P02]` si recibe texto descriptivo en campos booleanos o decimales.
   - En `datos_vigencia_tecnologica`, `recompra`, `reposicion_temporal`, `mantenimiento_preventivo` y `mantenimiento_correctivo` son casillas booleanas (`true` / `false`, exportadas como `'1'` / `'0'`), `tiempo_vida_util_anios` es entero (`5`), y únicamente `garantia_tecnica_fabricante` y `garantia_tecnica_vida_util` admiten texto libre. El compilador sanea entradas legadas y ejecuta automáticamente `validate_proceso_xml_postgres_types()` contra los 81 `*.orm.xml` de Doctrine antes de entregar el `.ushay`.
6. **Modo aislado por defecto (cero interferencia con `:6012`):**
   - `mfc-entidades compile` corre en un sandbox temporal `/tmp/mfc_compile_*` leyendo `mfc.db` en modo solo lectura (`?mode=ro`). Pasa `--import-to-ui` únicamente si el usuario solicita explícitamente ver el pliego cargado dentro de su ventana web local `http://localhost:6012`.

---

## Comandos CLI

```bash
# 1. Compilar expediente JSON en modo aislado (genera .ushay + 3 PDFs oficiales en ~5s)
mfc-entidades compile expediente.json -o ./salida_pliego

# 2. Compilar e importar automáticamente a la bandeja web activa en http://localhost:6012
mfc-entidades compile expediente.json -o ./salida_pliego --import-to-ui
```

---

## Plantillas de Referencia en el Repositorio

Revisa la carpeta `examples/` de `ushay-entidades-linux`:
- `examples/licitacion_maquinaria_vt_subitems.json` — Licitación de Bienes (`BIE.LCT`) con Vigencia Tecnológica, `grupos_sub_items` (27 sub-ítems atómicos + kit con `cantidad` y `unidad`), índices financieros, equipo mínimo, personal técnico, experiencia y matriz sobre 100 puntos.
- `examples/subasta_inversa_bienes.json` — Subasta Inversa Electrónica (`BIE.SIE`) con `sub_items` atómicos y cifrado Rijndael-128 del presupuesto referencial en `.ushay`.
- `examples/servicio_terminos_referencia.json` — Contratación de Servicios (`SER.LCT`) con Términos de Referencia (`tdr`) y presupuesto por rubros (`presupuesto_servicio`).

---

## Tipos de Contratación Soportados (`proceso.tipo_contratacion`)

- **Subasta Inversa Electrónica:** `BIE.SIE` (Bienes), `SER.SIE` (Servicios), `FAR.SIE` (Fármacos) -> `PLI.SUBINV`
- **Licitación:** `BIE.LCT` (Bienes), `SER.LCT` (Servicios), `SEG.LCTS` (Seguridad), `OBR.LCT` (Obras)
- **Cotización:** `BIE.COT`, `SER.COT`, `OBR.COT`
- **Menor Cuantía:** `BIE.MEC`, `SER.MEC`, `OBR.MEC`
- **Consultoría:** `CON.CP` (Concurso Público), `CON.LIC` (Lista Corta), `CON.CD` (Contratación Directa)
