"""Carga en Supabase (esquema chipax) el histórico que dejó exportar_chipax.py.

Lee <salida>/json/*.json (API) y <salida>/web/**/*.xlsx (exportaciones y libros de la web),
arma lotes de SQL con jsonb_to_recordset y los aplica con la CLI de Supabase
(`supabase --workdir <wd> db query --linked -f <lote>`). Es re-ejecutable: hace upsert.

Antes aplicar supabase_chipax.sql. Solo imprime conteos, nunca datos.

    python cargar_supabase.py --salida <carpeta> --workdir <carpeta con supabase/.temp/project-ref>
    python cargar_supabase.py --salida <carpeta> --solo-generar --lotes <carpeta>   # no aplica nada
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import datetime as dt
import decimal
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from exportar_chipax import clave_fila, fechas_de

FECHAS_PREFERIDAS = ("fecha_emision", "fechaEmision", "fecha", "fecha_documento", "fecha_movimiento",
                     "fecha_pago", "fecha_pago_interna", "periodo", "date", "startDate")
LOTE_BYTES = 2_500_000


def a_json(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    return str(v)


def fecha_principal(f) -> str | None:
    if not isinstance(f, dict):
        return None
    for k in FECHAS_PREFERIDAS:
        v = f.get(k)
        if isinstance(v, str) and len(v) >= 10 and v[4] == "-" and v[7] == "-":
            return v[:10]
    fs = fechas_de(f)
    return fs[0] if fs else None


def filas_api(salida: Path, empresa: str):
    for p in sorted((salida / "json").glob("*.json")):
        endpoint = p.stem.replace("__", "/")
        if endpoint == "empresas":
            continue
        datos = json.loads(p.read_text(encoding="utf-8"))
        filas = datos if isinstance(datos, list) else [datos]
        vistas = set()
        for f in filas:
            clave = "objeto" if not isinstance(datos, list) else clave_fila(f)
            if clave in vistas:
                continue
            vistas.add(clave)
            yield endpoint, {"empresa": empresa, "endpoint": endpoint, "clave": clave,
                             "fecha": fecha_principal(f), "datos": f}


def fila_encabezado(filas: list[tuple]) -> int:
    """Primera fila con al menos 3 celdas, todas texto (los libros traen títulos antes)."""
    for i, r in enumerate(filas[:30]):
        celdas = [c for c in r if c not in (None, "")]
        if len(celdas) >= 3 and all(isinstance(c, str) for c in celdas):
            return i
    return 0


def filas_web(salida: Path, empresa: str):
    import openpyxl
    web = salida / "web"
    for p in sorted(web.rglob("*.xlsx")):
        rel = p.relative_to(web).parts
        origen = "libros" if rel[0] == "libros" else "/".join(rel[1:-1])
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        for ws in wb.worksheets:
            filas = list(ws.iter_rows(values_only=True))
            if not filas:
                continue
            h = fila_encabezado(filas)
            enc, usados = [], {}
            for j, c in enumerate(filas[h]):
                nombre = str(c).strip() if c not in (None, "") else f"col_{j + 1}"
                usados[nombre] = usados.get(nombre, 0) + 1
                enc.append(nombre if usados[nombre] == 1 else f"{nombre}_{usados[nombre]}")
            for i, r in enumerate(filas[h + 1:], start=h + 2):
                d = {enc[j] if j < len(enc) else f"col_{j + 1}": v for j, v in enumerate(r) if v not in (None, "")}
                if d:
                    yield origen, {"empresa": empresa, "origen": origen, "archivo": p.name, "hoja": ws.title,
                                   "fila": i, "datos": d}
        wb.close()


def filas_archivos(salida: Path, empresa: str):
    """XML y PDF bajados con descargar_adjuntos.py (solo los que quedaron con estado ok/ya_estaba)."""
    base = salida / "adjuntos"
    indice = base / "indice.csv"
    if not indice.exists():
        return
    with indice.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["estado"] not in ("ok", "ya_estaba"):
                continue
            ruta = base / r["archivo"]
            datos = ruta.read_bytes()
            yield r["endpoint"], {"empresa": empresa, "endpoint": r["endpoint"], "id_registro": r["id"],
                                  "tipo": ruta.suffix.lstrip("."), "nombre": ruta.name, "bytes": len(datos),
                                  "sha256": hashlib.sha256(datos).hexdigest(),
                                  "b64": base64.b64encode(datos).decode("ascii")}


SQL_ARCHIVOS = """insert into chipax.archivos (empresa, endpoint, id_registro, tipo, nombre, bytes, sha256, contenido)
select empresa, endpoint, id_registro, tipo, nombre, bytes, sha256, decode(b64, 'base64')
from jsonb_to_recordset({lit}::jsonb) as x(empresa text, endpoint text, id_registro text, tipo text, nombre text, bytes int, sha256 text, b64 text)
on conflict (empresa, endpoint, id_registro, tipo) do update set nombre = excluded.nombre, bytes = excluded.bytes,
  sha256 = excluded.sha256, contenido = excluded.contenido, cargado_el = now();
"""


SQL_API = """insert into chipax.api_filas (empresa, endpoint, clave, fecha, datos)
select empresa, endpoint, clave, fecha::date, datos
from jsonb_to_recordset({lit}::jsonb) as x(empresa text, endpoint text, clave text, fecha text, datos jsonb)
on conflict (empresa, endpoint, clave) do update set fecha = excluded.fecha, datos = excluded.datos, cargado_el = now();
"""
SQL_WEB = """insert into chipax.web_filas (empresa, origen, archivo, hoja, fila, datos)
select empresa, origen, archivo, hoja, fila, datos
from jsonb_to_recordset({lit}::jsonb) as x(empresa text, origen text, archivo text, hoja text, fila int, datos jsonb)
on conflict (empresa, archivo, hoja, fila) do update set origen = excluded.origen, datos = excluded.datos, cargado_el = now();
"""


def literal(filas: list[dict]) -> str:
    texto = json.dumps(filas, ensure_ascii=False, default=a_json)
    while True:
        tag = "$c" + secrets.token_hex(4) + "$"
        if tag not in texto:
            return f"{tag}{texto}{tag}"


def armar_lotes(gen, plantilla: str, carpeta: Path, prefijo: str) -> tuple[list[Path], dict]:
    lotes, conteo, actual, tam = [], {}, [], 0

    def cerrar():
        nonlocal actual, tam
        if actual:
            p = carpeta / f"{prefijo}_{len(lotes) + 1:03d}.sql"
            p.write_text(plantilla.format(lit=literal(actual)), encoding="utf-8")
            lotes.append(p)
            actual, tam = [], 0

    for grupo, fila in gen:
        conteo[grupo] = conteo.get(grupo, 0) + 1
        actual.append(fila)
        tam += len(json.dumps(fila, ensure_ascii=False, default=a_json))
        if tam >= LOTE_BYTES:
            cerrar()
    cerrar()
    return lotes, conteo


def aplicar(lote: Path, workdir: Path) -> None:
    cli = shutil.which("supabase") or sys.exit("no encuentro la CLI de supabase en el PATH")
    r = subprocess.run([cli, "--workdir", str(workdir), "db", "query", "--linked", "-f", str(lote)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or '"error"' in r.stdout.lower():
        # el mensaje de error de Postgres no lleva datos de las filas, solo el motivo
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise SystemExit(f"falló {lote.name}: {msg[-1][:300] if msg else r.returncode}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--salida", type=Path, required=True)
    ap.add_argument("--empresa", default="m5")
    ap.add_argument("--workdir", type=Path, help="carpeta para la CLI de Supabase (con supabase/.temp/project-ref)")
    ap.add_argument("--lotes", type=Path, help="dónde dejar los .sql (por defecto, una carpeta temporal)")
    ap.add_argument("--solo-generar", action="store_true")
    ap.add_argument("--sin-web", action="store_true")
    ap.add_argument("--solo", choices=["api", "web", "archivos"], help="cargar solo una parte")
    a = ap.parse_args()
    if not a.solo_generar and not a.workdir:
        sys.exit("falta --workdir (o usar --solo-generar)")
    lotes_dir = a.lotes or Path(tempfile.mkdtemp(prefix="chipax_lotes_"))
    lotes_dir.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve().parents[2] in lotes_dir.resolve().parents:
        sys.exit("los lotes llevan datos: no pueden quedar dentro del repo")

    lotes = []
    if a.solo in (None, "api"):
        lotes, conteo = armar_lotes(filas_api(a.salida, a.empresa), SQL_API, lotes_dir, "api")
        print(f"API: {sum(conteo.values())} filas en {len(conteo)} endpoints, {len(lotes)} lotes")
    if a.solo in (None, "archivos") and (a.salida / "adjuntos" / "indice.csv").exists():
        la, ca = armar_lotes(filas_archivos(a.salida, a.empresa), SQL_ARCHIVOS, lotes_dir, "archivos")
        print(f"archivos: {sum(ca.values())} ({', '.join(f'{k} {v}' for k, v in sorted(ca.items()))}), {len(la)} lotes")
        lotes += la
    if a.solo in (None, "web") and not a.sin_web and (a.salida / "web").exists():
        lw, cw = armar_lotes(filas_web(a.salida, a.empresa), SQL_WEB, lotes_dir, "web")
        print(f"web: {sum(cw.values())} filas ({', '.join(f'{k} {v}' for k, v in sorted(cw.items()))}), {len(lw)} lotes")
        lotes += lw
    if a.solo_generar:
        print("lotes en", lotes_dir)
        return
    for i, lote in enumerate(lotes, 1):
        aplicar(lote, a.workdir)
        print(f"  lote {i}/{len(lotes)} aplicado ({lote.name})", flush=True)
    print("carga terminada")


if __name__ == "__main__":
    main()
