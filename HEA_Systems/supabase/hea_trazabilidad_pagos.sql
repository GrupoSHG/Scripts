-- HEA (Hojalatería El Abuelo): trazabilidad de quién concilia y quién registra
-- el pago del saldo en la planilla de OTs (hea.ots).
--
-- Antes (estado vivo al 02/12/2026): hea.ots guarda conciliado, conciliado_saldo,
-- fecha_saldo, tipo_pago_s, ... pero no quién los marcó ni cuándo. El único
-- trigger es trg_autocorregir_tipo_doc.
--
-- Después:
--   * hea.ots tiene la última marca de cada paso:
--       conciliado_por / conciliado_en             → Conciliado Anticipo
--       conciliado_saldo_por / conciliado_saldo_en → Conciliado Saldo
--       pago_saldo_por / pago_saldo_en             → F. Saldo o Tipo de pago del saldo
--   * hea.ots_historial_pagos guarda TODOS los cambios de los campos de pago
--     (anticipo, fechas, tipos de pago, conciliaciones, pagado_100) con valor
--     anterior, valor nuevo, usuario y hora. Solo lectura para miembros HEA.
--   * El trigger trg_trazabilidad_pagos (SECURITY DEFINER) llena ambos con el
--     usuario de la sesión (auth.uid() / correo del JWT). Si alguien intenta
--     escribir *_por / *_en directamente sin cambiar el campo, se restaura el
--     valor anterior: la marca no se puede falsear desde el navegador.
--   * Cambios hechos con service_role o desde el SQL Editor quedan con el
--     usuario "sistema (<rol>)".
--
-- No afecta: Cockpit (getResumenHEA solo lee), agentes_lectura.
-- Idempotente. Aplicar ANTES de publicar el index.html nuevo (el sitio pide
-- las columnas nuevas en el select y fallaría sin ellas).
-- Aplicar: supabase --workdir <tmp> db query --linked -f hea_trazabilidad_pagos.sql

begin;

alter table hea.ots
  add column if not exists conciliado_por        text,
  add column if not exists conciliado_en         timestamptz,
  add column if not exists conciliado_saldo_por  text,
  add column if not exists conciliado_saldo_en   timestamptz,
  add column if not exists pago_saldo_por        text,
  add column if not exists pago_saldo_en         timestamptz;

create table if not exists hea.ots_historial_pagos (
  id             bigint generated always as identity primary key,
  ot             integer not null,
  campo          text not null,
  valor_anterior text,
  valor_nuevo    text,
  usuario_id     uuid,
  usuario_email  text not null,
  creado_en      timestamptz not null default now()
);
create index if not exists ots_historial_pagos_ot_idx
  on hea.ots_historial_pagos (ot, creado_en desc);

alter table hea.ots_historial_pagos enable row level security;
revoke all on hea.ots_historial_pagos from public, anon, authenticated;
grant select on hea.ots_historial_pagos to authenticated;

drop policy if exists ots_historial_pagos_select_miembros on hea.ots_historial_pagos;
create policy ots_historial_pagos_select_miembros on hea.ots_historial_pagos
  for select to authenticated
  using ((select hea.es_miembro()));
-- Sin políticas de INSERT/UPDATE/DELETE: solo escribe el trigger.

create or replace function hea.fn_trazabilidad_pagos()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid   uuid := auth.uid();
  v_email text;
  v_ahora timestamptz := now();
  v_campo text;
  v_old   text;
  v_new   text;
  v_nuevo jsonb := to_jsonb(new);
  v_viejo jsonb := case when tg_op = 'UPDATE' then to_jsonb(old) else '{}'::jsonb end;
begin
  v_email := coalesce(
    nullif(auth.jwt() ->> 'email', ''),
    (select p.email from hea.profiles p where p.id = v_uid),
    'sistema (' || current_user || ')'
  );

  -- Las marcas solo las pone este trigger.
  if tg_op = 'UPDATE' then
    new.conciliado_por       := old.conciliado_por;
    new.conciliado_en        := old.conciliado_en;
    new.conciliado_saldo_por := old.conciliado_saldo_por;
    new.conciliado_saldo_en  := old.conciliado_saldo_en;
    new.pago_saldo_por       := old.pago_saldo_por;
    new.pago_saldo_en        := old.pago_saldo_en;
  else
    new.conciliado_por := null; new.conciliado_en := null;
    new.conciliado_saldo_por := null; new.conciliado_saldo_en := null;
    new.pago_saldo_por := null; new.pago_saldo_en := null;
  end if;

  if coalesce(new.conciliado, '') is distinct from
     coalesce(case when tg_op = 'UPDATE' then old.conciliado end, '') then
    new.conciliado_por := v_email;
    new.conciliado_en  := v_ahora;
  end if;

  if coalesce(new.conciliado_saldo, '') is distinct from
     coalesce(case when tg_op = 'UPDATE' then old.conciliado_saldo end, '') then
    new.conciliado_saldo_por := v_email;
    new.conciliado_saldo_en  := v_ahora;
  end if;

  if coalesce(new.fecha_saldo, '') is distinct from
       coalesce(case when tg_op = 'UPDATE' then old.fecha_saldo end, '')
     or coalesce(new.tipo_pago_s, '') is distinct from
       coalesce(case when tg_op = 'UPDATE' then old.tipo_pago_s end, '') then
    new.pago_saldo_por := v_email;
    new.pago_saldo_en  := v_ahora;
  end if;

  foreach v_campo in array array[
    'anticipo', 'fecha_anticipo', 'tipo_pago', 'conciliado',
    'saldo', 'fecha_saldo', 'tipo_pago_s', 'conciliado_saldo', 'pagado_100'
  ] loop
    v_old := nullif(v_viejo ->> v_campo, '');
    v_new := nullif(v_nuevo ->> v_campo, '');
    -- 0 y vacío cuentan igual (las filas nuevas nacen con anticipo/saldo 0).
    if v_campo in ('anticipo', 'saldo') then
      if coalesce(v_old::numeric, 0) = coalesce(v_new::numeric, 0) then continue; end if;
    elsif v_old is not distinct from v_new then
      continue;
    end if;
    insert into hea.ots_historial_pagos
      (ot, campo, valor_anterior, valor_nuevo, usuario_id, usuario_email, creado_en)
    values (new.ot, v_campo, v_old, v_new, v_uid, v_email, v_ahora);
  end loop;

  return new;
end
$$;
revoke all on function hea.fn_trazabilidad_pagos() from public, anon, authenticated;

drop trigger if exists trg_trazabilidad_pagos on hea.ots;
create trigger trg_trazabilidad_pagos
  before insert or update on hea.ots
  for each row execute function hea.fn_trazabilidad_pagos();

commit;
