"""Compara la fila de un listado con su detalle (GET <endpoint>/<id>) para ver si el detalle trae
más datos. Solo imprime conteos y nombres de campos, nunca valores.

  python sondear_detalle.py --env C:/ruta/chipax_m5.env --carpeta C:/.../m5-20261210-1450
"""
import argparse
import json
import os
from pathlib import Path

import exportar_chipax as ec

ap = argparse.ArgumentParser()
ap.add_argument("--env")
ap.add_argument("--carpeta", required=True)
args = ap.parse_args()
ec.cargar_env(args.env)
cx = ec.Chipax(os.environ["CHIPAX_APP_ID"], os.environ["CHIPAX_SECRET"])
carpeta = Path(args.carpeta)


def campos(x, pref=""):
    """Rutas de campos (a.b.c); en listas mira el primer elemento y marca []."""
    out = set()
    if isinstance(x, dict):
        for k, v in x.items():
            r = f"{pref}.{k}" if pref else k
            out.add(r)
            out |= campos(v, r)
    elif isinstance(x, list) and x:
        out |= campos(x[0], pref + "[]")
    return out


emp = carpeta / "json" / "empresas.json"
if emp.exists():
    e = json.loads(emp.read_text(encoding="utf-8"))
    print("empresas.json: tipo", type(e).__name__, "· campos:", sorted(campos(e))[:40])

for ep in ["dtes", "compras", "gastos", "notas-venta", "honorarios", "remuneraciones", "impuestos",
           "flujo-caja/cartolas", "productos", "clientes", "movimientos"]:
    jl = carpeta / "jsonl" / f"{ec.nombre_archivo(ep)}.jsonl"
    if not jl.exists():
        continue
    fila = next(ec.leer_jsonl(jl))
    fid = fila.get("id") if isinstance(fila, dict) else None
    if fid is None:
        print(f"{ep}: sin id")
        continue
    st, det = cx.get(f"{ep}/{fid}", {})
    if st != 200:
        print(f"{ep}/<id>: HTTP {st}")
        continue
    if isinstance(det, dict) and isinstance(det.get("data"), dict):
        det = det["data"]
    cl, cd = campos(fila), campos(det)
    extra = sorted(cd - cl)
    print(f"{ep}/<id>: HTTP 200 · campos lista {len(cl)} · detalle {len(cd)} · solo en detalle ({len(extra)}): {extra[:30]}")

# clientes por RUT (la documentación muestra /clientes/<rut>)
dj = carpeta / "jsonl" / "dtes.jsonl"
if dj.exists():
    ruts = []
    for f in ec.leer_jsonl(dj):
        r = (f.get("ClienteNormalizado") or {}).get("rut") or f.get("rut")
        if r and r not in ruts:
            ruts.append(r)
    print(f"RUT distintos en dtes: {len(ruts)}")
    if ruts:
        st, body = cx.get(f"clientes/{ruts[0]}", {})
        items, _ = ec.extraer_items(body) if st == 200 else (None, {})
        print(f"clientes/<rut>: HTTP {st} · tipo {type(body).__name__} · filas {len(items) if items is not None else '-'} · campos {sorted(campos(body))[:20]}")
