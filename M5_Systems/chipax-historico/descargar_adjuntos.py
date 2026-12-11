"""Descarga los archivos que Chipax guarda en sus servidores y que se pierden al cerrar la cuenta.

- XML de las facturas de compra (compras.urlXmlPublica) y de venta (dtes.urlXmlPublica): los sirve
  manhattan.chipax.com sin sesión. Algunas compras no tienen XML en Chipax (404): quedan anotadas.
- PDF de las boletas de honorarios (honorarios.urlPdf): son enlaces firmados de S3 que vencen,
  así que se piden de nuevo a la API justo antes de bajar.

Lee <salida>/json/{compras,dtes}.json del exportador y escribe en <salida>/adjuntos/:
    compras_xml/<id>.xml, ventas_xml/<id>.xml, honorarios_pdf/<id>.pdf, indice.csv
Re-ejecutable: salta lo ya bajado. Solo imprime conteos.

    python descargar_adjuntos.py --salida <carpeta> --env <archivo .env con CHIPAX_APP_ID/CHIPAX_SECRET>
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from exportar_chipax import Chipax, cargar_env, extraer_items, total_paginas

FIRMAS = {"xml": b"<?xml", "pdf": b"%PDF"}


def bajar(sesion: requests.Session, url: str, destino: Path, tipo: str) -> str:
    if destino.exists() and destino.stat().st_size > 0:
        return "ya_estaba"
    for intento in range(5):
        try:
            r = sesion.get(url, timeout=90)
        except requests.RequestException:
            time.sleep(2 ** intento)
            continue
        if r.status_code == 200 and r.content.lstrip()[:5].startswith(FIRMAS[tipo][:4]):
            tmp = destino.with_suffix(destino.suffix + ".part")
            tmp.write_bytes(r.content)
            tmp.replace(destino)
            return "ok"
        if r.status_code in (404, 403, 400):
            return f"http_{r.status_code}"
        if r.status_code == 200:
            return "no_es_" + tipo
        time.sleep(2 ** intento)
    return "error_red"


def honorarios_frescos(cx: Chipax) -> list[dict]:
    """Pide de nuevo honorarios a la API para tener enlaces de PDF vigentes."""
    filas, pagina, vistos = [], 1, set()
    while True:
        st, body = cx.get("honorarios", {"page": pagina})
        items, meta = extraer_items(body) if st == 200 else (None, {})
        if not items:
            break
        nuevos = [f for f in items if f.get("id") not in vistos]
        if not nuevos:
            break
        vistos.update(f.get("id") for f in nuevos)
        filas += nuevos
        tp = total_paginas(meta)
        if tp and pagina >= tp:
            break
        pagina += 1
    return filas


def tareas_de(salida: Path, cx: Chipax | None) -> list[tuple]:
    t = []
    for ep, carpeta in (("compras", "compras_xml"), ("dtes", "ventas_xml")):
        p = salida / "json" / f"{ep}.json"
        if p.exists():
            for f in json.loads(p.read_text(encoding="utf-8")):
                if f.get("urlXmlPublica") and f.get("id") is not None:
                    t.append((ep, f["id"], f["urlXmlPublica"], carpeta, "xml"))
    if cx:
        for f in honorarios_frescos(cx):
            if f.get("urlPdf") and f.get("id") is not None:
                t.append(("honorarios", f["id"], f["urlPdf"], "honorarios_pdf", "pdf"))
    return t


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--salida", type=Path, required=True)
    ap.add_argument("--env", help="archivo .env con CHIPAX_APP_ID y CHIPAX_SECRET (para los PDF de honorarios)")
    ap.add_argument("--hilos", type=int, default=8)
    a = ap.parse_args()

    cargar_env(a.env)
    app_id, secret = os.environ.get("CHIPAX_APP_ID"), os.environ.get("CHIPAX_SECRET")
    cx = Chipax(app_id, secret) if app_id and secret else None
    if not cx:
        print("sin credenciales: se omiten los PDF de honorarios")

    base = a.salida / "adjuntos"
    tareas = tareas_de(a.salida, cx)
    for carpeta in {t[3] for t in tareas}:
        (base / carpeta).mkdir(parents=True, exist_ok=True)
    print(f"{len(tareas)} archivos por revisar")

    sesion = requests.Session()
    resultados: list[tuple] = []

    def una(t):
        ep, id_, url, carpeta, tipo = t
        destino = base / carpeta / f"{id_}.{tipo}"
        return (ep, id_, f"{carpeta}/{destino.name}", bajar(sesion, url, destino, tipo))

    with ThreadPoolExecutor(max_workers=a.hilos) as ex:
        for i, r in enumerate(ex.map(una, tareas), 1):
            resultados.append(r)
            if i % 500 == 0:
                print(f"  {i}/{len(tareas)}", flush=True)

    with (base / "indice.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["endpoint", "id", "archivo", "estado"])
        w.writerows(resultados)

    resumen: dict[str, dict[str, int]] = {}
    for ep, _, _, estado in resultados:
        resumen.setdefault(ep, {}).setdefault(estado, 0)
        resumen[ep][estado] += 1
    for ep, est in sorted(resumen.items()):
        print(f"{ep}: " + ", ".join(f"{k} {v}" for k, v in sorted(est.items())))


if __name__ == "__main__":
    main()
