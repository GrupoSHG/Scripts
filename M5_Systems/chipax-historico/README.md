# Exportación histórica de Chipax

Baja **todo** lo que la API v2 de Chipax entrega de una empresa, para migrar fuera de Chipax.
Solo lee; no escribe nada en Chipax ni en Supabase.

## Uso

```powershell
cd M5_Systems\chipax-historico
python -m pip install -r requirements.txt
# credenciales en un archivo fuera del repo (o .env aquí, que git ignora)
python exportar_chipax.py --empresa m5 --env C:\Users\<usuario>\chipax_m5.env
# segunda pasada recomendada: baja por año y agrega lo que la descarga completa no trajo
python exportar_chipax.py --empresa m5 --env ... --verificar-por-anio 2015
```

Por cada empresa con cuenta en Chipax se corre una vez con sus propias credenciales.

## Qué deja

En `~/Downloads/chipax-historico/<empresa>-<fecha>/` (nunca dentro del repo, que es público):

| Archivo | Contenido |
|---|---|
| `json/<endpoint>.json` | respuesta cruda completa, sin pérdida (la fuente para cargar a otro sistema) |
| `csv/<endpoint>.csv` | la misma tabla aplanada (`a.b.c`), UTF-8 con BOM |
| `chipax_<empresa>.xlsx` | una hoja por endpoint + `_resumen` |
| `manifiesto.json` | por endpoint: estado, filas, páginas, metadata de paginación y rango de fechas |

Endpoints: los documentados (`dtes`, `clientes`, `productos`, `notas-venta`, `movimientos`, `cuentas`,
`cuentas-corrientes`, `lineas-negocio`, `monedas`, `tipos-cuentas`, `flujo-caja/*`), los que ya usa el
Cockpit (`compras`, `gastos`) y otros probables (`honorarios`, `remuneraciones`, `proveedores`, ...). Los
que no existen quedan como `no disponible` en el manifiesto. Por consola solo se imprimen conteos.

## Cómo revisar que está completo

- `manifiesto.json`: ningún endpoint en `incompleto`, `error` ni `tope`; el total de
  `meta_paginacion` debe coincidir con `filas`; `rango_fechas` debe partir en el inicio de la empresa en Chipax.
- `filas_agregadas_por_anio` > 0 indica que la API corta la descarga sin filtro: usar esa corrida.
- Comparar totales por mes de `dtes` (ventas) y `compras` contra el RCV del SII.

## Cómo se comporta la API (corrida real de M5, 10/12/2026)

- El tamaño de página es fijo (20 filas en `clientes`, 50 en `dtes`/`compras`/`gastos`, 500 en
  cartolas): `limit`, `per_page` y similares se ignoran.
- `fecha_desde`/`fecha_hasta` se ignoran en todos los endpoints; por eso la pasada por año se omite sola.
- `clientes` devuelve siempre los mismos 20, desordenados, ignore la página que se pida: los datos de
  cada cliente y proveedor vienen igual dentro de cada DTE y compra.
- `flujo-caja/cartolas` sin filtro da solo la última semana; con `startDate`/`endDate` entrega el
  historial, y el script lo recorre mes a mes desde `--historia-desde` (por defecto 2015-01-01).
- Endpoints con datos en M5: cuentas-corrientes, cuentas, tipos-cuentas, lineas-negocio, monedas,
  flujo-caja (init, categorias, cartolas), clientes, productos, honorarios, remuneraciones, impuestos,
  empresas, dtes, notas-venta, gastos, movimientos, compras. Los demás probables no existen.
- `sondear_paginacion.py` y `sondear_fechas.py` prueban parámetros de un endpoint (solo imprimen conteos).

## Lo que la API no entrega

Los PDF/XML de los DTE (están en el SII), los adjuntos de gastos y la configuración de
reglas. Las rutas internas de contabilidad, F29, guías y OT devuelven 404 con la llave de la API.

## Complemento desde la web (con la sesión del usuario)

Lo que falta se baja a mano desde `app.chipax.com`, sin cambiar nada en la cuenta:

- **Exportar Datos** (`/m/exportables`), un año por vez (2023, 2024, 2025, 2026 hasta hoy), en .xlsx:
  - Documentos: los 8 tipos (facturas de venta y compra, honorarios, boletas de terceros,
    remuneraciones, impuestos, Previred, gastos), con *clasificación* + comentarios y otra vez
    con *conciliación* + comentarios.
  - Movimientos bancarios: todas las cuentas, con *conciliación* + comentarios.
  - Cada exportación llega como zip (Chipax lo descarga solo al terminar; en Chrome queda como
    `.tmp` en Descargas, pero es un zip completo). La lista de "Exportaciones recientes" muestra
    solo las 10 últimas.
- **Libros de Ventas, Compras y Honorarios** por mes: `/contabilidad/<libro>/<año>/<mes>/excel`
  (`libro_ventas`, `libro_compras`, `libro_honorarios`). La conciliación bancaria de esa
  sección no tiene Excel: la cubren las cartolas con conciliación.

En M5 (11/12/2026) quedó en `<salida>/web/`: `exportables/zips` (12 zips), `exportables/documentos/{clasificacion,conciliacion}`,
`exportables/cartolas/conciliacion` y `libros/`.

## Cargar en Supabase (esquema `chipax`)

1. Aplicar `supabase_chipax.sql` (SQL Editor o `supabase --workdir <wd> db query --linked -f supabase_chipax.sql`).
2. `python cargar_supabase.py --salida <carpeta del export> --workdir <wd>`. `<wd>` es una carpeta
   fuera del repo con `supabase/.temp/project-ref` = `ffxopvzxyeacpbtxuagu`.

Queda en dos tablas, con cada registro completo en `datos` (jsonb):
- `chipax.api_filas`: una fila por registro de la API (`endpoint`, `clave`, `fecha`);
- `chipax.web_filas`: una fila por fila de los Excel de la web (`origen`, `archivo`, `hoja`, `fila`).

Hay 4 vistas: `chipax.compras`, `ventas`, `cartolas` y `gastos`. La carga es re-ejecutable (upsert).

Solo `service_role` puede leer el esquema, porque tiene sueldos y datos bancarios. Los lotes `.sql`
llevan datos y se escriben fuera del repo.

## Archivos guardados en Chipax (XML y PDF)

`descargar_adjuntos.py --salida <carpeta> --env <.env>` baja a `<salida>/adjuntos/`:
- los XML de las facturas de compra y de venta (`urlXmlPublica`, servidos por `manhattan.chipax.com`);
- los PDF de honorarios (`urlPdf`, enlaces de S3 que vencen; el script los pide de nuevo a la API).

`indice.csv` anota el estado de cada archivo. Algunas compras dan 404 porque Chipax no tiene su
XML: esos se sacan del SII. Los gastos no traen adjuntos en la API.

## Corte final antes de cerrar la cuenta

Hay que repetir todo después del último día cargado en Chipax y antes de dar de baja la cuenta,
para llevarse lo ingresado desde la primera exportación:

1. `python exportar_chipax.py --empresa m5 --env <.env>` (carpeta nueva con la fecha del día).
2. `python descargar_adjuntos.py --salida <carpeta nueva> --env <.env>`.
3. Desde la web (`/m/exportables`) volver a exportar el año en curso: documentos con clasificación,
   documentos con conciliación y cartolas con conciliación. Bajar también los libros de los meses
   que falten. Dejar todo en `<carpeta nueva>/web/` con la misma estructura.
4. `python cargar_supabase.py --salida <carpeta nueva> --workdir <wd>`. Como hace upsert, actualiza
   lo que cambió y agrega lo nuevo sin duplicar.
