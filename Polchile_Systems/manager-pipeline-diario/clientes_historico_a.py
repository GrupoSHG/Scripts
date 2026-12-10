"""Carga única del histórico de clientes de la base A de Manager (hasta 31/07/2025).

La base A ya no cambia, así que sus compras y fichas de clientes se suben una sola vez a
shg_dashboards.clientes_compras_hist_a y clientes_maestro_hist_a. El pipeline diario solo
trae la base C (clientes_compras / clientes_maestro) y recalcular_clientes() junta las dos.

Corre las mismas consultas de ConsultasSQL/ (Clientes_Compras.sql y Clientes_Maestro.sql)
contra el SQL Server local donde está restaurada la base A y escribe un .sql con
TRUNCATE + INSERT, para aplicarlo con la CLI (escribe en producción: confirmar antes):

    python clientes_historico_a.py --salida hist_a.sql
    supabase --workdir <carpeta vinculada> db query --linked -f hist_a.sql

Con --base T779354202C --sufijo "" genera en cambio clientes_compras / clientes_maestro
desde la base C local (sirve para la primera carga, antes de que corra el pipeline).
"""
import argparse
import math
import numbers
from pathlib import Path

import pandas as pd
import pyodbc

CARPETA_SQL = Path(__file__).parent / "ConsultasSQL"
CONSULTAS = {"Clientes_Compras": "clientes_compras", "Clientes_Maestro": "clientes_maestro"}


def literal(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "null"
    if isinstance(v, numbers.Number) and not isinstance(v, bool):  # int, float, Decimal, numpy
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="T779354202A")
    ap.add_argument("--sufijo", default="_hist_a")
    ap.add_argument("--servidor", default=r".\SQLEXPRESS")
    ap.add_argument("--salida", default="clientes_hist_a.sql")
    a = ap.parse_args()

    letra = a.base[-1]
    cn = pyodbc.connect(f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={a.servidor};DATABASE={a.base};"
                        "Trusted_Connection=yes;TrustServerCertificate=yes")
    out = ["begin;"]
    for archivo, tabla in CONSULTAS.items():
        texto = (CARPETA_SQL / f"{archivo}.sql").read_text(encoding="utf-8")
        texto = texto.replace("'C'  ", f"'{letra}'  ", 1)  # columna base
        df = pd.read_sql("SET NOCOUNT ON;\n" + texto, cn)
        destino = f"shg_dashboards.{tabla}{a.sufijo}"
        cols = ", ".join(df.columns)
        out.append(f"truncate {destino};")
        filas = df.astype(object).where(df.notna(), None).values.tolist()
        for i in range(0, len(filas), 500):
            valores = ",\n".join("(" + ", ".join(literal(v) for v in f) + ")" for f in filas[i:i + 500])
            out.append(f"insert into {destino} ({cols}) values\n{valores};")
        print(f"{destino}: {len(df):,} filas")
    out.append("select shg_dashboards.recalcular_clientes();")
    out.append("commit;")
    Path(a.salida).write_text("\n".join(out), encoding="utf-8")
    print(f"Escrito {a.salida}")


if __name__ == "__main__":
    main()
