-- ═══════════════════════════════════════════════════════════════════════════
--  database_schema.sql
--  ساختار کامل دیتابیس پروژه (Supabase / PostgreSQL)
--
--  ✅ این فایل «مستقیم» توی Supabase → SQL Editor قابل اجراست (بدون تغییر).
--  ✅ چندبار اجرا کردنش بی‌خطره (همه‌جا if not exists / on conflict).
--
--  کوئری‌های برنامه (SELECT/INSERT/...) توی فایل database_queries.sql هستن.
--
--  ⚠️ ساختار از روی کد استخراج شده؛ اگه دیتابیس زنده‌ات از قبل جدول داره،
--     create table if not exists به جدول‌های موجود دست نمی‌زنه.
-- ═══════════════════════════════════════════════════════════════════════════

-- ═══════════════════════════════════════════════════════════════════════════
-- بخش ۱ — ساختار جدول‌ها (DDL)
-- ═══════════════════════════════════════════════════════════════════════════

-- ── تنظیمات کلی (key/value) ────────────────────────────────────────────────
create table if not exists settings (
  key    text primary key,
  value  text
);

-- ── اکانت‌های تلگرام (سشن‌ها) ──────────────────────────────────────────────
-- status: idle | online | flood | error
-- shift : "1".."N"  (N = settings.num_shifts، پیش‌فرض ۴)
-- session_encrypted: رشته‌ی سشن که با Fernet رمز شده
create table if not exists accounts (
  id                bigserial primary key,
  phone             text not null unique,
  session_encrypted text,
  proxy_port        integer,
  shift             text,
  status            text default 'idle',
  added_by          bigint,                 -- آیدی ادمینی که اکانت رو اضافه کرده
  last_error        text,
  flood_until       timestamptz
);

-- ── لاگ دیباگ (از طریق صف و ترد جدا نوشته می‌شه) ───────────────────────────
create table if not exists debug_log (
  id          bigserial primary key,
  module      text,
  step        text,
  status      text,
  message     text,
  created_at  timestamptz default now()
);

-- ── ربات جوین اجباری: گروه‌های ثبت‌شده ─────────────────────────────────────
create table if not exists groups (
  group_id            bigint primary key,
  owner_user_id       bigint,
  title               text,
  warn_delete_seconds numeric,              -- NULL = پیش‌فرض ۵ ثانیه
  created_at          timestamptz default now()
);

-- ── ربات جوین اجباری: کانال/گروه/ربات‌های اجباری ───────────────────────────
-- kind    : channel | group | bot ...
-- chat_id : آیدی/یوزرنیم چت به‌صورت متن
-- group_id: 0 (GLOBAL_SCOPE) = برای همه‌ی گروه‌ها، وگرنه فقط برای اون گروه
create table if not exists channels (
  id             bigserial primary key,
  kind           text,
  chat_id        text,
  group_id       bigint not null default 0,
  owner_user_id  bigint,
  title          text,
  invite_link    text,
  start_members  bigint,
  peak_members   bigint,
  expires_at     timestamptz,
  member_limit   bigint,
  quota_done     boolean not null default false,
  unique (chat_id, group_id)                -- لازم برای upsert on_conflict
);

-- اگه جدول channels از قبل بدون این ستون‌ها ساخته شده (پیام‌های خطای bot.py):
alter table channels add column if not exists expires_at   timestamptz;
alter table channels add column if not exists member_limit bigint;
alter table channels add column if not exists quota_done   boolean not null default false;

-- ── ربات جوین اجباری: متن‌های قابل‌تنظیم هر گروه ────────────────────────────
create table if not exists texts (
  key       text   not null,
  group_id  bigint not null,
  value     text,
  primary key (key, group_id)
);

-- ── ربات جوین اجباری: کاربرانی که ربات‌های اجباری رو استارت کردن ─────────────
create table if not exists bot_starts (
  bot_username  text   not null,            -- همیشه lowercase
  user_id       bigint not null,
  primary key (bot_username, user_id)
);

-- ── ربات فروش SroushPlus ───────────────────────────────────────────────────
create table if not exists splus_users (
  user_id        bigint primary key,
  first_name     text    default '',
  username       text    default '',
  accepted_terms bool    default false,
  wallet         bigint  default 0,
  created_at     timestamptz default now()
);

create table if not exists splus_country_prices (
  country  text primary key,
  price    bigint not null,
  flag     text default ''
);

create table if not exists splus_virtual_numbers (
  id       bigserial primary key,
  country  text not null references splus_country_prices(country) on delete cascade,
  phone    text not null unique,
  sold     bool default false,
  sold_to  bigint references splus_users(user_id),
  sold_at  timestamptz
);

-- status: pending_payment | pending_confirm | confirmed | delivered | cancelled
create table if not exists splus_orders (
  id               bigserial primary key,
  user_id          bigint not null references splus_users(user_id),
  number_id        bigint not null references splus_virtual_numbers(id),
  phone            text   not null,
  amount           bigint not null,
  status           text   not null default 'pending_payment',
  receipt_file_id  text,
  is_photo         bool   default false,
  admin_msgs       jsonb  default '{}'::jsonb,
  created_at       timestamptz default now(),
  confirmed_at     timestamptz
);
alter table splus_orders add column if not exists is_photo   bool  default false;
alter table splus_orders add column if not exists admin_msgs jsonb default '{}'::jsonb;

create table if not exists splus_support_threads (
  id             bigserial primary key,
  user_id        bigint not null references splus_users(user_id),
  admin_id       bigint,
  last_msg_from  text default 'user',
  open           bool default true,
  created_at     timestamptz default now()
);

-- amount مثبت = شارژ | منفی = خرید/برداشت
create table if not exists splus_wallet_txns (
  id          bigserial primary key,
  user_id     bigint not null references splus_users(user_id),
  amount      bigint not null,
  note        text default '',
  created_at  timestamptz default now()
);

-- ربات از service key سمت سرور کار می‌کنه؛ RLS روی جدول‌های جدید بسته نشه:
alter table splus_users            disable row level security;
alter table splus_country_prices   disable row level security;
alter table splus_virtual_numbers  disable row level security;
alter table splus_orders           disable row level security;
alter table splus_support_threads  disable row level security;
alter table splus_wallet_txns      disable row level security;



-- ── مقدارهای پیش‌فرض settings (بقیه‌ی کلیدها رو init_db() موقع استارت می‌سازه) ──
insert into settings (key, value) values
  ('target_group_id',   '0'),
  ('target_group_id_2', ''),
  ('shift_min_sec',     '1500'),
  ('shift_max_sec',     '2700'),
  ('active_shift',      '1'),
  ('auto_view_enabled', '1'),
  ('fj_enabled',        '0'),
  ('fj_leave_days',     '1'),
  ('fj_acc_count',      '0'),
  ('fj_pending_leaves', '[]'),
  ('splus_card_number', ''),
  ('splus_card_owner',  '')
on conflict (key) do nothing;

-- ═══════════════════════════════════════════════════════════════════════════
-- بخش ۵ — ایندکس‌های پیشنهادی
-- ═══════════════════════════════════════════════════════════════════════════

-- از splus_supabase_schema.sql
create index if not exists idx_splus_numbers_country_unsold
  on splus_virtual_numbers(country) where sold = false;
create index if not exists idx_splus_orders_user        on splus_orders(user_id);
create index if not exists idx_splus_wallet_txns_user   on splus_wallet_txns(user_id);
create index if not exists idx_splus_support_open
  on splus_support_threads(user_id) where open = true;

-- پیشنهادی (بر اساس کوئری‌های بالا؛ اختیاری)
create index if not exists idx_accounts_status          on accounts(status);
create index if not exists idx_accounts_shift           on accounts(shift);
create index if not exists idx_accounts_added_by        on accounts(added_by);
create index if not exists idx_debug_log_step_created   on debug_log(step, created_at);
create index if not exists idx_channels_chat_kind       on channels(chat_id) where kind <> 'bot';
create index if not exists idx_groups_owner             on groups(owner_user_id);




-- ═══════════════════════════════════════════════════════════════════════════
-- مرجع: کلیدهای جدول settings که کد استفاده می‌کنه (مقدار همه متنه)
-- ═══════════════════════════════════════════════════════════════════════════
--  گروه هدف و شیفت:
--    target_group_id, target_group_id_2, group_id, group_id2   گروه(های) هدف
--    active_shift, num_shifts (پیش‌فرض 4)                       شیفت فعال / تعداد شیفت
--    shift_min_sec, shift_max_sec                               بازه‌ی زمانی شیفت
--    auto_view_enabled, view_start_delay, group_action
--    scheduler_mode, smart_interval_sec                         زمان‌بند هوشمند
--  محافظ ویو:
--    vg_min_gap, vg_max_gap, vg_max_views_per_day,
--    vg_total_views_today, vg_counter_date,
--    vg_gap_min_sec, vg_gap_max_sec, vg_daily_quota, vg_today_count   (handlers.py قدیمی)
--  جوین اجباری (fj_*):
--    fj_enabled, fj_leave_days, fj_acc_count, fj_pending_leaves (JSON),
--    fj_batch_size, fj_join_interval_min, fj_forward_enabled,
--    fixed_channel, fixed_channels_v2
--  فروارد:
--    fwd_delay_sec (پیش‌فرض 1), bfwd_delay_sec (پیش‌فرض 5), bfwd_dest_groups
--  WARP:
--    warp_enabled, warp_pool_target
--  امنیت اکانت:
--    global_two_step_pass, global_two_step_pass_old
--  ربات فروش:
--    splus_card_number, splus_card_owner
