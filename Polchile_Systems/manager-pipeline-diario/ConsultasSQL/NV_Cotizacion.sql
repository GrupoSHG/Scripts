-- NV -> cotización de origen (dic 2026). Tabla shg_dashboards.nv_cotizacion (la crea el pipeline).
-- NOTV_DB.NUMCOTI es el NUMREG de la cotización en COTI_DB, no su número: el número que ven
-- los vendedores (y el campo "numcot" de la oportunidad en GoHighLevel) es COTI_DB.NUMCOT.
-- La usa Polchile_Systems/ghl_nv_a_vendido.py para pasar al pipeline Vendido las oportunidades
-- cuya cotización ya se transformó en NV en Manager.
SELECT
    n.NUMNOTA                               AS numnota,
    CONVERT(varchar(10), n.FECHA, 23)       AS fecha,
    c.NUMCOT                                AS numcot,
    p.CODIGO                                AS codvend
FROM NOTV_DB n
JOIN COTI_DB c       ON c.NUMREG = n.NUMCOTI
LEFT JOIN PERSO_DB p ON p.NUMREG = n.CODVEND
WHERE n.FECHA >= '2026-01-01'
  AND n.TOTAL <> 0
ORDER BY n.NUMNOTA;
