"""
Exportación histórica completa de Chipax (migración).

Inicia sesión en la API v2 de Chipax con CHIPAX_APP_ID / CHIPAX_SECRET, recorre
todos los endpoints conocidos (y otros probables), pagina cada uno hasta el final
y guarda, por endpoint:

  <salida>/json/<endpoint>.json   respuesta cruda completa (sin pérdida)
  <salida>/csv/<endpoint>.csv     tabla aplanada (UTF-8 con BOM, abre bien en Excel)
  <salida>/chipax_<empresa>.xlsx  una hoja por endpoint (si cabe en Excel)
  <salida>/manifiesto.json        estado, filas, páginas y rango de fechas por endpoint

Los datos NUNCA se guardan dentro del repo (Scripts es público): la carpeta de
salida por defecto es ~/Downloads/chipax-historico/<empresa>-<fecha>. Por consola
solo se imprimen conteos.

Uso:
  python exportar_chipax.py --empresa m5
  python exportar_chipax.py --empresa m5 --env C:\\ruta\\chipax_m5.env
  python exportar_chipax.py --empresa m5 --solo dtes compras
  python exportar_chipax.py --empresa m5 --verificar-por-anio 2015
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import requests

BASE = "https://api.chipax.com/v2"
LIMITE = 200          # filas pedidas por página
MAX_PAGINAS = 5000    # tope de seguridad por endpoint
PAUSA = 0.2           # segundos entre páginas

# Endpoints confirmados (documentación v1 en Postman + los que ya usa el Cockpit).
CONFIRMADOS = [
    "dtes", "compras", "gastos", "movimientos", "clientes", "productos",
    "notas-venta", "cuentas-corrientes", "cuentas", "tipos-cuentas",
    "lineas-negocio", "monedas", "flujo-caja/init", "flujo-caja/cartolas",
    "flujo-caja/categorias",
]
# Probables: se intentan y, si no existen (404/400/405), quedan como "no disponible".
PROBABLES = [
    "proveedores", "honorarios", "boletas-honorarios", "remuneraciones",
    "liquidaciones", "empleados", "trabajadores", "impuestos", "f29",
    "cartolas", "categorias", "ventas", "pagos", "cobros", "abonos",
    "conciliaciones", "empresas", "usuarios", "presupuestos", "prestamos",
    "inversiones", "activos-fijos", "centros-costo", "contactos", "bancos",
    "ordenes-compra", "cotizaciones", "facturas", "notas-credito",
    "retenciones", "saldos", "documentos", "boletas", "guias-despacho",
    "flujo-caja/movimientos", "flujo-caja/proyecciones", "flujo-caja/presupuestos",
]
# Endpoints con filtro de fecha, para --verificar-por-anio.
CON_FECHA = {
    "dtes", "compras", "gastos", "movimientos", "notas-venta",
    "flujo-caja/cartolas", "honorarios", "boletas-honorarios", "remuneraciones",
    "cartolas", "pagos", "cobros",
}
NO_EXISTE = {400, 404, 405, 501}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def cargar_env(ruta: str | None) -> None:
    """Lee un .env simple (CLAVE=valor) sin depender de python-dotenv."""
    candidatos = [Path(ruta)] if ruta else [Path(__file__).with_name(".env")]
    for p in candidatos:
        if p.is_file():
            for linea in p.read_text(encoding="utf-8").splitlines():
                linea = linea.strip()
                if not linea or linea.startswith("#") or "=" not in linea:
                    continue
                k, v = linea.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        elif ruta:
            sys.exit(f"No existe el archivo de credenciales: {p}")


class Chipax:
    def __init__(self, app_id: str, secret: str):
        self.app_id, self.secret = app_id, secret
        self.s = requests.Session()
        self.token = None
        self.login()

    def login(self) -> None:
        r = self.s.post(f"{BASE}/login", json={"app_id": self.app_id, "secret_key": self.secret}, timeout=60)
        if r.status_code != 200:
            sys.exit(f"Login Chipax falló: HTTP {r.status_code}")
        body = r.json()
        self.token = body.get("token") or body.get("access_token")
        if not self.token:
            sys.exit("Login Chipax sin token en la respuesta.")

    def get(self, endpoint: str, params: dict) -> tuple[int, object]:
        """GET con reintentos (429/5xx) y re-login ante 401. Devuelve (status, json|None)."""
        relogin = False
        for intento in range(6):
            try:
                r = self.s.get(f"{BASE}/{endpoint}", params=params,
                               headers={"Authorization": f"JWT {self.token}"}, timeout=120)
            except requests.RequestException:
                time.sleep(min(60, 2 ** intento * 2))
                continue
            if r.status_code == 401 and not relogin:
                relogin = True
                self.login()
                continue
            if r.status_code == 429 or r.status_code >= 500:
                espera = int(r.headers.get("Retry-After", 0) or 0) or min(60, 2 ** intento * 2)
                time.sleep(espera)
                continue
            if r.status_code != 200:
                return r.status_code, None
            try:
                return 200, r.json()
            except ValueError:
                return 200, r.text
        return -1, None


def extraer_items(body: object) -> tuple[list | None, dict]:
    """Separa la lista de filas de la metadata de paginación. Lista None = respuesta no tabular."""
    if isinstance(body, list):
        return body, {}
    if isinstance(body, dict):
        for k in ("items", "docs", "data", "results", "rows"):
            if isinstance(body.get(k), list):
                meta = {kk: vv for kk, vv in body.items() if kk != k}
                return body[k], meta
    return None, {}


def total_paginas(meta: dict) -> int | None:
    pa = meta.get("paginationAttributes") or meta.get("pagination") or meta
    for k in ("totalPages", "total_pages", "pages", "lastPage", "last_page"):
        v = pa.get(k) if isinstance(pa, dict) else None
        if v:
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
    return None


def huella(items: list) -> str:
    return hashlib.sha1(json.dumps(items[:5] + items[-5:], sort_keys=True, default=str).encode()).hexdigest()


def descargar(cx: Chipax, endpoint: str, filtros: dict | None = None) -> dict:
    """Descarga un endpoint completo. Devuelve {estado, items|cuerpo, paginas, meta}."""
    filas: list = []
    vistas: set[str] = set()
    pagina, tot = 1, None
    primera_meta: dict = {}
    while pagina <= MAX_PAGINAS:
        params = {"page": pagina, "limit": LIMITE, **(filtros or {})}
        status, body = cx.get(endpoint, params)
        if status != 200:
            if pagina == 1:
                return {"estado": "no disponible" if status in NO_EXISTE else f"error HTTP {status}",
                        "http": status, "items": [], "paginas": 0}
            return {"estado": f"incompleto (HTTP {status} en página {pagina})", "http": status,
                    "items": filas, "paginas": pagina - 1, "meta": primera_meta}
        items, meta = extraer_items(body)
        if items is None:  # objeto suelto (p. ej. flujo-caja/init)
            return {"estado": "ok (objeto)", "cuerpo": body, "items": [], "paginas": 1}
        if pagina == 1:
            primera_meta = meta
            tot = total_paginas(meta)
        if not items:
            break
        h = huella(items)
        if h in vistas:  # el endpoint ignora "page": devuelve siempre lo mismo
            break
        vistas.add(h)
        filas.extend(items)
        if tot and pagina >= tot:
            break
        pagina += 1
        time.sleep(PAUSA)
    else:
        return {"estado": f"tope de {MAX_PAGINAS} páginas", "items": filas, "paginas": MAX_PAGINAS, "meta": primera_meta}
    return {"estado": "ok", "items": filas, "paginas": pagina, "meta": primera_meta}


def clave_fila(f: object) -> str:
    if isinstance(f, dict):
        for k in ("id", "_id", "ID", "uuid"):
            if f.get(k) is not None:
                return f"{k}:{f[k]}"
    return "h:" + hashlib.sha1(json.dumps(f, sort_keys=True, default=str).encode()).hexdigest()


def verificar_por_anio(cx: Chipax, endpoint: str, filas: list, desde: int) -> tuple[list, int]:
    """Vuelve a bajar por año (fecha_desde/fecha_hasta) y agrega filas que la descarga completa no trajo."""
    claves = {clave_fila(f) for f in filas}
    nuevas = 0
    for anio in range(desde, date.today().year + 1):
        r = descargar(cx, endpoint, {"fecha_desde": f"{anio}-01-01", "fecha_hasta": f"{anio}-12-31"})
        for f in r.get("items", []):
            k = clave_fila(f)
            if k not in claves:
                claves.add(k)
                filas.append(f)
                nuevas += 1
    return filas, nuevas


FECHA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def rango_fechas(filas: list) -> dict:
    """Mínimo y máximo por cada campo de fecha de primer nivel (fecha*, created_at, ...)."""
    rangos: dict[str, list[str]] = {}
    for f in filas:
        if not isinstance(f, dict):
            continue
        for k, v in f.items():
            if isinstance(v, str) and FECHA_RE.match(v) and ("fecha" in k.lower() or k.lower().endswith("_at")):
                d = v[:10]
                r = rangos.setdefault(k, [d, d])
                r[0], r[1] = min(r[0], d), max(r[1], d)
    return {k: {"desde": a, "hasta": b} for k, (a, b) in rangos.items()}


def aplanar(f: object, pref: str = "") -> dict:
    """Aplana dicts anidados (a.b.c); listas quedan como JSON en la celda."""
    out: dict = {}
    if not isinstance(f, dict):
        return {pref or "valor": json.dumps(f, ensure_ascii=False, default=str)}
    for k, v in f.items():
        col = f"{pref}.{k}" if pref else str(k)
        if isinstance(v, dict):
            out.update(aplanar(v, col))
        elif isinstance(v, list):
            out[col] = json.dumps(v, ensure_ascii=False, default=str)
        else:
            out[col] = v
    return out


def columnas(planas: list[dict]) -> list[str]:
    cols: dict[str, None] = {}
    for p in planas:
        for k in p:
            cols.setdefault(k, None)
    return list(cols)


def nombre_archivo(endpoint: str) -> str:
    return endpoint.replace("/", "__")


def main() -> None:
    ap = argparse.ArgumentParser(description="Exporta todo el histórico de Chipax.")
    ap.add_argument("--empresa", required=True, help="Etiqueta de la empresa (m5, cys, ...): va en el nombre de la carpeta.")
    ap.add_argument("--env", help="Archivo .env con CHIPAX_APP_ID y CHIPAX_SECRET (por defecto ./.env junto al script).")
    ap.add_argument("--salida", help="Carpeta de salida (por defecto ~/Downloads/chipax-historico/<empresa>-<fecha>).")
    ap.add_argument("--solo", nargs="+", help="Solo estos endpoints.")
    ap.add_argument("--sin-probables", action="store_true", help="No intentar endpoints no documentados.")
    ap.add_argument("--verificar-por-anio", type=int, metavar="AÑO",
                    help="Además baja por año desde AÑO los endpoints con fecha y agrega lo que falte.")
    ap.add_argument("--sin-excel", action="store_true")
    args = ap.parse_args()

    cargar_env(args.env)
    app_id, secret = os.environ.get("CHIPAX_APP_ID"), os.environ.get("CHIPAX_SECRET")
    if not app_id or not secret:
        sys.exit("Faltan CHIPAX_APP_ID y CHIPAX_SECRET (variables de entorno o archivo .env).")

    salida = Path(args.salida) if args.salida else (
        Path.home() / "Downloads" / "chipax-historico" / f"{args.empresa}-{datetime.now():%Y%m%d-%H%M}")
    repo = Path(__file__).resolve().parents[2]
    if repo in salida.resolve().parents or salida.resolve() == repo:
        sys.exit("La carpeta de salida no puede estar dentro del repo (es público).")
    (salida / "json").mkdir(parents=True, exist_ok=True)
    (salida / "csv").mkdir(parents=True, exist_ok=True)

    endpoints = args.solo or (CONFIRMADOS + ([] if args.sin_probables else PROBABLES))
    cx = Chipax(app_id, secret)
    log(f"Sesión iniciada. {len(endpoints)} endpoints por revisar. Salida: {salida}")

    manifiesto = {"empresa": args.empresa, "inicio": datetime.now().isoformat(timespec="seconds"),
                  "base": BASE, "endpoints": {}}
    tablas: dict[str, list[dict]] = {}

    for ep in endpoints:
        t0 = time.time()
        r = descargar(cx, ep)
        filas = r.get("items", [])
        extra = None
        if args.verificar_por_anio and ep in CON_FECHA and r["estado"].startswith("ok") and filas is not None:
            filas, extra = verificar_por_anio(cx, ep, filas, args.verificar_por_anio)

        info = {"estado": r["estado"], "filas": len(filas), "paginas": r.get("paginas", 0),
                "segundos": round(time.time() - t0, 1)}
        if extra is not None:
            info["filas_agregadas_por_anio"] = extra
        if r.get("meta"):
            info["meta_paginacion"] = r["meta"]

        if r["estado"].startswith("ok") or r["estado"].startswith("incompleto") or r["estado"].startswith("tope"):
            cuerpo = r["cuerpo"] if "cuerpo" in r else filas
            (salida / "json" / f"{nombre_archivo(ep)}.json").write_text(
                json.dumps(cuerpo, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            if filas:
                planas = [aplanar(f) for f in filas]
                cols = columnas(planas)
                with open(salida / "csv" / f"{nombre_archivo(ep)}.csv", "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(planas)
                tablas[ep] = planas
                info["columnas"] = len(cols)
                info["rango_fechas"] = rango_fechas(filas)

        manifiesto["endpoints"][ep] = info
        extra_txt = f", +{extra} por año" if extra else ""
        log(f"{ep}: {info['estado']} · {info['filas']} filas · {info['paginas']} págs{extra_txt}")

    manifiesto["fin"] = datetime.now().isoformat(timespec="seconds")
    (salida / "manifiesto.json").write_text(json.dumps(manifiesto, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    if not args.sin_excel and tablas:
        try:
            from openpyxl import Workbook
            wb = Workbook(write_only=True)
            resumen = wb.create_sheet("_resumen")
            resumen.append(["endpoint", "estado", "filas", "páginas"])
            for ep, i in manifiesto["endpoints"].items():
                resumen.append([ep, i["estado"], i["filas"], i["paginas"]])
            usados: set[str] = set()
            for ep, planas in tablas.items():
                if len(planas) >= 1_048_575:
                    log(f"{ep}: demasiadas filas para Excel, queda solo en CSV")
                    continue
                hoja = re.sub(r"[\[\]:*?/\\]", "_", ep)[:31]
                while hoja in usados:
                    hoja = hoja[:29] + f"_{len(usados)}"
                usados.add(hoja)
                ws = wb.create_sheet(hoja)
                cols = columnas(planas)
                ws.append(cols)
                for p in planas:
                    ws.append([p.get(c) if not isinstance(p.get(c), (dict, list)) else json.dumps(p.get(c)) for c in cols])
            wb.save(salida / f"chipax_{args.empresa}.xlsx")
            log(f"Excel: chipax_{args.empresa}.xlsx")
        except ImportError:
            log("openpyxl no está instalado: se omite el Excel (los CSV y JSON están completos).")

    ok = sum(1 for i in manifiesto["endpoints"].values() if i["estado"].startswith("ok"))
    filas = sum(i["filas"] for i in manifiesto["endpoints"].values())
    log(f"Listo: {ok} endpoints con datos, {filas} filas en total. Revisa manifiesto.json.")


if __name__ == "__main__":
    main()
