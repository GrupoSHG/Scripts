"""
Exportación histórica completa de Chipax (migración).

Inicia sesión en la API v2 de Chipax con CHIPAX_APP_ID / CHIPAX_SECRET, recorre
todos los endpoints conocidos (y otros probables), pagina cada uno hasta el final
y guarda, por endpoint:

  <salida>/json/<endpoint>.json   respuesta cruda completa (sin pérdida)
  <salida>/csv/<endpoint>.csv     tabla aplanada (UTF-8 con BOM, abre bien en Excel)
  <salida>/estado/<endpoint>.json resumen del endpoint (permite reanudar)
  <salida>/chipax_<empresa>.xlsx  una hoja por endpoint (si cabe en Excel)
  <salida>/manifiesto.json        estado, filas, páginas y rango de fechas por endpoint

Cada página se escribe a disco apenas llega (no se junta todo en memoria). Si la
corrida se corta, --reanudar <carpeta> se salta los endpoints ya terminados.

Los datos NUNCA se guardan dentro del repo (Scripts es público): la carpeta de
salida por defecto es ~/Downloads/chipax-historico/<empresa>-<fecha>. Por consola
solo se imprimen conteos.

Uso:
  python exportar_chipax.py --empresa m5 --env C:/ruta/chipax_m5.env
  python exportar_chipax.py --empresa m5 --env ... --verificar-por-anio 2015
  python exportar_chipax.py --empresa m5 --env ... --reanudar C:/Users/.../m5-20261210-1204
  python exportar_chipax.py --empresa m5 --env ... --solo dtes compras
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
CADA = 5              # cada cuántas páginas se informa el avance

# Orden: maestros y chicos primero, probables después, los pesados al final.
CONFIRMADOS_CHICOS = [
    "cuentas-corrientes", "cuentas", "tipos-cuentas", "lineas-negocio", "monedas",
    "flujo-caja/init", "flujo-caja/categorias", "clientes", "productos",
]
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
CONFIRMADOS_PESADOS = [
    "dtes", "notas-venta", "flujo-caja/cartolas", "gastos", "movimientos", "compras",
]
# Encontradas en el código de la web de Chipax (sondear_rutas.py) y que responden con la clave de API.
DE_LA_WEB = ["saldo-cuentas", "ordenes-pago", "clientes/cobranza"]
# Derivados: se arman pidiendo fichas a partir de lo ya bajado. "clientes" entrega siempre los
# mismos 20, pero /clientes/<rut> devuelve la ficha completa de cualquier cliente.
DERIVADOS = ["clientes/por-rut"]
# Endpoints con filtro de fecha, para --verificar-por-anio.
CON_FECHA = {
    "dtes", "compras", "gastos", "movimientos", "notas-venta",
    "flujo-caja/cartolas", "honorarios", "boletas-honorarios", "remuneraciones",
    "cartolas", "pagos", "cobros",
}
NO_EXISTE = {400, 404, 405, 501}
# Endpoints que sin filtro entregan solo un período reciente y que aceptan un rango de fechas
# propio (probado con sondear_fechas.py): se recorren por ventanas desde --historia-desde.
# flujo-caja/cartolas: sin filtro da solo la última semana; con startDate/endDate entrega el
# rango pedido, con un tope de 500 filas por consulta.
VENTANAS = {"flujo-caja/cartolas": ("startDate", "endDate", 500)}
FECHA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def cargar_env(ruta: str | None) -> None:
    """Lee un .env simple (CLAVE=valor) sin depender de python-dotenv."""
    p = Path(ruta) if ruta else Path(__file__).with_name(".env")
    if p.is_file():
        for linea in p.read_text(encoding="utf-8-sig").splitlines():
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
        """GET con reintentos (429/5xx/red) y re-login ante 401. Devuelve (status, json|None)."""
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
                return body[k], {kk: vv for kk, vv in body.items() if kk != k}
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


def clave_fila(f: object) -> str:
    if isinstance(f, dict):
        for k in ("id", "_id", "ID", "uuid"):
            if f.get(k) is not None:
                return f"{k}:{f[k]}"
    return "h:" + hashlib.sha1(json.dumps(f, sort_keys=True, default=str).encode()).hexdigest()


def fechas_de(f: object) -> list[str]:
    if not isinstance(f, dict):
        return []
    return [v[:10] for k, v in f.items()
            if isinstance(v, str) and FECHA_RE.match(v) and ("fecha" in k.lower() or k.lower().endswith("_at"))]


class Destino:
    """Escribe filas a un .jsonl a medida que llegan, sin duplicados, y lleva rango de fechas.

    Con continuar=True relee lo ya guardado (para retomar un endpoint a medias)."""

    def __init__(self, ruta: Path, continuar: bool = False):
        self.ruta = ruta
        self.claves: set[str] = set()
        self.rangos: dict[str, list[str]] = {}
        self.n = 0
        if continuar and ruta.exists():
            previas = list(leer_jsonl_tolerante(ruta))
            ruta.write_text("", encoding="utf-8")  # se reescribe limpio (sin una línea final cortada)
            self.fh = open(ruta, "a", encoding="utf-8")
            self.agregar(previas)
        else:
            self.fh = open(ruta, "w", encoding="utf-8")

    def _rango(self, f: object) -> None:
        if isinstance(f, dict):
            for c, v in f.items():
                if isinstance(v, str) and FECHA_RE.match(v) and ("fecha" in c.lower() or c.lower().endswith("_at")):
                    d = v[:10]
                    r = self.rangos.setdefault(c, [d, d])
                    r[0], r[1] = min(r[0], d), max(r[1], d)

    def agregar(self, filas: list) -> int:
        nuevas = 0
        for f in filas:
            k = clave_fila(f)
            if k in self.claves:
                continue
            self.claves.add(k)
            self.fh.write(json.dumps(f, ensure_ascii=False, default=str) + "\n")
            nuevas += 1
            self._rango(f)
        self.fh.flush()
        self.n += nuevas
        return nuevas

    def cerrar(self) -> None:
        self.fh.close()

    def rango_fechas(self) -> dict:
        return {k: {"desde": a, "hasta": b} for k, (a, b) in self.rangos.items()}


def descargar(cx: Chipax, endpoint: str, destino: Destino | None, filtros: dict | None = None,
              etiqueta: str | None = None, desde_pagina: int = 1, progreso: Path | None = None) -> dict:
    """Baja un endpoint página por página hacia `destino`. Devuelve estado y conteos.

    Chipax ignora el tamaño de página (20 o 50 filas fijas según el endpoint), así que no se
    manda `limit`. Si `progreso` está, se anota ahí la última página guardada para poder retomar."""
    etiqueta = etiqueta or endpoint
    vistas: set[str] = set()
    claves_ant: frozenset | None = None
    pagina, tot, recibidas, nuevas = desde_pagina, None, 0, 0
    primera_meta: dict = {}
    while pagina <= MAX_PAGINAS:
        status, body = cx.get(endpoint, {"page": pagina, **(filtros or {})})
        if status != 200:
            if pagina == desde_pagina:
                return {"estado": "no disponible" if status in NO_EXISTE else f"error HTTP {status}",
                        "http": status, "paginas": 0, "recibidas": 0, "nuevas": 0}
            return {"estado": f"incompleto (HTTP {status} en página {pagina})", "http": status,
                    "paginas": pagina - 1, "recibidas": recibidas, "nuevas": nuevas, "meta": primera_meta}
        items, meta = extraer_items(body)
        if items is None:  # objeto suelto (p. ej. flujo-caja/init)
            return {"estado": "ok (objeto)", "cuerpo": body, "paginas": 1, "recibidas": 0, "nuevas": 0}
        if pagina == desde_pagina:
            primera_meta, tot = meta, total_paginas(meta)
        if not items:
            break
        # El endpoint ignora "page" si devuelve las mismas filas que la página anterior, aunque
        # cambie el orden o algún campo (clientes devuelve siempre los mismos 20, desordenados).
        claves_pag = frozenset(clave_fila(f) for f in items)
        h = huella(items)
        if h in vistas or (claves_ant is not None and claves_pag <= claves_ant):
            break
        vistas.add(h)
        claves_ant = claves_pag
        recibidas += len(items)
        if destino is not None:
            nuevas += destino.agregar(items)
        if progreso is not None:
            progreso.write_text(json.dumps({"ultima_pagina": pagina, "total_paginas": tot}), encoding="utf-8")
        if pagina == desde_pagina or pagina % CADA == 0 or (tot and pagina >= tot):
            de = f"/{tot}" if tot else ""
            log(f"  {etiqueta}: página {pagina}{de} · {recibidas} filas recibidas")
        if tot and pagina >= tot:
            break
        pagina += 1
        time.sleep(PAUSA)
    else:
        return {"estado": f"tope de {MAX_PAGINAS} páginas", "paginas": MAX_PAGINAS,
                "recibidas": recibidas, "nuevas": nuevas, "meta": primera_meta}
    return {"estado": "ok", "paginas": pagina, "recibidas": recibidas, "nuevas": nuevas, "meta": primera_meta}


def leer_jsonl_tolerante(ruta: Path):
    """Como leer_jsonl, pero descarta una última línea cortada por una interrupción."""
    with open(ruta, encoding="utf-8") as fh:
        for linea in fh:
            if not linea.strip():
                continue
            try:
                yield json.loads(linea)
            except json.JSONDecodeError:
                continue


def filtro_fecha_funciona(cx: Chipax, endpoint: str) -> tuple[bool, str]:
    """Pide una sola página del año pasado y revisa que todas las filas sean de ese año."""
    anio = date.today().year - 1
    status, body = cx.get(endpoint, {"page": 1, "fecha_desde": f"{anio}-01-01", "fecha_hasta": f"{anio}-12-31"})
    if status != 200:
        return False, f"el filtro de fecha da HTTP {status}"
    items, _ = extraer_items(body)
    if items is None:
        return False, "respuesta no tabular con filtro"
    if not items:
        return True, "filtro aceptado (año de prueba sin filas)"
    con_fecha = [fechas_de(f) for f in items]
    if not any(con_fecha):
        return False, "las filas no traen campos de fecha para comprobar el filtro"
    fuera = sum(1 for fs in con_fecha if fs and not any(d.startswith(str(anio)) for d in fs))
    if fuera:
        return False, f"Chipax ignora el filtro de fecha ({fuera} de {len(items)} filas fuera de {anio})"
    return True, "filtro respetado"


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


def leer_jsonl(ruta: Path):
    with open(ruta, encoding="utf-8") as fh:
        for linea in fh:
            if linea.strip():
                yield json.loads(linea)


def columnas_jsonl(ruta: Path) -> list[str]:
    cols: dict[str, None] = {}
    for f in leer_jsonl(ruta):
        for k in aplanar(f):
            cols.setdefault(k, None)
    return list(cols)


def finalizar_tabla(jsonl: Path, json_final: Path, csv_final: Path) -> int:
    """jsonl → JSON (lista) y CSV, leyendo de a una fila. Devuelve cantidad de columnas."""
    with open(json_final, "w", encoding="utf-8") as out:
        out.write("[\n")
        primero = True
        with open(jsonl, encoding="utf-8") as fh:
            for linea in fh:
                if not linea.strip():
                    continue
                out.write(("" if primero else ",\n") + linea.rstrip("\n"))
                primero = False
        out.write("\n]\n")
    cols = columnas_jsonl(jsonl)
    with open(csv_final, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for f in leer_jsonl(jsonl):
            w.writerow(aplanar(f))
    return len(cols)


def nombre_archivo(endpoint: str) -> str:
    return endpoint.replace("/", "__")


def descargar_por_ventanas(cx: Chipax, ep: str, destino: Destino, desde: date) -> dict:
    """Recorre el endpoint mes a mes con su par de parámetros de fecha. Si una ventana llega al
    tope de filas del endpoint, la parte en dos hasta que quepa (o sea de un solo día)."""
    p_desde, p_hasta, tope = VENTANAS[ep]
    from datetime import timedelta

    def fin_de_mes(d: date) -> date:
        siguiente = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        return siguiente - timedelta(days=1)

    pendientes = []
    d = date(desde.year, desde.month, 1)
    hoy = date.today()
    while d <= hoy:
        pendientes.append((d, min(fin_de_mes(d), hoy)))
        d = fin_de_mes(d) + timedelta(days=1)

    agregadas, ventanas, al_tope = 0, 0, []
    while pendientes:
        a, b = pendientes.pop(0)
        r = descargar(cx, ep, destino, {p_desde: a.isoformat(), p_hasta: b.isoformat()},
                      etiqueta=f"{ep} {a}..{b}")
        ventanas += 1
        agregadas += r.get("nuevas", 0)
        if r.get("recibidas", 0) >= tope:
            if a < b:
                medio = a + (b - a) // 2
                pendientes[:0] = [(a, medio), (medio + timedelta(days=1), b)]
                continue
            al_tope.append(a.isoformat())
        if r.get("nuevas"):
            log(f"  {ep} {a}..{b}: {r['nuevas']} filas")
    return {"ventanas": ventanas, "agregadas": agregadas, "dias_al_tope": al_tope}


def pagina_para_retomar(cx: Chipax, ep: str, jsonl: Path, progreso: Path) -> int:
    """Página desde la que seguir un endpoint a medias (1 si no hay nada guardado)."""
    if not jsonl.exists():
        return 1
    if progreso.exists():
        try:
            return int(json.loads(progreso.read_text(encoding="utf-8"))["ultima_pagina"]) + 1
        except (ValueError, KeyError):
            pass
    # Sin anotación (corrida anterior a este cambio): se deduce del tamaño de página.
    filas = sum(1 for _ in leer_jsonl_tolerante(jsonl))
    st, body = cx.get(ep, {"page": 1})
    items, _ = extraer_items(body) if st == 200 else (None, {})
    if not filas or not items:
        return 1
    # Páginas completas guardadas = filas // tamaño. Si hubo filas repetidas entre páginas el
    # cálculo queda corto y se repite alguna página: no duplica filas (Destino las descarta).
    return filas // len(items) + 1


def ruts_de_clientes(salida: Path) -> list[str]:
    """RUT de clientes que aparecen en las ventas ya bajadas (dtes y notas de venta)."""
    ruts: list[str] = []
    for ep in ("dtes", "notas-venta"):
        jl = salida / "jsonl" / f"{nombre_archivo(ep)}.jsonl"
        if not jl.exists():
            continue
        for f in leer_jsonl(jl):
            if not isinstance(f, dict):
                continue
            for r in ((f.get("ClienteNormalizado") or {}).get("rut"), (f.get("Cliente") or {}).get("rut"),
                      f.get("rutReceptor"), f.get("rut")):
                if r and r not in ruts:
                    ruts.append(str(r))
    return ruts


def exportar_fichas_clientes(cx: Chipax, salida: Path) -> dict:
    t0 = time.time()
    jsonl = salida / "jsonl" / f"{nombre_archivo('clientes/por-rut')}.jsonl"
    destino = Destino(jsonl)
    ruts = ruts_de_clientes(salida)
    sin_ficha = 0
    for i, rut in enumerate(ruts, 1):
        st, body = cx.get(f"clientes/{rut}", {})
        items, _ = extraer_items(body) if st == 200 else (None, {})
        if items:
            destino.agregar(items)
        elif st == 200 and isinstance(body, dict) and body:
            destino.agregar([body])
        else:
            sin_ficha += 1
        if i % 10 == 0:
            log(f"  clientes/por-rut: {i}/{len(ruts)} RUT consultados")
        time.sleep(PAUSA)
    destino.cerrar()
    info = {"estado": "ok" if ruts else "sin RUT (falta bajar dtes)", "paginas": len(ruts),
            "filas": destino.n, "ruts_consultados": len(ruts), "ruts_sin_ficha": sin_ficha}
    if destino.n:
        info["columnas"] = finalizar_tabla(jsonl, salida / "json" / "clientes__por-rut.json",
                                           salida / "csv" / "clientes__por-rut.csv")
    info["segundos"] = round(time.time() - t0, 1)
    return info


def exportar_endpoint(cx: Chipax, ep: str, salida: Path, verificar_desde: int | None,
                      reanudar: bool = False, historia_desde: date = date(2015, 1, 1)) -> dict:
    if ep == "clientes/por-rut":
        return exportar_fichas_clientes(cx, salida)
    t0 = time.time()
    base = nombre_archivo(ep)
    jsonl = salida / "jsonl" / f"{base}.jsonl"
    progreso = salida / "estado" / f"{base}.progreso.json"
    desde = pagina_para_retomar(cx, ep, jsonl, progreso) if reanudar else 1
    destino = Destino(jsonl, continuar=desde > 1)
    if desde > 1:
        log(f"  {ep}: retomando en la página {desde} ({destino.n} filas ya guardadas)")
    r = descargar(cx, ep, destino, desde_pagina=desde, progreso=progreso)
    info: dict = {"estado": r["estado"], "paginas": r.get("paginas", 0)}
    if r.get("meta"):
        info["meta_paginacion"] = r["meta"]

    if ep in VENTANAS and r["estado"] == "ok":
        v = descargar_por_ventanas(cx, ep, destino, historia_desde)
        info["por_ventanas"] = (f"{v['ventanas']} ventanas desde {historia_desde} con "
                                f"{VENTANAS[ep][0]}/{VENTANAS[ep][1]}, +{v['agregadas']} filas")
        if v["dias_al_tope"]:
            info["estado"] = "incompleto (días con más filas que el tope de la API)"
            info["dias_al_tope"] = v["dias_al_tope"]
    elif verificar_desde and ep in CON_FECHA and r["estado"] == "ok" and destino.n:
        funciona, motivo = filtro_fecha_funciona(cx, ep)
        if funciona:
            agregadas = 0
            for anio in range(verificar_desde, date.today().year + 1):
                ra = descargar(cx, ep, destino, {"fecha_desde": f"{anio}-01-01", "fecha_hasta": f"{anio}-12-31"},
                               etiqueta=f"{ep} {anio}")
                agregadas += ra.get("nuevas", 0)
                if ra.get("nuevas"):
                    log(f"  {ep} {anio}: {ra['nuevas']} filas que la descarga completa no trajo")
            info["verificacion_por_anio"] = f"hecha desde {verificar_desde}"
            info["filas_agregadas_por_anio"] = agregadas
        else:
            info["verificacion_por_anio"] = f"omitida: {motivo}"
            log(f"  {ep}: verificación por año omitida ({motivo})")
    destino.cerrar()

    info["filas"] = destino.n
    if "cuerpo" in r:
        (salida / "json" / f"{base}.json").write_text(
            json.dumps(r["cuerpo"], ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if destino.n:
        info["columnas"] = finalizar_tabla(jsonl, salida / "json" / f"{base}.json", salida / "csv" / f"{base}.csv")
        info["rango_fechas"] = destino.rango_fechas()
    else:
        jsonl.unlink(missing_ok=True)
    info["segundos"] = round(time.time() - t0, 1)
    return info


def armar_excel(salida: Path, empresa: str, manifiesto: dict) -> None:
    try:
        from openpyxl import Workbook
    except ImportError:
        log("openpyxl no está instalado: se omite el Excel (los CSV y JSON están completos).")
        return
    wb = Workbook(write_only=True)
    resumen = wb.create_sheet("_resumen")
    resumen.append(["endpoint", "estado", "filas", "páginas", "verificación por año"])
    for ep, i in manifiesto["endpoints"].items():
        resumen.append([ep, i["estado"], i.get("filas", 0), i.get("paginas", 0), i.get("verificacion_por_anio", "")])
    usados: set[str] = set()
    for ep, i in manifiesto["endpoints"].items():
        jsonl = salida / "jsonl" / f"{nombre_archivo(ep)}.jsonl"
        if not i.get("filas") or not jsonl.exists():
            continue
        if i["filas"] >= 1_048_575:
            log(f"{ep}: demasiadas filas para Excel, queda solo en CSV")
            continue
        hoja = re.sub(r"[\[\]:*?/\\]", "_", ep)[:31]
        while hoja in usados:
            hoja = hoja[:28] + f"_{len(usados)}"
        usados.add(hoja)
        ws = wb.create_sheet(hoja)
        cols = columnas_jsonl(jsonl)
        ws.append(cols)
        for f in leer_jsonl(jsonl):
            p = aplanar(f)
            ws.append([p.get(c) for c in cols])
    wb.save(salida / f"chipax_{empresa}.xlsx")
    log(f"Excel: chipax_{empresa}.xlsx")


def main() -> None:
    ap = argparse.ArgumentParser(description="Exporta todo el histórico de Chipax.")
    ap.add_argument("--empresa", required=True, help="Etiqueta de la empresa (m5, cys, ...): va en el nombre de la carpeta.")
    ap.add_argument("--env", help="Archivo .env con CHIPAX_APP_ID y CHIPAX_SECRET (por defecto ./.env junto al script).")
    ap.add_argument("--salida", help="Carpeta de salida (por defecto ~/Downloads/chipax-historico/<empresa>-<fecha>).")
    ap.add_argument("--reanudar", metavar="CARPETA", help="Continúa una corrida cortada: se salta los endpoints ya terminados.")
    ap.add_argument("--solo", nargs="+", help="Solo estos endpoints.")
    ap.add_argument("--sin-probables", action="store_true", help="No intentar endpoints no documentados.")
    ap.add_argument("--verificar-por-anio", type=int, metavar="AÑO",
                    help="Además baja por año desde AÑO los endpoints con fecha (si Chipax respeta el filtro) y agrega lo que falte.")
    ap.add_argument("--historia-desde", default="2015-01-01", metavar="AAAA-MM-DD",
                    help="Inicio de las ventanas de fechas para endpoints que solo entregan lo reciente (cartolas).")
    ap.add_argument("--sin-excel", action="store_true")
    args = ap.parse_args()
    historia_desde = date.fromisoformat(args.historia_desde)

    cargar_env(args.env)
    app_id, secret = os.environ.get("CHIPAX_APP_ID"), os.environ.get("CHIPAX_SECRET")
    if not app_id or not secret:
        sys.exit("Faltan CHIPAX_APP_ID y CHIPAX_SECRET (variables de entorno o archivo .env).")

    if args.reanudar:
        salida = Path(args.reanudar)
        if not salida.is_dir():
            sys.exit(f"No existe la carpeta a reanudar: {salida}")
    elif args.salida:
        salida = Path(args.salida)
    else:
        salida = Path.home() / "Downloads" / "chipax-historico" / f"{args.empresa}-{datetime.now():%Y%m%d-%H%M}"
    repo = Path(__file__).resolve().parents[2]
    if repo in salida.resolve().parents or salida.resolve() == repo:
        sys.exit("La carpeta de salida no puede estar dentro del repo (es público).")
    for sub in ("json", "jsonl", "csv", "estado"):
        (salida / sub).mkdir(parents=True, exist_ok=True)

    endpoints = args.solo or (CONFIRMADOS_CHICOS + DE_LA_WEB + ([] if args.sin_probables else PROBABLES)
                              + CONFIRMADOS_PESADOS + DERIVADOS)
    cx = Chipax(app_id, secret)
    log(f"Sesión iniciada. {len(endpoints)} endpoints por revisar. Salida: {salida}")

    manifiesto = {"empresa": args.empresa, "inicio": datetime.now().isoformat(timespec="seconds"),
                  "base": BASE, "verificar_por_anio_desde": args.verificar_por_anio, "endpoints": {}}
    previo = salida / "manifiesto.json"
    if previo.exists():  # una corrida parcial (--solo) sobre la misma carpeta completa la anterior
        manifiesto["endpoints"] = json.loads(previo.read_text(encoding="utf-8")).get("endpoints", {})

    for n, ep in enumerate(endpoints, 1):
        estado_ep = salida / "estado" / f"{nombre_archivo(ep)}.json"
        if args.reanudar and estado_ep.exists():
            info = json.loads(estado_ep.read_text(encoding="utf-8"))
            if not info["estado"].startswith(("incompleto", "error", "tope")):
                manifiesto["endpoints"][ep] = info
                log(f"[{n}/{len(endpoints)}] {ep}: ya estaba ({info['estado']}, {info.get('filas', 0)} filas)")
                continue
        log(f"[{n}/{len(endpoints)}] {ep}: empezando")
        info = exportar_endpoint(cx, ep, salida, args.verificar_por_anio, reanudar=bool(args.reanudar),
                                 historia_desde=historia_desde)
        estado_ep.write_text(json.dumps(info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        manifiesto["endpoints"][ep] = info
        extra = f", +{info['filas_agregadas_por_anio']} por año" if info.get("filas_agregadas_por_anio") else ""
        log(f"[{n}/{len(endpoints)}] {ep}: {info['estado']} · {info.get('filas', 0)} filas · "
            f"{info['paginas']} págs · {info['segundos']} s{extra}")

    manifiesto["fin"] = datetime.now().isoformat(timespec="seconds")
    (salida / "manifiesto.json").write_text(json.dumps(manifiesto, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if not args.sin_excel:
        armar_excel(salida, args.empresa, manifiesto)

    ok = sum(1 for i in manifiesto["endpoints"].values() if i["estado"].startswith("ok"))
    filas = sum(i.get("filas", 0) for i in manifiesto["endpoints"].values())
    malos = [ep for ep, i in manifiesto["endpoints"].items() if i["estado"].startswith(("incompleto", "error", "tope"))]
    log(f"Listo: {ok} endpoints con datos, {filas} filas en total. Revisa manifiesto.json.")
    if malos:
        log(f"Con problemas ({len(malos)}): {', '.join(malos)}. Reintentar con --reanudar {salida}")


if __name__ == "__main__":
    main()
