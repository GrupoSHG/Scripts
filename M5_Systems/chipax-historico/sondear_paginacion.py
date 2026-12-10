"""Prueba cómo pagina un endpoint de Chipax (solo imprime conteos y nombres de campos).

  python sondear_paginacion.py --env C:/ruta/chipax_m5.env [endpoint]

Compara las filas que devuelve cada variante de paginación con las de la primera
página: si una variante trae las mismas filas, Chipax ignora ese parámetro.
"""
import argparse
import os
import time

import exportar_chipax as ec

ap = argparse.ArgumentParser()
ap.add_argument("--env")
ap.add_argument("endpoint", nargs="?", default="clientes")
args = ap.parse_args()
ec.cargar_env(args.env)
cx = ec.Chipax(os.environ["CHIPAX_APP_ID"], os.environ["CHIPAX_SECRET"])


def pedir(params):
    t = time.time()
    st, body = cx.get(args.endpoint, params)
    items, meta = ec.extraer_items(body) if st == 200 else (None, {})
    return st, items or [], meta, time.time() - t


st, base, meta, s = pedir({})
claves_base = {ec.clave_fila(f) for f in base}
print(f"base: HTTP {st} · {len(base)} filas · {s:.1f} s · campos de la fila: {sorted(base[0].keys()) if base and isinstance(base[0], dict) else '-'}")
print(f"metadata: { {k: v for k, v in (meta or {}).items() if not isinstance(v, (list, dict))} }")
st2, otra, _, _ = pedir({})
print(f"misma consulta otra vez: {len({ec.clave_fila(f) for f in otra} & claves_base)} de {len(otra)} filas iguales; "
      f"huella igual: {ec.huella(otra) == ec.huella(base)}")
for nombre, params in [
    ("page=2", {"page": 2}), ("page=50", {"page": 50}), ("pagina=2", {"pagina": 2}),
    ("offset=20", {"offset": 20}), ("skip=20", {"skip": 20}), ("start=20", {"start": 20}),
    ("desde=20", {"desde": 20}), ("p=2", {"p": 2}), ("page=2&limit=20", {"page": 2, "limit": 20}),
]:
    st, items, meta, s = pedir(params)
    claves = {ec.clave_fila(f) for f in items}
    print(f"{nombre:16} HTTP {st} · {len(items)} filas · {len(claves - claves_base)} distintas de la base · {s:.1f} s")
