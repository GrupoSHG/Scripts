-- Clientes Polchile desde 2020: todos / mesón / proyectos (dic 2026).
--
-- Fuentes (bases de Manager):
--   * Base A (Newdata_cv, hasta 31/07/2025): congelada. Se cargó una sola vez en
--     clientes_compras_hist_a y clientes_maestro_hist_a con las mismas consultas
--     ConsultasSQL/Clientes_Compras.sql y Clientes_Maestro.sql (con base = 'A'),
--     desde el SQL Server local donde está restaurada.
--   * Base C (NEWDATA, desde 01/08/2025): el pipeline diario recrea clientes_compras
--     y clientes_maestro con esas consultas y luego llama a recalcular_clientes().
--
-- Criterios:
--   compra          = Nota de Venta facturada (factura sin NV = una compra).
--   monto_comprado  = neto FAV + BOV + NDV - NCV (cálculo de Ventas_Full.sql).
--   m2              = líneas con unidad M2.
--   dias_cierre     = fecha NV - fecha de su cotización de origen.
--   mesón           = ticket promedio < $5 MM Y m2 promedio < 500 Y cierre promedio < 30 días
--                     (sin ninguna compra con cotización no descarta); proyectos = el resto.
--   vendedor        = el de más monto facturado al cliente; vendedor_ultimo = el de la última venta.
--
-- Aplicado a mano el 10/12/2026. Todo es idempotente: se puede volver a correr completo.

-- ── Históricos de la base A (se llenan una sola vez) ─────────────────────────
create table if not exists shg_dashboards.clientes_compras_hist_a (
  base text, rut text, compra text, cod_vendedor text, vendedor text,
  neto double precision, m2 double precision, lineas_venta bigint,
  fecha_compra text, dias_cierre double precision
);
create table if not exists shg_dashboards.clientes_maestro_hist_a (
  base text, nreguist bigint, rut text, razsoc text, razsoc2 text, giro text, direccion text,
  comuna text, ciudad text, telefono text, email text, tipo_cliente text, clase2 text,
  forma_pago text, dias_pago double precision, credito_aprobado double precision, fecha_creacion text
);

-- Las de la base C las recrea el pipeline (bulk_sync_supabase.py) con estos mismos nombres de
-- columna; se crean acá solo para que recalcular_clientes() funcione antes de su primera corrida.
create table if not exists shg_dashboards.clientes_compras (like shg_dashboards.clientes_compras_hist_a);
create table if not exists shg_dashboards.clientes_maestro (like shg_dashboards.clientes_maestro_hist_a);

-- ── Tablas de resultado ──────────────────────────────────────────────────────
do $$
declare t text;
begin
  foreach t in array array['clientes_manager', 'clientes_meson', 'clientes_proyectos'] loop
    execute format($f$
      create table if not exists shg_dashboards.%I (
        rut text primary key, razon_social text, giro text, direccion text, comuna text, ciudad text,
        telefono text, email text, tipo_cliente text, clase2 text, forma_pago text, dias_pago integer,
        credito_aprobado numeric, fecha_creacion date, primera_compra date, ultima_compra date,
        monto_comprado bigint, veces_compro integer, ticket_promedio bigint,
        m2_comprados numeric(14,2), m2_promedio numeric(14,2), compras_con_cotizacion integer,
        dias_cierre_promedio numeric(8,1), dias_cierre_mediana numeric(8,1),
        cod_vendedor text, vendedor text, cod_vendedor_ultimo text, vendedor_ultimo text,
        segmento text, actualizado timestamptz not null default now()
      )$f$, t);
  end loop;
end $$;

comment on table shg_dashboards.clientes_manager is 'Clientes con compras desde 2020 (Manager A + C), con monto, compras y vendedor. La rehace recalcular_clientes() en cada pipeline';
comment on table shg_dashboards.clientes_meson is 'Clientes de mesón: ticket promedio < $5 MM, < 500 m2 promedio y cierre de cotización < 30 días';
comment on table shg_dashboards.clientes_proyectos is 'Clientes de proyectos: los que no cumplen el criterio de mesón';

-- ── Seguridad: solo lectura con sesión, nada para anon ──────────────────────
do $$
declare t text;
begin
  foreach t in array array['clientes_manager', 'clientes_meson', 'clientes_proyectos',
                           'clientes_compras_hist_a', 'clientes_maestro_hist_a',
                           'clientes_compras', 'clientes_maestro'] loop
    execute format('alter table shg_dashboards.%I enable row level security', t);
    execute format('revoke all on shg_dashboards.%I from anon', t);
    execute format('grant select on shg_dashboards.%I to authenticated', t);
    execute format('grant all on shg_dashboards.%I to service_role', t);
    if not exists (select 1 from pg_policies where schemaname = 'shg_dashboards'
                   and tablename = t and policyname = 'lectura_' || t) then
      execute format('create policy %I on shg_dashboards.%I for select to authenticated using (true)',
                     'lectura_' || t, t);
    end if;
  end loop;
end $$;

-- ── RUT normalizado (sin puntos, con guion, K mayúscula) ─────────────────────
create or replace function shg_dashboards.rut_normalizado(p text)
returns text language sql immutable as $$
  select case
    when r ~ '^\d{6,9}-[0-9K]$' then r
    when r ~ '^\d{7,10}$|^\d{6,9}K$' then left(r, -1) || '-' || right(r, 1)
  end
  from (select regexp_replace(upper(coalesce(p, '')), '[^0-9K-]', '', 'g') as r) x
$$;

-- ── Recalcular las 3 tablas ──────────────────────────────────────────────────
-- Lee clientes_compras / clientes_maestro (base C, del pipeline) + los históricos de la base A.
-- Las columnas de las tablas del pipeline se castean a texto/numérico porque el cargador
-- genérico (bulk_sync_supabase.py) adivina los tipos desde el Excel.
create or replace function shg_dashboards.recalcular_clientes()
returns integer language plpgsql
set search_path = shg_dashboards, public
as $$
declare n integer;
begin
  create temp table _lineas on commit drop as
  select base, rut_normalizado(rut::text) as rut, compra::text as compra,
         nullif(regexp_replace(coalesce(cod_vendedor::text, ''), '\.0$', ''), '') as cod_vendedor,
         nullif(vendedor::text, '') as vendedor,
         coalesce(neto, 0)::numeric as neto, coalesce(m2, 0)::numeric as m2,
         coalesce(lineas_venta, 0)::int as lineas_venta,
         left(fecha_compra::text, 10)::date as fecha_compra, dias_cierre::numeric as dias_cierre
  from (select base::text, rut, compra, cod_vendedor, vendedor, neto::double precision as neto,
               m2::double precision as m2, lineas_venta::bigint as lineas_venta, fecha_compra::text as fecha_compra,
               dias_cierre::double precision as dias_cierre
        from clientes_compras_hist_a
        union all
        select base::text, rut::text, compra::text, cod_vendedor::text, vendedor::text, neto::double precision,
               m2::double precision, lineas_venta::bigint, fecha_compra::text, dias_cierre::double precision
        from clientes_compras) u;
  delete from _lineas where rut is null;

  create temp table _compras on commit drop as
  select rut, base, compra, sum(neto) as neto, sum(m2) as m2, sum(lineas_venta) > 0 as es_venta,
         max(fecha_compra) as fecha, max(dias_cierre) as dias_cierre
  from _lineas group by rut, base, compra;

  create temp table _maestro on commit drop as
  select distinct on (rut) *
  from (select rut_normalizado(rut::text) as rut, base::text as base, nreguist::bigint as nreguist,
               coalesce(razsoc2::text, razsoc::text) as razon_social, giro::text as giro,
               direccion::text as direccion, comuna::text as comuna, ciudad::text as ciudad,
               telefono::text as telefono, email::text as email, tipo_cliente::text as tipo_cliente,
               clase2::text as clase2, forma_pago::text as forma_pago, dias_pago::numeric::int as dias_pago,
               credito_aprobado::numeric as credito_aprobado, left(fecha_creacion::text, 10)::date as fecha_creacion
        from clientes_maestro_hist_a
        union all
        select rut_normalizado(rut::text), base::text, nreguist::bigint, coalesce(razsoc2::text, razsoc::text),
               giro::text, direccion::text, comuna::text, ciudad::text, telefono::text, email::text,
               tipo_cliente::text, clase2::text, forma_pago::text, dias_pago::numeric::int,
               credito_aprobado::numeric, left(fecha_creacion::text, 10)::date
        from clientes_maestro) m
  where rut is not null
  order by rut, (base = 'C') desc, nreguist desc;

  truncate clientes_manager, clientes_meson, clientes_proyectos;

  insert into clientes_manager (
    rut, razon_social, giro, direccion, comuna, ciudad, telefono, email, tipo_cliente, clase2,
    forma_pago, dias_pago, credito_aprobado, fecha_creacion, primera_compra, ultima_compra,
    monto_comprado, veces_compro, ticket_promedio, m2_comprados, m2_promedio,
    compras_con_cotizacion, dias_cierre_promedio, dias_cierre_mediana,
    cod_vendedor, vendedor, cod_vendedor_ultimo, vendedor_ultimo, segmento)
  with cli as (
    select rut,
           sum(neto) as neto, sum(m2) as m2,
           count(*) filter (where es_venta) as n,
           min(fecha) filter (where es_venta) as primera, max(fecha) filter (where es_venta) as ultima,
           count(dias_cierre) filter (where es_venta) as n_cot,
           avg(dias_cierre) filter (where es_venta) as dias_prom,
           percentile_cont(0.5) within group (order by dias_cierre) filter (where es_venta) as dias_med
    from _compras group by rut
  ),
  nombres as (
    select distinct on (cod_vendedor) cod_vendedor, vendedor
    from _lineas where cod_vendedor is not null and vendedor is not null
    order by cod_vendedor, fecha_compra desc nulls last
  ),
  vprin as (
    select distinct on (rut) rut, cod_vendedor
    from (select rut, cod_vendedor, sum(neto) as neto from _lineas
          where cod_vendedor is not null group by rut, cod_vendedor) v
    order by rut, neto desc
  ),
  vult as (
    select distinct on (rut) rut, cod_vendedor
    from _lineas where cod_vendedor is not null and lineas_venta > 0
    order by rut, fecha_compra desc nulls last
  ),
  r as (
    select c.*, round(c.neto / c.n) as ticket, round(c.m2 / c.n, 2) as m2_prom, round(c.dias_prom, 1) as dias_p
    from cli c where c.n > 0 and c.neto > 0
  )
  select r.rut, m.razon_social, m.giro, m.direccion, m.comuna, m.ciudad, m.telefono, m.email,
         m.tipo_cliente, m.clase2, m.forma_pago, m.dias_pago, m.credito_aprobado, m.fecha_creacion,
         r.primera, r.ultima, round(r.neto), r.n, r.ticket, round(r.m2, 2), r.m2_prom,
         r.n_cot, r.dias_p, r.dias_med,
         vp.cod_vendedor, np.vendedor, vu.cod_vendedor, nu.vendedor,
         case when r.ticket < 5000000 and r.m2_prom < 500 and (r.dias_p is null or r.dias_p < 30)
              then 'meson' else 'proyecto' end
  from r
  left join _maestro m on m.rut = r.rut
  left join vprin vp on vp.rut = r.rut
  left join nombres np on np.cod_vendedor = vp.cod_vendedor
  left join vult vu on vu.rut = r.rut
  left join nombres nu on nu.cod_vendedor = vu.cod_vendedor;

  get diagnostics n = row_count;
  insert into clientes_meson select * from clientes_manager where segmento = 'meson';
  insert into clientes_proyectos select * from clientes_manager where segmento = 'proyecto';
  return n;
end $$;

revoke all on function shg_dashboards.recalcular_clientes() from public, anon, authenticated;
grant execute on function shg_dashboards.recalcular_clientes() to service_role;
