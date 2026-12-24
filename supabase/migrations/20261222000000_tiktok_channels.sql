-- Clerk identifica al propietario de la configuración, no al dueño del canal público.
create table public.tiktok_channels (
    user_id text primary key,
    username text not null check (
        username ~ '^[a-zA-Z0-9_.]{1,24}$' and right(username, 1) <> '.'
    )
);

alter table public.tiktok_channels enable row level security;
revoke all on table public.tiktok_channels from public, anon, authenticated;
grant select, insert, update, delete on table public.tiktok_channels to service_role;
