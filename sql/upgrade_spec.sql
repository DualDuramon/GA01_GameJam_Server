-- 업그레이드 스펙(강화 기획 데이터). Supabase의 SQL Editor에서 한 번 실행한다.
-- 중간에 실패하면 아무것도 남지 않도록 한 트랜잭션으로 묶는다.
begin;

-- ---------- 테이블 ----------
-- NaN은 Postgres에서 Infinity보다 크므로 < 'Infinity'로 함께 막힌다.
-- real은 3.2를 그대로 돌려준다. double precision으로 바꿔 읽으면 3.200000047이 된다.

create table public.upgrade_specs (
    type text primary key check (type in ('Damage', 'SpellBook', 'Archer', 'Warrior')),
    first_cost double precision not null check (first_cost >= 0 and first_cost < 'Infinity'),
    cost_growth double precision not null check (cost_growth > 0 and cost_growth < 'Infinity'),
    effect_growth double precision check (effect_growth > 0 and effect_growth < 'Infinity'),
    -- 효과 배율은 피해량과 마법서에만 있다. 동료의 배율은 companion_specs에 있다.
    constraint upgrade_specs_effect_growth_type_check
        check ((effect_growth is not null) = (type in ('Damage', 'SpellBook')))
);

create table public.magic_stage_specs (
    stage integer primary key check (stage between 1 and 7),
    name text not null,
    base_damage double precision not null check (base_damage > 0 and base_damage < 'Infinity'),
    radius real not null check (radius > 0 and radius < 'Infinity'),
    cooldown real not null check (cooldown > 0 and cooldown < 'Infinity'),
    fall_duration real not null check (fall_duration > 0 and fall_duration < 'Infinity'),
    cost double precision not null check (cost >= 0 and cost < 'Infinity')
);

create table public.companion_specs (
    type text primary key references public.upgrade_specs (type) check (type in ('Archer', 'Warrior')),
    unlock_jam double precision not null check (unlock_jam >= 0 and unlock_jam < 'Infinity'),
    first_attack_delay real not null check (first_attack_delay >= 0 and first_attack_delay < 'Infinity'),
    base_damage double precision not null check (base_damage > 0 and base_damage < 'Infinity'),
    damage_growth double precision not null check (damage_growth > 0 and damage_growth < 'Infinity'),
    base_range real not null check (base_range > 0 and base_range < 'Infinity'),
    range_step real not null check (range_step >= 0 and range_step < 'Infinity'),
    max_range real not null check (max_range > 0 and max_range < 'Infinity'),
    base_period real not null check (base_period > 0 and base_period < 'Infinity'),
    period_growth double precision not null check (period_growth > 0 and period_growth < 'Infinity'),
    min_period real not null check (min_period > 0 and min_period < 'Infinity'),
    attack_duration real not null check (attack_duration > 0 and attack_duration < 'Infinity')
);

-- ---------- 테이블 권한: FastAPI(service_role)가 읽기만 한다 ----------

alter table public.upgrade_specs enable row level security;
alter table public.magic_stage_specs enable row level security;
alter table public.companion_specs enable row level security;

-- Supabase는 새 테이블에 service_role의 truncate 같은 권한도 기본으로 주므로 함께 회수한다.
revoke all on public.upgrade_specs, public.magic_stage_specs, public.companion_specs
    from public, anon, authenticated, service_role;
grant select on public.upgrade_specs, public.magic_stage_specs, public.companion_specs
    to service_role;

-- ---------- 초기값: 게임의 UpgradeSpecData.asset과 같다 ----------

insert into public.upgrade_specs (type, first_cost, cost_growth, effect_growth) values
    ('Damage', 10, 1.18, 1.22),
    ('SpellBook', 120, 1.9, 1.25),
    ('Archer', 150, 1.25, null),
    ('Warrior', 400, 1.25, null);

insert into public.magic_stage_specs (stage, name, base_damage, radius, cooldown, fall_duration, cost) values
    (1, '단발 운석', 4, 3.2, 0.9, 0.5, 0),
    (2, '단발 운석', 4, 3.2, 0.6, 0.5, 150),
    (3, '단발 운석', 4, 4.2, 0.6, 0.5, 500),
    (4, '3발 매직미사일', 6, 4.2, 0.9, 0.5, 1500),
    (5, '3발 매직미사일', 6, 5.2, 0.9, 0.5, 5000),
    (6, '3발 매직미사일', 6, 5.2, 0.7, 0.5, 15000),
    (7, '메테오', 14, 5.8, 0.8, 0.5, 40000);

insert into public.companion_specs
    (type, unlock_jam, first_attack_delay, base_damage, damage_growth, base_range, range_step, max_range,
     base_period, period_growth, min_period, attack_duration)
values
    ('Archer', 5, 1, 8, 1.22, 3, 0.1, 6, 3, 0.97, 1, 1.5),
    ('Warrior', 10, 3, 60, 1.22, 8, 0.3, 16, 60, 1, 60, 1.5);

-- ---------- 불러오기: 빠진 행은 채우지 않는다. null이나 짧은 목록으로 나가면 FastAPI가 오류로 처리한다 ----------

create function public.load_upgrade_spec()
returns json
language sql
stable
set search_path = ''
as $$
    select json_build_object(
        'magic_stages', (
            select json_agg(m order by m.stage)
            from public.magic_stage_specs m
        ),
        'damage', (
            select json_build_object(
                'first_cost', u.first_cost, 'cost_growth', u.cost_growth, 'effect_growth', u.effect_growth)
            from public.upgrade_specs u
            where u.type = 'Damage'
        ),
        'spell_book', (
            select json_build_object(
                'first_cost', u.first_cost, 'cost_growth', u.cost_growth, 'effect_growth', u.effect_growth)
            from public.upgrade_specs u
            where u.type = 'SpellBook'
        ),
        'companions', (
            select json_agg(json_build_object(
                'type', c.type,
                'unlock_jam', c.unlock_jam,
                'first_attack_delay', c.first_attack_delay,
                'first_cost', u.first_cost,
                'cost_growth', u.cost_growth,
                'base_damage', c.base_damage,
                'damage_growth', c.damage_growth,
                'base_range', c.base_range,
                'range_step', c.range_step,
                'max_range', c.max_range,
                'base_period', c.base_period,
                'period_growth', c.period_growth,
                'min_period', c.min_period,
                'attack_duration', c.attack_duration
            ) order by c.type)
            from public.companion_specs c
            join public.upgrade_specs u on u.type = c.type
        )
    );
$$;

-- ---------- 함수 권한: Postgres 함수는 기본으로 누구나 실행할 수 있어 회수한다 ----------

revoke execute on function public.load_upgrade_spec() from public, anon, authenticated;
grant execute on function public.load_upgrade_spec() to service_role;

commit;
