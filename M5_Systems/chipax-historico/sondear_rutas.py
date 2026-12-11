"""Prueba con GET (solo lectura) una lista de rutas candidatas de la API de Chipax.
Imprime estado HTTP, forma de la respuesta y conteos; nunca valores.

  python sondear_rutas.py --env C:/ruta/chipax_m5.env ruta1 ruta2 ...
"""
import argparse
import os

import exportar_chipax as ec

ap = argparse.ArgumentParser()
ap.add_argument("--env")
ap.add_argument("rutas", nargs="+")
args = ap.parse_args()
ec.cargar_env(args.env)
cx = ec.Chipax(os.environ["CHIPAX_APP_ID"], os.environ["CHIPAX_SECRET"])

PROHIBIDAS = ("delete", "close", "reopen", "approve", "reject", "cancelar", "detener", "olvidar",
              "confirm", "finalize", "init", "guardar", "ajustar", "omitir", "desactivar", "upsert",
              "declarar", "revoke", "authorize", "logout", "signout")
for ruta in args.rutas:
    ruta = ruta.strip("/")
    if any(p in ruta for p in PROHIBIDAS):
        print(f"{ruta:45} OMITIDA (podría modificar)")
        continue
    st, body = cx.get(ruta, {})
    if st != 200:
        print(f"{ruta:45} HTTP {st}")
        continue
    items, meta = ec.extraer_items(body)
    if items is None:
        forma = f"objeto con {len(body)} claves: {sorted(body)[:12]}" if isinstance(body, dict) else type(body).__name__
        print(f"{ruta:45} HTTP 200 · {forma}")
    else:
        pa = (meta or {}).get("paginationAttributes") or {}
        print(f"{ruta:45} HTTP 200 · {len(items)} filas · total {pa.get('count')} · páginas {pa.get('totalPages')}")
