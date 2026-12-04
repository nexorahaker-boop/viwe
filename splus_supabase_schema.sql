-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
-- SroushPlus Sales Bot — Supabase DDL
-- این رو در Supabase SQL Editor اجرا کن
-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

-- کاربران ربات سروش
create table if not exists splus_users (
  user_id       bigint primary key,
  first_name    text    default '',
  username      text    default '',
  accepted_terms bool   default false,
  wallet        bigint  default 0,
  created_at    timestamptz default now()
);

-- قیمت هر کشور
create table if not exists splus_country_prices (
  country       text    primary key,
  price         bigint  not null,
  flag          text    default ''
);

-- شماره‌های مجازی موجود
create table if not exists splus_virtual_numbers (
  id            bigserial primary key,
  country       text    not null references splus_country_prices(country) on delete cascade,
  phone         text    not null unique,
  sold          bool    default false,
  sold_to       bigint  references splus_users(user_id),
  sold_at       timestamptz
);

-- سفارش‌ها
-- status: pending_payment | pending_confirm | confirmed | delivered | cancelled
create table if not exists splus_orders (
  id              bigserial primary key,
  user_id         bigint  not null references splus_users(user_id),
  number_id       bigint  not null references splus_virtual_numbers(id),
  phone           text    not null,
  amount          bigint  not null,
  status          text    not null default 'pending_payment',
  receipt_file_id text,
  created_at      timestamptz default now(),
  confirmed_at    timestamptz
);

-- تیکت‌های پشتیبانی
create table if not exists splus_support_threads (
  id              bigserial primary key,
  user_id         bigint  not null references splus_users(user_id),
  admin_id        bigint,
  last_msg_from   text    default 'user',
  open            bool    default true,
  created_at      timestamptz default now()
);

-- تراکنش‌های کیف پول
-- amount مثبت = شارژ | منفی = خرید/برداشت
create table if not exists splus_wallet_txns (
  id              bigserial primary key,
  user_id         bigint  not null references splus_users(user_id),
  amount          bigint  not null,
  note            text    default '',
  created_at      timestamptz default now()
);

-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
-- افزودن تنظیمات به جدول settings موجود (ربات ویو)
-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
insert into settings(key, value) values
  ('splus_card_number', ''),
  ('splus_card_owner',  '')
on conflict(key) do nothing;

-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
-- ایندکس‌ها برای سرعت
-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
create index if not exists idx_splus_numbers_country_unsold
  on splus_virtual_numbers(country) where sold = false;

create index if not exists idx_splus_orders_user
  on splus_orders(user_id);

create index if not exists idx_splus_wallet_txns_user
  on splus_wallet_txns(user_id);

create index if not exists idx_splus_support_open
  on splus_support_threads(user_id) where open = true;
