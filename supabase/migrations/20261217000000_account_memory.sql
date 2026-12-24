-- One bounded snapshot per Clerk account. Only SandyCore can access it.
create table public.account_memory (
    user_id text primary key,
    revision bigint not null default 0,
    entries jsonb not null default '[]'::jsonb,
    constraint account_memory_array check (jsonb_typeof(entries) = 'array'),
    constraint account_memory_capacity check (jsonb_array_length(entries) <= 500)
);
alter table public.account_memory enable row level security;
revoke all on public.account_memory from public, anon, authenticated;
grant select, insert, update on public.account_memory to service_role;
