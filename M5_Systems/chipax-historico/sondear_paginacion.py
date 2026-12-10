"""Prueba qué parámetro de tamaño de página acepta Chipax (solo imprime conteos).

  python sondear_paginacion.py --env C:/ruta/chipax_m5.env [endpoint]
"""
import argparse
import time

import exportar_chipax as ec

ap = argparse.ArgumentParser()
ap.add_argument("--env")
ap.add_argument("endpoint", nargs="?", default="clientes")
args = ap.parse_args()
ec.cargar_env(args.env)
import os
cx = ec.Chipax(os.environ["CHIPAX_APP_ID"], os.environ["CHIPAX_SECRET"])
for nombre, params in [
    ("sin parámetros", {}),
    ("page=1", {"page": 1}),
    ("limit=200", {"page": 1, "limit": 200}),
    ("limit=1000", {"page": 1, "limit": 1000}),
    ("per_page=200", {"page": 1, "per_page": 200}),
    ("perPage=200", {"page": 1, "perPage": 200}),
    ("pageSize=200", {"page": 1, "pageSize": 200}),
    ("size=200", {"page": 1, "size": 200}),
    ("cantidad=200", {"page": 1, "cantidad": 200}),
]:
    t = time.time()
    st, body = cx.get(args.endpoint, params)
    items, meta = ec.extraer_items(body) if st == 200 else (None, {})
    meta_txt = {k: v for k, v in (meta or {}).items() if not isinstance(v, (list, dict))} or (meta or {}).get("paginationAttributes")
    print(f"{nombre:16} HTTP {st} · filas {len(items) if items is not None else '-'} · {time.time() - t:.1f} s · meta {meta_txt}")
