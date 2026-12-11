"""Prueba sin red del exportador con un Chipax simulado.

  python test_exportar.py <carpeta_temporal_fuera_del_repo>
"""
import importlib.util
import json
import os
import pathlib
import shutil
import sys

out = pathlib.Path(sys.argv[1])
shutil.rmtree(out, ignore_errors=True)
spec = importlib.util.spec_from_file_location("ec", pathlib.Path(__file__).with_name("exportar_chipax.py"))
ec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ec)
ec.PAUSA = 0

DTES = [{"id": i, "fechaEmision": f"{2018 + i % 8}-0{1 + i % 9}-15", "Saldo": {"saldoDeudor": i}} for i in range(450)]
OCULTAS = [{"id": 1000 + i, "fechaEmision": "2016-05-01"} for i in range(7)]  # solo aparecen filtrando por año
CLIENTES = [{"id": i, "nombre": f"c{i}"} for i in range(30)]
GASTOS = [{"id": i, "fecha": f"{2019 + i % 5}-03-01"} for i in range(120)]
CARTOLAS = ([{"id": f"m{i}", "fecha": f"2024-03-{1 + i % 28:02d}"} for i in range(600)]      # un mes con 600
            + [{"id": f"n{i}", "fecha": f"2025-{1 + i % 12:02d}-10"} for i in range(240)]   # 20 por mes
            + [{"id": f"r{i}", "fecha": "2026-01-05"} for i in range(18)])
llamadas = {"compras": 0}
paginas_pedidas = []


class Fake:
    def get(self, ep, params):
        assert "limit" not in params
        p, l = params["page"], 200  # Chipax usa tamaño de página fijo
        paginas_pedidas.append((ep, p))
        desde, hasta = params.get("fecha_desde"), params.get("fecha_hasta")
        if ep == "dtes":  # respeta el filtro
            base = [d for d in DTES + OCULTAS if desde <= d["fechaEmision"] <= hasta] if desde else DTES
            tot = max(1, -(-len(base) // l))
            return 200, {"docs": base[(p - 1) * l:p * l], "paginationAttributes": {"totalPages": tot}}
        if ep == "gastos":  # ignora el filtro
            return 200, GASTOS[(p - 1) * l:p * l]
        if ep == "clientes":  # ignora page y además devuelve las filas en otro orden cada vez
            import random
            return 200, random.sample(CLIENTES, len(CLIENTES))
        if ep == "flujo-caja/cartolas":  # sin filtro: última semana; con startDate/endDate: tope 500, lo más nuevo primero
            if "startDate" in params:
                filas = [c for c in CARTOLAS if params["startDate"] <= c["fecha"] <= params["endDate"]]
            else:
                filas = CARTOLAS[-18:]
            return 200, sorted(filas, key=lambda c: c["fecha"], reverse=True)[:500]
        if ep == "flujo-caja/init":
            return 200, {"saldo": 1}
        if ep == "compras":  # sin metadata, limit efectivo 100
            llamadas["compras"] += 1
            todo = [{"id": i} for i in range(250)]
            return 200, todo[(p - 1) * 100:p * 100]
        return 404, None


ec.Chipax = lambda a, b: Fake()
os.environ["CHIPAX_APP_ID"] = "a"
os.environ["CHIPAX_SECRET"] = "b"
eps = ["dtes", "gastos", "clientes", "flujo-caja/init", "compras", "honorarios"]
sys.argv = ["x", "--empresa", "test", "--salida", str(out), "--verificar-por-anio", "2015", "--solo", *eps]
ec.main()
e = json.load(open(out / "manifiesto.json", encoding="utf-8"))["endpoints"]
for k, v in e.items():
    print(k, "|", v["estado"], "|", v.get("filas"), "|", v.get("verificacion_por_anio", ""), "|", v.get("filas_agregadas_por_anio", ""))
assert e["dtes"]["filas"] == 457 and e["dtes"]["filas_agregadas_por_anio"] == 7
assert e["gastos"]["filas"] == 120 and e["gastos"]["verificacion_por_anio"].startswith("omitida")
assert e["clientes"]["filas"] == 30
assert e["compras"]["filas"] == 250
assert e["honorarios"]["estado"] == "no disponible"
assert len(json.load(open(out / "json" / "dtes.json", encoding="utf-8"))) == 457
assert json.load(open(out / "json" / "flujo-caja__init.json", encoding="utf-8")) == {"saldo": 1}

# Reanudar: compras quedó cortado, el resto ya estaba
(out / "estado" / "compras.json").unlink()
antes = llamadas["compras"]
sys.argv = ["x", "--empresa", "test", "--reanudar", str(out), "--sin-excel", "--solo", *eps]
ec.main()
assert llamadas["compras"] > antes
e2 = json.load(open(out / "manifiesto.json", encoding="utf-8"))["endpoints"]
assert e2["dtes"]["filas"] == 457 and e2["compras"]["filas"] == 250

# Retomar a mitad de endpoint: compras cortado después de la página 1 (100 filas guardadas, sin anotación)
jsonl = out / "jsonl" / "compras.jsonl"
lineas = jsonl.read_text(encoding="utf-8").splitlines()[:100]
jsonl.write_text("\n".join(lineas) + "\n{\"id\": 10", encoding="utf-8")  # última línea cortada
(out / "estado" / "compras.json").unlink()
(out / "estado" / "compras.progreso.json").unlink()
paginas_pedidas.clear()
ec.main()
pedidas = [p for ep, p in paginas_pedidas if ep == "compras"]
print("páginas de compras pedidas al retomar:", pedidas)
assert pedidas[0] == 1 and pedidas[1] == 2, pedidas  # sondea el tamaño y sigue en la 2
e3 = json.load(open(out / "manifiesto.json", encoding="utf-8"))["endpoints"]
assert e3["compras"]["filas"] == 250, e3["compras"]

# Cartolas por ventanas, en la misma carpeta: el manifiesto conserva lo anterior
sys.argv = ["x", "--empresa", "test", "--salida", str(out), "--sin-excel", "--historia-desde", "2024-01-01",
            "--solo", "flujo-caja/cartolas"]
ec.main()
e4 = json.load(open(out / "manifiesto.json", encoding="utf-8"))["endpoints"]
print("cartolas:", e4["flujo-caja/cartolas"]["estado"], e4["flujo-caja/cartolas"]["filas"], e4["flujo-caja/cartolas"]["por_ventanas"])
assert e4["flujo-caja/cartolas"]["filas"] == len(CARTOLAS), e4["flujo-caja/cartolas"]
assert e4["dtes"]["filas"] == 457  # no se perdió lo anterior
print("OK", sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()))
