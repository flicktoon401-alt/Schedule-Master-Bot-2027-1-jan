-- =====================================================================
--  COMPLETE SQL for a NEW Supabase database
--  Supabase -> SQL Editor -> New query -> poora paste karo -> Run (ek baar).
--  Kuch delete nahi karta (sab "if not exists"), isliye dobara chal jaye to bhi safe.
--  Isme Premium emoji login ka table (user_sessions) bhi shamil hai.
-- =====================================================================

-- Master bot ke users
create table if not exists bot_users(
  tg_id      bigint primary key,
  name       text,
  username   text,
  banned     boolean default false,
  created_at timestamptz default now());

-- Har clone bot (parent_id null) aur uska har user/member (parent_id = parent bot ki id)
create table if not exists clones(
  id           bigserial primary key,
  owner_id     bigint not null,
  bot_token    text not null,                 -- Fernet se encrypted
  token_hash   text unique not null,
  bot_username text,
  status       text default 'active',         -- active | paused | invalid
  premium      boolean default false,
  parent_id    bigint references clones(id) on delete cascade,
  created_at   timestamptz default now(),
  constraint clones_parent_owner_uq unique (parent_id, owner_id));
create index if not exists clones_owner_parent_idx on clones(owner_id, parent_id);
create index if not exists clones_username_idx on clones(bot_username);

-- Target channels (har bot/user ke kai channels)
create table if not exists targets(
  id         bigserial primary key,
  clone_id   bigint not null references clones(id) on delete cascade,
  chat_id    bigint not null,
  title      text,
  username   text,
  created_at timestamptz default now(),
  constraint targets_clone_chat_uq unique (clone_id, chat_id));
create index if not exists targets_clone_idx on targets(clone_id);

-- Scheduled posts
create table if not exists scheduled_posts(
  id          bigserial primary key,
  clone_id    bigint references clones(id) on delete cascade,
  kind        text,                           -- text | photo | video | animation | document
  file_id     text,
  html        text,
  override    jsonb,                          -- {"buttons": [...], "src": [chat_id, message_id]}
  run_at      timestamptz,
  sent        boolean default false,
  sent_at     timestamptz,
  notice_chat bigint,
  notice_msg  bigint,
  repeat_rule jsonb);
create index if not exists scheduled_due_idx on scheduled_posts(sent, run_at);
create index if not exists scheduled_clone_due_idx on scheduled_posts(clone_id, sent, run_at);
create index if not exists scheduled_notice_idx on scheduled_posts(sent, notice_msg) where notice_msg is not null;

-- Premium emoji: user ka optional Telegram login (Fernet-encrypted session)
create table if not exists user_sessions(
  clone_id   bigint primary key references clones(id) on delete cascade,
  session    text not null,
  phone      text,
  created_at timestamptz default now());

-- Force Join channels (Admin Panel)
create table if not exists force_join(
  id         bigserial primary key,
  chat_id    bigint unique not null,
  title      text,
  url        text,
  label      text,
  style      text default 'primary',
  created_at timestamptz default now());

-- Admin panel: button emoji + settings
create table if not exists ui_emoji(key text primary key, emoji_id text);
create table if not exists app_settings(key text primary key, value text);

-- Security: service_role key RLS bypass karti hai; anon key ko koi policy nahi
alter table bot_users       enable row level security;
alter table clones          enable row level security;
alter table targets         enable row level security;
alter table scheduled_posts enable row level security;
alter table user_sessions   enable row level security;
alter table force_join      enable row level security;
alter table ui_emoji        enable row level security;
alter table app_settings    enable row level security;

-- service_role (bot ki key) ko access do — naye Supabase projects me ye zaroori hai
grant usage on schema public to service_role;
grant all on all tables    in schema public to service_role;
grant all on all sequences in schema public to service_role;
grant all on all functions in schema public to service_role;
alter default privileges in schema public grant all on tables    to service_role;
alter default privileges in schema public grant all on sequences to service_role;
