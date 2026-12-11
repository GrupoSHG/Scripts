"""Prueba qué parámetros de fecha acepta un endpoint de Chipax (solo conteos y fechas mín/máx).

  python sondear_fechas.py --env C:/ruta/chipax_m5.env [endpoint]

Sirve para endpoints que por defecto entregan solo un período reciente (p. ej. cartolas).
"""
import argparse
import os

import exportar_chipax as ec

ap = argparse.ArgumentParser()
ap.add_argument("--env")
ap.add_argument("endpoint", nargs="?", default="flujo-caja/cartolas")
args = ap.parse_args()
ec.cargar_env(args.env)
cx = ec.Chipax(os.environ["CHIPAX_APP_ID"], os.environ["CHIPAX_SECRET"])

D, H = "2024-01-01", "2024-12-31"
variantes = [
    ("sin parámetros", {}),
    ("fecha_desde/hasta", {"fecha_desde": D, "fecha_hasta": H}),
    ("fechaDesde/Hasta", {"fechaDesde": D, "fechaHasta": H}),
    ("desde/hasta", {"desde": D, "hasta": H}),
    ("fecha_inicio/fin", {"fecha_inicio": D, "fecha_fin": H}),
    ("fechaInicio/Fin", {"fechaInicio": D, "fechaFin": H}),
    ("startDate/endDate", {"startDate": D, "endDate": H}),
    ("from/to", {"from": D, "to": H}),
    ("start/end", {"start": D, "end": H}),
    ("mes/anio", {"mes": 6, "anio": 2024}),
    ("month/year", {"month": 6, "year": 2024}),
    ("periodo=2024-06", {"periodo": "2024-06"}),
    ("fecha[gte]/[lte]", {"fecha[gte]": D, "fecha[lte]": H}),
]
for nombre, params in variantes:
    st, body = cx.get(args.endpoint, params)
    items, meta = ec.extraer_items(body) if st == 200 else (None, {})
    items = items or []
    fechas = sorted(f for it in items for f in ec.fechas_de(it))
    pa = (meta or {}).get("paginationAttributes") or {}
    rango = f"{fechas[0]}..{fechas[-1]}" if fechas else "-"
    print(f"{nombre:20} HTTP {st} · {len(items)} filas · total declarado {pa.get('count')} · fechas {rango}")
