-- Compras por cliente desde 2020 (dic 2026). Tabla shg_dashboards.clientes_compras (la crea el pipeline).
-- Una fila por cliente + compra + vendedor. Compra = Nota de Venta facturada; una factura sin NV
-- es una compra en sí misma ("DOC-<numreg>"). Neto con el mismo cálculo que Ventas_Full.sql
-- (FAV + BOV + NDV - NCV, sin glosas con código '-'); m2 = líneas con unidad M2.
-- dias_cierre = fecha de la NV - fecha de su cotización de origen (NOTV_DB.NUMCOTI = COTI_DB.NUMREG).
-- Esta base (C) parte en ago-2025: lo anterior está congelado en shg_dashboards.clientes_compras_hist_a
-- (base A, misma consulta con base = 'A'). shg_dashboards.recalcular_clientes() junta ambas y rehace
-- clientes_manager / clientes_meson / clientes_proyectos (ver supabase/clientes_meson_proyectos.sql).
WITH lineas AS (
    SELECT
        d.NUMREG,
        d.TIPODOC,
        d.FECHA,
        UPPER(REPLACE(REPLACE(LTRIM(RTRIM(c.RUT)), '.', ''), ' ', '')) AS rut,
        ISNULL(CAST(p.CODIGO AS varchar(20)), '')                      AS cod_vendedor,
        LTRIM(RTRIM(ISNULL(p.NOMBRE, '') + ' ' + ISNULL(p.APELLIDO, ''))) AS vendedor,
        COALESCE(
            nvl.NUMNOTA,
            TRY_CONVERT(int, NULLIF(LTRIM(RTRIM(g.NROPEDIDO)), '')),
            TRY_CONVERT(int, NULLIF(LTRIM(RTRIM(d.NROPEDIDO)), '')),
            TRY_CONVERT(int, NULLIF(LTRIM(RTRIM(fr.NROPEDIDO)), ''))
        ) AS nota_venta,
        CASE WHEN d.TIPODOC = 4 THEN -1 ELSE 1 END
            * dd.CANTIDAD * dd.PRECUNIT * d.TASACBIO * (1 - dd.DESCTO / 100.0) * (1 - d.DCTOPJE / 100.0) AS neto,
        CASE WHEN LTRIM(RTRIM(a.UNIDMED)) = 'M2'
             THEN CASE WHEN d.TIPODOC = 4 THEN -1 ELSE 1 END * dd.CANTIDAD ELSE 0 END AS m2
    FROM DOCU_DB d
    JOIN DOCDE_DB dd      ON dd.NUMRECOR = d.NUMREG
    JOIN ART_DB a         ON a.NREGUIST = dd.NCODART
    LEFT JOIN CLIEN_DB c  ON c.NREGUIST = d.NRUTCLIE
    LEFT JOIN PERSO_DB p  ON p.NUMREG = d.CODVEND
    LEFT JOIN NOTDE_DB nd ON dd.SQNVDET <> 0 AND nd.SEQNVDET = dd.SQNVDET
    LEFT JOIN NOTV_DB nvl ON nvl.NUMREG = nd.NUMRECOR
    LEFT JOIN DOCU_DB g   ON dd.SQGDDET <> 0 AND g.NUMREG = dd.SQGDDET AND g.TIPODOC = 2
    LEFT JOIN DOCU_DB fr  ON d.TIPODOC = 4 AND ISNULL(d.NUMFV, 0) <> 0 AND fr.NUMREG = d.NUMFV
    WHERE d.TIPODOC IN (1, 3, 4, 79)
      AND d.FECHA >= '2020-01-01'
      AND a.CODIGO <> '-'
      AND ISNULL(c.RUT, '') <> ''
),
compras AS (
    SELECT
        l.*,
        CASE WHEN l.nota_venta IS NOT NULL
             THEN 'NV-' + CAST(l.nota_venta AS varchar(20))
             ELSE 'DOC-' + CAST(l.NUMREG AS varchar(20)) END AS compra
    FROM lineas l
)
SELECT
    'C'                                                          AS base,
    k.rut,
    k.compra,
    k.cod_vendedor,
    MAX(k.vendedor)                                              AS vendedor,
    CAST(SUM(k.neto) AS decimal(18, 2))                          AS neto,
    CAST(SUM(k.m2) AS decimal(18, 4))                            AS m2,
    SUM(CASE WHEN k.TIPODOC <> 4 THEN 1 ELSE 0 END)              AS lineas_venta,
    CONVERT(varchar(10), MAX(CASE WHEN k.TIPODOC <> 4 THEN k.FECHA END), 23) AS fecha_compra,
    MAX(CASE WHEN co.FECHA <= n.FECHA THEN DATEDIFF(day, co.FECHA, n.FECHA) END) AS dias_cierre
FROM compras k
LEFT JOIN NOTV_DB n  ON k.nota_venta IS NOT NULL AND n.NUMNOTA = k.nota_venta AND n.FECHA >= '2020-01-01'
LEFT JOIN COTI_DB co ON n.NUMCOTI <> 0 AND co.NUMREG = n.NUMCOTI
GROUP BY k.rut, k.compra, k.cod_vendedor
ORDER BY k.rut, k.compra;
