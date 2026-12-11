-- Histórico de Chipax en Supabase (esquema chipax).
-- Se aplica a mano (SQL Editor o `supabase db query --linked -f`); se puede re-aplicar sin perder datos.
-- Lo carga cargar_supabase.py desde la carpeta que deja exportar_chipax.py.
--
-- Cada fila guarda el registro completo en `datos` (jsonb), sin perder campos.
-- Las vistas de abajo facilitan la lectura de las tablas grandes.
--
-- Acceso: solo service_role. Hay sueldos (remuneraciones) y datos bancarios, así que
-- anon y authenticated no leen nada. Si un dashboard lo necesita, se abre con una política
-- específica para su rol.

create schema if not exists chipax;

-- Filas de la API de Chipax: una fila por registro de cada endpoint.
create table if not exists chipax.api_filas (
  empresa      text        not null,              -- 'm5'
  endpoint     text        not null,              -- 'compras', 'flujo-caja/cartolas', ...
  clave        text        not null,              -- 'id:123' o hash si el registro no trae id
  fecha        date,                              -- fecha principal del registro, si tiene
  datos        jsonb       not null,
  cargado_el   timestamptz not null default now(),
  primary key (empresa, endpoint, clave)
);
create index if not exists api_filas_endpoint_fecha on chipax.api_filas (empresa, endpoint, fecha);

-- Filas de los Excel bajados desde la web (Exportar Datos y libros contables mensuales).
create table if not exists chipax.web_filas (
  empresa      text        not null,
  origen       text        not null,              -- 'documentos/clasificacion', 'documentos/conciliacion', 'cartolas/conciliacion', 'libros'
  archivo      text        not null,              -- nombre del Excel
  hoja         text        not null,
  fila         int         not null,              -- número de fila en la hoja
  datos        jsonb       not null,              -- {encabezado: valor}
  cargado_el   timestamptz not null default now(),
  primary key (empresa, archivo, hoja, fila)
);
create index if not exists web_filas_origen on chipax.web_filas (empresa, origen);

-- Archivos que Chipax guardaba en sus servidores (XML de facturas, PDF de honorarios),
-- bajados con descargar_adjuntos.py. Contenido original, byte a byte.
create table if not exists chipax.archivos (
  empresa      text        not null,
  endpoint     text        not null,              -- 'compras', 'dtes', 'honorarios'
  id_registro  text        not null,              -- id del registro en chipax.api_filas (clave 'id:<id_registro>')
  tipo         text        not null,              -- 'xml' o 'pdf'
  nombre       text        not null,
  bytes        int         not null,
  sha256       text        not null,
  contenido    bytea       not null,
  cargado_el   timestamptz not null default now(),
  primary key (empresa, endpoint, id_registro, tipo)
);
alter table chipax.archivos enable row level security;

alter table chipax.api_filas enable row level security;
alter table chipax.web_filas enable row level security;

revoke all on schema chipax from anon, authenticated;
revoke all on all tables in schema chipax from anon, authenticated;
grant usage on schema chipax to service_role;
grant all on all tables in schema chipax to service_role;

-- Vistas de lectura rápida (mismo acceso restringido).
create or replace view chipax.compras with (security_invoker = true) as
  select empresa, fecha, datos from chipax.api_filas where endpoint = 'compras';
create or replace view chipax.ventas with (security_invoker = true) as
  select empresa, fecha, datos from chipax.api_filas where endpoint = 'dtes';
create or replace view chipax.cartolas with (security_invoker = true) as
  select empresa, fecha, datos from chipax.api_filas where endpoint = 'flujo-caja/cartolas';
create or replace view chipax.gastos with (security_invoker = true) as
  select empresa, fecha, datos from chipax.api_filas where endpoint = 'gastos';

revoke all on all tables in schema chipax from anon, authenticated;
grant select on all tables in schema chipax to service_role;
