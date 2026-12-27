-- ═══════════════════════════════════════════════════════════════════════════
--  database_queries.sql
--  همه‌ی کوئری‌های دیتابیس پروژه (Supabase / PostgreSQL)
-- ═══════════════════════════════════════════════════════════════════════════
--
--  ✅ این فایل «مستقیم» توی Supabase → SQL Editor قابل اجراست.
--     هر کوئری یه دستور PREPARE با اسم مشخصه ($1, $2, ... = پارامترها).
--     اجرای فایل فقط کوئری‌ها رو «آماده» می‌کنه و به داده دست نمی‌زنه.
--
--  طرز استفاده (توی همون session / همون اجرا):
--     execute settings_get('active_shift');
--     execute accounts_by_shift('2');
--     execute settings_set('warp_pool_target', '300');
--
--  ⚠️ دستورهای PREPARE فقط تا پایان همون session زنده‌ان؛ برای استفاده‌ی بعدی
--     دوباره فایل (یا فقط دستور مورد نظر) رو اجرا کن.
--  ⚠️ اول database_schema.sql رو اجرا کن تا جدول‌ها وجود داشته باشن.
--
--  فهرست:  ۱) settings   ۲) accounts   ۳) debug_log
--          ۴) groups     ۵) channels   ۶) texts   ۷) bot_starts
--          ۸) splus_* (ربات فروش)
--
--  هر کوئری با [تابع_پایتون] مشخص شده؛ [PY] یعنی توی کد اصلی فیلتر/شمارشش
--  داخل پایتون انجام می‌شه و اینجا معادل بهینه‌ی SQLش نوشته شده.
-- ═══════════════════════════════════════════════════════════════════════════

deallocate all;   -- اجرای مجدد فایل توی همون session خطا نده


-- ═══════════════════════════════════════════════════════════════════════════
-- ۱) settings
-- ═══════════════════════════════════════════════════════════════════════════

-- [get_setting]
prepare settings_get (text) as
  select value from settings where key = $1 limit 1;

-- [set_setting] مقدار همیشه به متن تبدیل می‌شه
prepare settings_set (text, text) as
  insert into settings (key, value) values ($1, $2)
  on conflict (key) do update set value = excluded.value;

-- [init_db] ساخت کلید پیش‌فرض؛ اگه بود دست نمی‌زنه (ignore_duplicates)
prepare settings_seed_default (text, text) as
  insert into settings (key, value) values ($1, $2)
  on conflict (key) do nothing;

-- [get_all_settings]
prepare settings_get_all as
  select key, value from settings;


-- ═══════════════════════════════════════════════════════════════════════════
-- ۲) accounts
-- ═══════════════════════════════════════════════════════════════════════════

-- [_fetch_all] خوندن صفحه‌به‌صفحه (۱۰۰۰ تایی)؛ $1 = offset
prepare accounts_page (integer) as
  select * from accounts order by id limit 1000 offset $1;

-- [get_all_accounts] فقط اکانت‌های دارای سشن  [PY]
prepare accounts_all_with_session as
  select * from accounts where session_encrypted is not null order by id;

-- [get_accounts_by_admin] اکانت‌های یک ادمین  [PY]
prepare accounts_by_admin (bigint) as
  select * from accounts
  where session_encrypted is not null and added_by = $1
  order by id;

-- [get_admin_account_counts] تعداد اکانت هر ادمین؛ added_by خالی = unassigned  [PY]
prepare accounts_count_by_admin as
  select added_by, count(*) as cnt from accounts group by added_by;

-- [get_account / get_session]
prepare accounts_get_by_phone (text) as
  select * from accounts where phone = $1 limit 1;

-- [bot/handlers.py → info] یک اکانت با id
prepare accounts_get_by_id (bigint) as
  select * from accounts where id = $1 limit 1;

-- [get_accounts_by_shift]
prepare accounts_by_shift (text) as
  select * from accounts where shift = $1;

-- [add_account] بار هر شیفت برای انتخاب کم‌بارترین شیفت  [PY]
prepare accounts_shift_loads as
  select shift, count(*) as cnt from accounts group by shift;

-- [add_account] درج اکانت جدید ($1 phone, $2 session رمزشده, $3 proxy_port,
-- $4 shift, $5 added_by). status همیشه idle
prepare accounts_insert (text, text, integer, text, bigint) as
  insert into accounts (phone, session_encrypted, proxy_port, shift, status, added_by)
  values ($1, $2, $3, $4, 'idle', $5)
  returning id;

-- [add_account] fallback وقتی ستون added_by وجود نداشته
prepare accounts_insert_no_admin (text, text, integer, text) as
  insert into accounts (phone, session_encrypted, proxy_port, shift, status)
  values ($1, $2, $3, $4, 'idle')
  returning id;

-- [update_account_status] با flood_until ($1 status, $2 error, $3 until, $4 phone)
prepare accounts_set_status_until (text, text, timestamptz, text) as
  update accounts set status = $1, last_error = $2, flood_until = $3
  where phone = $4;

-- [update_account_status] بدون flood_until ($1 status, $2 error, $3 phone)
prepare accounts_set_status (text, text, text) as
  update accounts set status = $1, last_error = $2
  where phone = $3;

-- [update_account_shift] و [migrate_shifts] ($1 shift, $2 phone)
prepare accounts_set_shift (text, text) as
  update accounts set shift = $1
  where phone = $2 and session_encrypted is not null;

-- [set_status_bulk] تغییر دسته‌ای وضعیت (کد هر بار ۱۰۰ شماره می‌فرسته)
-- $1 status جدید، $2 آرایه‌ی شماره‌ها؛ فقط اکانت‌های online/idle عوض می‌شن
prepare accounts_set_status_bulk (text, text[]) as
  update accounts set status = $1
  where phone = any($2) and status in ('online', 'idle');

-- [migrate_shifts] لیست اکانت‌ها برای پخش شیفت
prepare accounts_list_for_shift_migration as
  select id, phone, shift from accounts order by id;

-- [delete_account / purge_account]
prepare accounts_delete (text) as
  delete from accounts where phone = $1;

-- [count_by_status]  [PY]
prepare accounts_count_by_status as
  select status, count(*) as cnt from accounts group by status;

-- [bot/handlers.py → cleanup] تعداد اکانت‌های flood و آزادسازی‌شون
prepare accounts_flood_count as
  select count(id) from accounts where status = 'flood';

prepare accounts_flood_release as
  update accounts set status = 'idle', flood_until = null where status = 'flood';


-- ═══════════════════════════════════════════════════════════════════════════
-- ۳) debug_log
-- ═══════════════════════════════════════════════════════════════════════════

-- [debug_log → _log_worker] ($1 module, $2 step, $3 status, $4 message)
prepare debuglog_insert (text, text, text, text) as
  insert into debug_log (module, step, status, message) values ($1, $2, $3, $4);

-- [count_debug_log_since] ($1 step, $2 ساعت؛ پیش‌فرض کد = 24)
prepare debuglog_count_since (text, integer) as
  select count(id) from debug_log
  where step = $1 and created_at >= now() - make_interval(hours => $2);

-- [chart_reads_last_12h] خوانش‌های موفق ۱۲ ساعت اخیر به تفکیک ساعت (UTC)
prepare debuglog_chart_12h as
  select to_char(created_at at time zone 'utc', 'HH24') as h, count(*) as ok
  from debug_log
  where step = 'read_done' and status = 'RESULT'
    and created_at >= now() - interval '12 hours'
  group by 1
  order by 1;


-- ═══════════════════════════════════════════════════════════════════════════
-- ۴) groups  (ربات جوین اجباری — bot.py)
-- ═══════════════════════════════════════════════════════════════════════════

-- [get_group]
prepare groups_get (bigint) as
  select * from groups where group_id = $1;

-- [get_groups_by_owner]
prepare groups_by_owner (bigint) as
  select * from groups where owner_user_id = $1 order by created_at;

-- [register_group] ($1 group_id, $2 owner_user_id, $3 title)
prepare groups_register (bigint, bigint, text) as
  insert into groups (group_id, owner_user_id, title) values ($1, $2, $3)
  on conflict (group_id) do update
    set owner_user_id = excluded.owner_user_id, title = excluded.title;

-- [unregister_group] سه کوئری پشت‌سرهم: groups، channels، texts
prepare groups_delete (bigint) as
  delete from groups where group_id = $1;

-- [set_warn_delete_seconds] ($1 ثانیه، $2 group_id)
prepare groups_set_warn_seconds (numeric, bigint) as
  update groups set warn_delete_seconds = $1 where group_id = $2;

-- [on_chat_member_updated → _all_groups]
prepare groups_all_ids as
  select group_id from groups;


-- ═══════════════════════════════════════════════════════════════════════════
-- ۵) channels
-- ═══════════════════════════════════════════════════════════════════════════

-- [unregister_group]
prepare channels_delete_by_group (bigint) as
  delete from channels where group_id = $1;

-- [add_item] آیا از قبل هست؟ ($1 chat_id, $2 group_id)
prepare channels_find (text, bigint) as
  select id, start_members from channels where chat_id = $1 and group_id = $2;

-- [add_item] درج/به‌روزرسانی
-- ($1 kind, $2 chat_id, $3 group_id, $4 owner_user_id, $5 title, $6 invite_link, $7 start_members)
-- مقدار قبلی start_members حفظ می‌شه؛ فقط اگه خالی بود پر می‌شه.
prepare channels_upsert (text, text, bigint, bigint, text, text, bigint) as
  insert into channels (kind, chat_id, group_id, owner_user_id, title, invite_link, start_members)
  values ($1, $2, $3, $4, $5, $6, $7)
  on conflict (chat_id, group_id) do update
    set kind = excluded.kind,
        owner_user_id = excluded.owner_user_id,
        title = excluded.title,
        invite_link = excluded.invite_link,
        start_members = coalesce(channels.start_members, excluded.start_members);

-- [update_item_link] ($1 invite_link, $2 id)
prepare channels_set_link (text, bigint) as
  update channels set invite_link = $1 where id = $2;

-- [remove_item_by_id] اگه ردیفی برگرده یعنی حذف شد
prepare channels_delete (bigint) as
  delete from channels where id = $1 returning id;

-- [_fetch_items_for_group] آیتم‌های گروه + آیتم‌های سراسری (group_id = 0)
prepare channels_for_group (bigint) as
  select * from channels where group_id in (0, $1) order by id;

-- [set_item_expiry] ($1 expires_at یا NULL، $2 id)
prepare channels_set_expiry (timestamptz, bigint) as
  update channels set expires_at = $1 where id = $2;

-- [set_item_quota] با baseline ($1 limit, $2 baseline, $3 id)
prepare channels_set_quota (bigint, bigint, bigint) as
  update channels
  set member_limit = $1, quota_done = false, start_members = $2, peak_members = 0
  where id = $3;

-- [set_item_quota] بدون baseline ($1 limit, $2 id)
prepare channels_set_quota_no_baseline (bigint, bigint) as
  update channels set member_limit = $1, quota_done = false where id = $2;

-- [_mark_quota_done]
prepare channels_mark_quota_done (bigint) as
  update channels set quota_done = true where id = $1;

-- [_save_start_members] ($1 value, $2 id)
prepare channels_set_start_members (bigint, bigint) as
  update channels set start_members = $1 where id = $2;

-- [_save_peak_members] ($1 value, $2 id)
prepare channels_set_peak_members (bigint, bigint) as
  update channels set peak_members = $1 where id = $2;

-- [on_chat_member_updated → _find_groups] این چت توی کدوم گروه‌ها اجباریه؟
-- (آیتم‌های kind='bot' حساب نمی‌شن)
prepare channels_groups_for_chat (text) as
  select group_id from channels where chat_id = $1 and kind <> 'bot';


-- ═══════════════════════════════════════════════════════════════════════════
-- ۶) texts
-- ═══════════════════════════════════════════════════════════════════════════

-- [get_text] ($1 key, $2 group_id) — اگه نبود، کد مقدار پیش‌فرضش رو استفاده می‌کنه
prepare texts_get (text, bigint) as
  select value from texts where key = $1 and group_id = $2;

-- [set_text] ($1 key, $2 group_id, $3 value)
prepare texts_set (text, bigint, text) as
  insert into texts (key, group_id, value) values ($1, $2, $3)
  on conflict (key, group_id) do update set value = excluded.value;

-- [unregister_group]
prepare texts_delete_by_group (bigint) as
  delete from texts where group_id = $1;


-- ═══════════════════════════════════════════════════════════════════════════
-- ۷) bot_starts
-- ═══════════════════════════════════════════════════════════════════════════

-- [has_started_bot] ($1 bot_username, $2 user_id)
prepare botstarts_has (text, bigint) as
  select user_id from bot_starts
  where bot_username = lower($1) and user_id = $2;

-- [count_bot_starts]
prepare botstarts_count (text) as
  select count(user_id) from bot_starts where bot_username = lower($1);

-- [record_bot_start] تکراری بی‌اثره
prepare botstarts_record (text, bigint) as
  insert into bot_starts (bot_username, user_id) values (lower($1), $2)
  on conflict (bot_username, user_id) do nothing;


-- ═══════════════════════════════════════════════════════════════════════════
-- ۸) ربات فروش SroushPlus  (splus_sales_bot.py)
-- ═══════════════════════════════════════════════════════════════════════════

-- ── splus_users ─────────────────────────────────────────────────────────────

-- [_get_user]
prepare splus_user_get (bigint) as
  select * from splus_users where user_id = $1 limit 1;

-- [_upsert_user] ($1 user_id, $2 first_name, $3 username) — اگه بود دست نمی‌زنه
prepare splus_user_upsert (bigint, text, text) as
  insert into splus_users (user_id, first_name, username) values ($1, $2, $3)
  on conflict (user_id) do nothing;

-- [_accept_terms]
prepare splus_user_accept_terms (bigint) as
  update splus_users set accepted_terms = true where user_id = $1;

-- [_all_users]
prepare splus_users_all as
  select * from splus_users order by created_at desc;

-- [_wallet_balance]
prepare splus_wallet_balance (bigint) as
  select wallet from splus_users where user_id = $1 limit 1;

-- ── splus_country_prices ────────────────────────────────────────────────────

-- [_get_countries / _get_all_countries_with_count]
prepare splus_countries_all as
  select * from splus_country_prices order by country;

-- [_count_available_by_country]  [PY]
prepare splus_countries_available_count as
  select country, count(*) as available_count
  from splus_virtual_numbers where sold = false group by country;

-- [_get_price]
prepare splus_price_get (text) as
  select price from splus_country_prices where country = $1 limit 1;

-- [پرچم کشور]
prepare splus_flag_get (text) as
  select flag from splus_country_prices where country = $1 limit 1;

-- [_set_price] ($1 country, $2 price, $3 flag)
prepare splus_price_set (text, bigint, text) as
  insert into splus_country_prices (country, price, flag) values ($1, $2, $3)
  on conflict (country) do update set price = excluded.price, flag = excluded.flag;

-- [_delete_country] شماره‌های اون کشور هم cascade حذف می‌شن
prepare splus_country_delete (text) as
  delete from splus_country_prices where country = $1;

-- ── splus_virtual_numbers ───────────────────────────────────────────────────

-- [_available_numbers]
prepare splus_numbers_available (text) as
  select * from splus_virtual_numbers where country = $1 and sold = false order by id;

-- [_add_number] ($1 country, $2 phone)
prepare splus_number_add (text, text) as
  insert into splus_virtual_numbers (country, phone) values ($1, $2);

-- [_delete_number]
prepare splus_number_delete (bigint) as
  delete from splus_virtual_numbers where id = $1;

-- [_get_number]
prepare splus_number_get (bigint) as
  select * from splus_virtual_numbers where id = $1 limit 1;

-- [_mark_sold] ($1 user_id, $2 number_id)
prepare splus_number_mark_sold (bigint, bigint) as
  update splus_virtual_numbers
  set sold = true, sold_to = $1, sold_at = now()
  where id = $2;

-- [_restore_number] برگردوندن به لیست فروش
prepare splus_number_restore (bigint) as
  update splus_virtual_numbers
  set sold = false, sold_to = null, sold_at = null
  where id = $1;

-- [_sold_numbers]
prepare splus_numbers_sold as
  select * from splus_virtual_numbers where sold = true order by sold_at desc;

-- [_sync_numbers_from_accounts] همگام‌سازی از اکانت‌ها
prepare splus_sync_existing_phones as
  select phone from splus_virtual_numbers;

prepare splus_sync_known_countries as
  select country from splus_country_prices;

-- ($1 country, $2 flag) — کشور جدید با قیمت صفر
prepare splus_sync_insert_country (text, text) as
  insert into splus_country_prices (country, price, flag) values ($1, 0, $2);

-- ── splus_orders ────────────────────────────────────────────────────────────

-- [_create_order] ($1 user_id, $2 number_id, $3 phone, $4 amount)
prepare splus_order_create (bigint, bigint, text, bigint) as
  insert into splus_orders (user_id, number_id, phone, amount)
  values ($1, $2, $3, $4)
  returning id;

-- [_get_order]
prepare splus_order_get (bigint) as
  select * from splus_orders where id = $1 limit 1;

-- [_update_order] در کد ستون‌ها داینامیکن (kwargs). اینجا ستونی که NULL بدی
-- دست‌نخورده می‌مونه.
-- ($1 id, $2 status, $3 receipt_file_id, $4 is_photo, $5 admin_msgs, $6 confirmed_at)
prepare splus_order_update (bigint, text, text, boolean, jsonb, timestamptz) as
  update splus_orders
  set status          = coalesce($2, status),
      receipt_file_id = coalesce($3, receipt_file_id),
      is_photo        = coalesce($4, is_photo),
      admin_msgs      = coalesce($5, admin_msgs),
      confirmed_at    = coalesce($6, confirmed_at)
  where id = $1;

-- [_get_user_orders] ۲۰ سفارش آخر یک کاربر
prepare splus_orders_by_user (bigint) as
  select * from splus_orders where user_id = $1 order by created_at desc limit 20;

-- [_all_orders] آخرین سفارش‌ها؛ $1 = limit (پیش‌فرض کد: 50)
prepare splus_orders_all (integer) as
  select * from splus_orders order by created_at desc limit $1;

-- ── کیف پول ─────────────────────────────────────────────────────────────────

-- [_wallet_add / _wallet_deduct] هر کدوم دو کوئری جدا:
-- ۱) تغییر موجودی ($1 موجودی جدید، $2 user_id)
prepare splus_wallet_set_balance (bigint, bigint) as
  update splus_users set wallet = $1 where user_id = $2;

-- ۲) ثبت تراکنش ($1 user_id, $2 amount: مثبت=شارژ، منفی=برداشت, $3 note)
prepare splus_wallet_txn_add (bigint, bigint, text) as
  insert into splus_wallet_txns (user_id, amount, note) values ($1, $2, $3);

-- [_wallet_history] ۱۰ تراکنش آخر
prepare splus_wallet_history (bigint) as
  select * from splus_wallet_txns where user_id = $1 order by created_at desc limit 10;

-- ── splus_support_threads ───────────────────────────────────────────────────

-- [_open_support_thread] اول دنبال تیکت باز…
prepare splus_support_find_open (bigint) as
  select id from splus_support_threads where user_id = $1 and open = true limit 1;

-- …و اگه نبود تیکت جدید
prepare splus_support_create (bigint) as
  insert into splus_support_threads (user_id, last_msg_from) values ($1, 'user')
  returning id;

-- [_get_support_thread]
prepare splus_support_get (bigint) as
  select * from splus_support_threads where id = $1 limit 1;

-- [_close_support_thread]
prepare splus_support_close (bigint) as
  update splus_support_threads set open = false where id = $1;
