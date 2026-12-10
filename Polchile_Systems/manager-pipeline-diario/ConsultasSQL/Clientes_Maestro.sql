-- Ficha de clientes de Manager (dic 2026). Tabla shg_dashboards.clientes_maestro (la crea el pipeline).
-- La usa shg_dashboards.recalcular_clientes() para los datos de contacto de clientes_manager;
-- si un RUT no está en esta base (C), toma la ficha de shg_dashboards.clientes_maestro_hist_a (base A).
SELECT
    'C'                                                          AS base,
    NREGUIST                                                     AS nreguist,
    UPPER(REPLACE(REPLACE(LTRIM(RTRIM(RUT)), '.', ''), ' ', '')) AS rut,
    NULLIF(LTRIM(RTRIM(RAZSOC)), '')                             AS razsoc,
    NULLIF(LTRIM(RTRIM(RAZSOC2)), '')                            AS razsoc2,
    NULLIF(LTRIM(RTRIM(GIRO)), '')                               AS giro,
    NULLIF(LTRIM(RTRIM(DIR)), '')                                AS direccion,
    NULLIF(LTRIM(RTRIM(COMUNA)), '')                             AS comuna,
    NULLIF(LTRIM(RTRIM(CIUDAD)), '')                             AS ciudad,
    NULLIF(LTRIM(RTRIM(FONO)), '')                               AS telefono,
    NULLIF(LTRIM(RTRIM(EMAIL)), '')                              AS email,
    NULLIF(LTRIM(RTRIM(CLASE1)), '')                             AS tipo_cliente,
    NULLIF(LTRIM(RTRIM(CLASE2)), '')                             AS clase2,
    NULLIF(LTRIM(RTRIM(FORMAP)), '')                             AS forma_pago,
    DIASPAGO                                                     AS dias_pago,
    CAST(CRED_APR AS decimal(18, 2))                             AS credito_aprobado,
    CONVERT(varchar(10), FECHACRE, 23)                           AS fecha_creacion
FROM CLIEN_DB
WHERE ISNULL(RUT, '') <> ''
ORDER BY NREGUIST;
