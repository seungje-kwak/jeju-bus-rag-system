-- 제주 버스 안내 공개 실험: 저장 표 (Supabase SQL Editor에서 한 번 실행)
-- 브라우저(anon·authenticated)는 아무것도 읽거나 쓸 수 없고, 서버의 비밀 키(service_role)만 쓴다.

create table if not exists public.qa (
  id             uuid primary key,
  created_at     timestamptz not null default now(),
  person         text not null check (char_length(person) <= 16),      -- 같은 사람의 질문을 묶는 임의 번호 (되돌릴 수 없음)
  question       text not null check (char_length(question) <= 500),
  answer         text not null check (char_length(answer) <= 8000),
  has_location   boolean not null default false,                        -- 위치를 켰는지만 (좌표는 저장하지 않음)
  realtime       boolean not null default false,
  turn           integer not null default 1,
  tools          jsonb not null default '[]'::jsonb,                    -- 부른 도구와 인자 (좌표는 '(좌표)'로 가림)
  guard_rejected boolean not null default false,
  model          text,
  sec            real,
  usage          jsonb
);

create table if not exists public.feedback (
  qa_id      uuid primary key references public.qa (id) on delete cascade,  -- 답 하나에 의견 하나, 답을 지우면 함께 지워짐
  created_at timestamptz not null default now(),
  rating     text not null check (rating in ('good', 'bad')),
  comment    text check (char_length(comment) <= 300)
);

create table if not exists public.daily_usage (
  day date primary key,
  n   integer not null default 0
);

-- v2.2 (tasks/prd-origin-dest-walk-v2.2.md 4-13): 질문 없이 쓴 화면 기능 기록. 좌표·주소·검색어·IP는 넣지 않는다
create table if not exists public.events (
  id         bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  person     text not null check (char_length(person) <= 16),      -- qa.person과 같은 방법 (한 사람의 질문과 이어 보기)
  kind       text not null check (kind in ('route', 'stop', 'address', 'alert', 'live')),
  data       jsonb not null default '{}'::jsonb,
  version    text,                                                  -- agent.VERSION
  revision   text                                                   -- Cloud Run 리비전
);
-- v2.5.2 (tasks/prd-next-card-alight-alert-v2.5.2.md FR-47): kind 'alert' = 내릴 곳 알림 켬·울림·끔 (위치 없이).
-- v2.6.1 (tasks/prd-realtime-bus-v2.6.1.md FR-37): kind 'live' = 경로 카드에 실시간을 처음 붙인 때 (찾은 수만, 정류장·노선·시각 없이).
-- 이미 만든 표에는 (제약 이름은 select conname from pg_constraint where conrelid = 'public.events'::regclass; 로 확인):
--   alter table public.events drop constraint if exists events_kind_check;
--   alter table public.events add constraint events_kind_check check (kind in ('route', 'stop', 'address', 'alert', 'live'));

alter table public.qa          enable row level security;
alter table public.feedback    enable row level security;
alter table public.daily_usage enable row level security;
alter table public.events      enable row level security;

revoke all on public.qa, public.feedback, public.daily_usage, public.events from anon, authenticated;
grant select, insert, update, delete on public.qa, public.feedback, public.daily_usage, public.events to service_role;

-- 오늘 질문 수를 하나 늘린다. 한도를 넘으면 false (서버가 꺼졌다 켜져도 하루 한도가 유지되게)
create or replace function public.take_quota(p_cap integer)
returns boolean
language plpgsql
security invoker
set search_path = ''
as $$
begin
  insert into public.daily_usage as u (day, n)
  values ((now() at time zone 'Asia/Seoul')::date, 1)
  on conflict (day) do update set n = u.n + 1 where u.n < p_cap;
  return found;
end;
$$;

revoke execute on function public.take_quota(integer) from public, anon, authenticated;
grant  execute on function public.take_quota(integer) to service_role;
