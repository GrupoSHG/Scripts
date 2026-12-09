"""Pasa al pipeline Vendido las oportunidades del CRM de Polchile (GoHighLevel) cuya cotización ya
se transformó en NV en Manager (reunión comercial de dic 2026: "transformo la cotización en NV
en Manager y me olvido"; hoy un tercio de las NV se quedan en el pipeline de cotizaciones).

Cruza shg_dashboards.nv_cotizacion (NV -> número de cotización, extracto diario del pipeline de
Manager, ConsultasSQL/NV_Cotizacion.sql) con polchile_crm.oportunidades (copia del CRM que deja
sync_ghl_polchile.py; cada oportunidad trae la cotización en campos->>'numcot'). Para cada NV de
los últimos --dias días cuya cotización tiene oportunidad pero ninguna en Vendido, mueve la más
reciente (abierta primero) a Vendido / "NV creada", estado ganada, y agrega " / NV <número>" al
nombre si no lo trae (el formato que usan los vendedores: "cot-82268 / NV 14674").
"NV creada" no tiene workflows con avisos al cliente; los de Vendido parten en las etapas
siguientes, que el equipo sigue moviendo a mano.

Sin --aplicar solo simula (lee Supabase, no toca GHL). Con --aplicar necesita el Private
Integration Token con opportunities.write en GHL_POLCHILE_TOKEN_ESCRITURA (el del sync,
GHL_POLCHILE_TOKEN, es de solo lectura). El log solo lleva conteos: el repo es público.

Variables de entorno: SUPABASE_SERVICE_KEY, GHL_POLCHILE_TOKEN_ESCRITURA (solo con --aplicar).
  python Polchile_Systems/ghl_nv_a_vendido.py                 # simula
  python Polchile_Systems/ghl_nv_a_vendido.py --aplicar --max 1
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_ENV):
    for _l in open(_ENV, encoding="utf-8"):
        _k, _, _v = _l.strip().partition("=")
        if _k and not _k.startswith("#"):
            os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

SUPABASE_URL = "https://ffxopvzxyeacpbtxuagu.supabase.co"
SUPABASE_APIKEY = os.environ.get("SUPABASE_APIKEY", "").strip() or "sb_publishable_7UxU-do4iR5rP7Fnx8kQiw_XqDLMaHc"
GHL_API = "https://services.leadconnectorhq.com"
PIPELINE_VENDIDO = "Vendido"
ETAPA_NV_CREADA = "NV creada"
PRIORIDAD_ESTADO = {"open": 0, "won": 1, "abandoned": 2, "lost": 3}


def supabase(tabla, params, esquema):
    """GET paginado a la API REST de Supabase (1.000 filas por página)."""
    filas, desde = [], 0
    while True:
        url = f"{SUPABASE_URL}/rest/v1/{tabla}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={
            "apikey": SUPABASE_APIKEY, "Authorization": "Bearer " + os.environ["SUPABASE_SERVICE_KEY"],
            "Accept-Profile": esquema, "Range": f"{desde}-{desde + 999}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            lote = json.loads(r.read())
        filas += lote
        if len(lote) < 1000:
            return filas
        desde += 1000


def ghl_put(ruta, cuerpo):
    req = urllib.request.Request(f"{GHL_API}{ruta}", data=json.dumps(cuerpo).encode(), method="PUT", headers={
        "Authorization": "Bearer " + os.environ["GHL_POLCHILE_TOKEN_ESCRITURA"], "Version": "2021-07-28",
        "Accept": "application/json", "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (compatible; PolchileDashboardComercial/1.0)"})
    for intento in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(5 * (intento + 1))
                continue
            return e.code
    return 0


def nombre_con_nv(nombre, nv):
    nombre = (nombre or "").strip()
    if re.search(r"\bNV\s*\d+", nombre, re.I):
        return nombre
    return f"{nombre} / NV {nv}" if nombre else f"NV {nv}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true", help="mover en GHL (sin esto solo simula)")
    ap.add_argument("--dias", type=int, default=30, help="NV de los últimos N días (por defecto 30)")
    ap.add_argument("--max", type=int, default=100, help="tope de oportunidades a mover por corrida")
    a = ap.parse_args()

    desde = (dt.date.today() - dt.timedelta(days=a.dias)).isoformat()
    nvs = supabase("nv_cotizacion", {"select": "numnota,numcot,fecha", "fecha": f"gte.{desde}"}, "shg_dashboards")
    etapas = supabase("pipeline_etapas", {"select": "etapa_id,pipeline_id,pipeline_nombre,etapa_nombre"}, "polchile_crm")
    destino = next((e for e in etapas if e["pipeline_nombre"] == PIPELINE_VENDIDO and e["etapa_nombre"] == ETAPA_NV_CREADA), None)
    if not destino:
        sys.exit(f"No encontré la etapa {PIPELINE_VENDIDO} / {ETAPA_NV_CREADA} en polchile_crm.pipeline_etapas")

    cots = sorted({int(n["numcot"]) for n in nvs if n.get("numcot")})
    opps = []
    for i in range(0, len(cots), 200):   # filtro por lotes para no armar una URL gigante
        opps += supabase("oportunidades", {
            "select": "id,nombre,pipeline_nombre,estado,actualizada_en,numcot:campos->>numcot",
            "campos->>numcot": "in.(" + ",".join(map(str, cots[i:i + 200])) + ")"}, "polchile_crm")
    por_cot = {}
    for o in opps:
        por_cot.setdefault(int(o["numcot"]), []).append(o)

    cuenta = {"nv": len(nvs), "ya_en_vendido": 0, "sin_oportunidad": 0, "a_mover": 0, "movidas": 0, "errores": 0}
    for n in sorted(nvs, key=lambda x: x["numnota"]):
        lista = por_cot.get(int(n["numcot"] or 0), [])
        if not lista:
            cuenta["sin_oportunidad"] += 1
            continue
        if any(o["pipeline_nombre"] == PIPELINE_VENDIDO for o in lista):
            cuenta["ya_en_vendido"] += 1
            continue
        cuenta["a_mover"] += 1
        if not a.aplicar or cuenta["movidas"] + cuenta["errores"] >= a.max:
            continue
        o = sorted(lista, key=lambda x: (PRIORIDAD_ESTADO.get(x["estado"], 9), -(dt.datetime.fromisoformat(
            x["actualizada_en"]).timestamp() if x.get("actualizada_en") else 0)))[0]
        estado = ghl_put(f"/opportunities/{o['id']}", {
            "pipelineId": destino["pipeline_id"], "pipelineStageId": destino["etapa_id"],
            "status": "won", "name": nombre_con_nv(o["nombre"], n["numnota"])})
        if 200 <= estado < 300:
            cuenta["movidas"] += 1
        else:
            cuenta["errores"] += 1
            print(f"aviso: GHL respondió HTTP {estado} al mover una oportunidad", flush=True)
            if estado in (401, 403):
                print("El token no tiene permiso de escritura (opportunities.write).")
                break
        time.sleep(0.3)

    print(("APLICADO" if a.aplicar else "SIMULACIÓN") + f" · NV desde {desde}: " + ", ".join(f"{k} {v}" for k, v in cuenta.items()))
    if cuenta["errores"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
