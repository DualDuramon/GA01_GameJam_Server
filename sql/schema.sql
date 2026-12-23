-- 절벽 마법사 DB. 새 Supabase 프로젝트의 SQL Editor에서 한 번 실행한다.
-- 중간에 실패하면 아무것도 남지 않도록 한 트랜잭션으로 묶는다.
begin;

-- ---------- 테이블 ----------

create table public.player_progress (
    user_id uuid primary key references auth.users (id) on delete cascade,
    -- NaN은 Postgres에서 Infinity보다 크므로 < 'Infinity'로 함께 막힌다.
    experience double precision not null default 0 check (experience >= 0 and experience < 'Infinity'),
    jam double precision not null default 0 check (jam >= 0 and jam < 'Infinity'),
    stage integer not null default 1 check (stage >= 1),
    recovery_end_at timestamptz,
    is_in_boss_battle boolean not null default false,
    updated_at timestamptz not null default now()
);

create table public.player_upgrades (
    user_id uuid not null references auth.users (id) on delete cascade,
    upgrade_type text not null,
    level integer not null,
    primary key (user_id, upgrade_type),
    -- 모르는 강화 이름은 else로 가서 거부된다.
    constraint player_upgrades_level_check check (
        case upgrade_type
            when 'MagicStage' then level between 1 and 7
            when 'Damage' then level >= 1
            when 'SpellBook' then level >= 1
            when 'Archer' then level >= 0
            when 'Warrior' then level >= 0
            else false
        end
    )
);

-- ---------- 테이블 권한: FastAPI(service_role)만 접근한다 ----------

alter table public.player_progress enable row level security;
alter table public.player_upgrades enable row level security;

revoke all on public.player_progress, public.player_upgrades from public, anon, authenticated;
grant select, insert, update on public.player_progress, public.player_upgrades to service_role;

-- ---------- 불러오기: 없는 행만 처음 상태로 만들고 전체를 돌려준다 ----------

create function public.load_or_create_player_data(p_user_id uuid)
returns json
language plpgsql
set search_path = ''
as $$
begin
    insert into public.player_progress (user_id)
    values (p_user_id)
    on conflict do nothing;

    insert into public.player_upgrades (user_id, upgrade_type, level)
    values
        (p_user_id, 'MagicStage', 1),
        (p_user_id, 'Damage', 1),
        (p_user_id, 'SpellBook', 1),
        (p_user_id, 'Archer', 0),
        (p_user_id, 'Warrior', 0)
    on conflict do nothing;

    return (
        select json_build_object(
            'currency', json_build_object('experience', p.experience, 'jam', p.jam),
            'upgrades', (
                select json_object_agg(u.upgrade_type, u.level)
                from public.player_upgrades u
                where u.user_id = p_user_id
            ),
            'progress', json_build_object(
                'stage', p.stage,
                'recovery_end_at', p.recovery_end_at,
                'is_in_boss_battle', p.is_in_boss_battle
            )
        )
        from public.player_progress p
        where p.user_id = p_user_id
    );
end;
$$;

-- ---------- 저장: 두 테이블을 함께 쓴다. 하나라도 실패하면 모두 되돌아간다 ----------

create function public.save_player_data(
    p_user_id uuid,
    p_experience double precision,
    p_jam double precision,
    p_stage integer,
    p_recovery_end_at timestamptz,
    p_is_in_boss_battle boolean,
    p_upgrades jsonb
)
returns timestamptz
language plpgsql
set search_path = ''
as $$
declare
    v_saved_at timestamptz := now();
begin
    insert into public.player_progress
        (user_id, experience, jam, stage, recovery_end_at, is_in_boss_battle, updated_at)
    values
        (p_user_id, p_experience, p_jam, p_stage, p_recovery_end_at, p_is_in_boss_battle, v_saved_at)
    on conflict (user_id) do update set
        experience = excluded.experience,
        jam = excluded.jam,
        stage = excluded.stage,
        recovery_end_at = excluded.recovery_end_at,
        is_in_boss_battle = excluded.is_in_boss_battle,
        updated_at = excluded.updated_at;

    insert into public.player_upgrades (user_id, upgrade_type, level)
    select p_user_id, e.key, e.value::integer
    from jsonb_each_text(p_upgrades) e
    on conflict (user_id, upgrade_type) do update set level = excluded.level;

    return v_saved_at;
end;
$$;

-- ---------- 함수 권한: Postgres 함수는 기본으로 누구나 실행할 수 있어 회수한다 ----------

revoke execute on function public.load_or_create_player_data(uuid)
    from public, anon, authenticated;
revoke execute on function public.save_player_data(uuid, double precision, double precision, integer, timestamptz, boolean, jsonb)
    from public, anon, authenticated;

grant execute on function public.load_or_create_player_data(uuid)
    to service_role;
grant execute on function public.save_player_data(uuid, double precision, double precision, integer, timestamptz, boolean, jsonb)
    to service_role;

commit;
