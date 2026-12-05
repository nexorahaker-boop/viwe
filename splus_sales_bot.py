"""
splus_sales_bot.py — ربات فروش شماره مجازی برای سروش‌پلاس
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

ادغام با viwe/main.py:
  در انتهای on_startup() اضافه کن:
      from splus_sales_bot import start_splus_bot
      spawn(start_splus_bot())

متغیرهای .env جدید:
  SPLUS_BOT_TOKEN=<توکن ربات سروش‌پلاس>
  SPLUS_OWNER_ID=64621354
  SPLUS_SUPPORT_IDS=64621354
  SPLUS_API_BASE=https://api.splus.ir/bot

ویژگی‌های جدید:
  ✅ sync خودکار شماره‌های accounts → splus_virtual_numbers
  ✅ تشخیص خودکار کشور از پیش‌شماره بین‌الملل
  ✅ شماره‌های +98 (ایران) به‌طور خودکار حذف می‌شوند
  ✅ فقط قیمت هر کشور رو از پنل مشخص می‌کنی
  ✅ باگ race condition در دریافت کد برطرف شد
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

log = logging.getLogger("splus_sales")

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CONFIG
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

SPLUS_BOT_TOKEN = os.getenv("SPLUS_BOT_TOKEN", "")
SPLUS_API_BASE  = os.getenv("SPLUS_API_BASE", "https://api.splus.ir/bot").rstrip("/")
OWNER_ID        = int(os.getenv("SPLUS_OWNER_ID", "64621354"))
SUPPORT_IDS: List[int] = [
    int(x.strip()) for x in os.getenv("SPLUS_SUPPORT_IDS", str(OWNER_ID)).split(",")
    if x.strip().isdigit()
]
TG_VERIFICATION_BOT = os.getenv("TG_VERIFICATION_BOT", "@VerificationCodes")

CODE_WAIT_SEC        = 90
WALLET_MAX           = 2_000_000
WALLET_WITHDRAW_MIN  = 50_000
# هر چند ثانیه شماره‌های جدید از accounts sync بشن
SYNC_INTERVAL_SEC    = 300  # 5 دقیقه

TERMS_FA = """
📋 *قوانین فروشگاه*

*۱. شرایط عمومی خرید*
▪️ تمامی شماره‌ها از نوع مجازی خارجی و دائمی هستند.
▪️ هر شماره اختصاصی به یک مشتری فروخته می‌شود.

*۲. نحوه تحویل*
▪️ پس از تأیید پرداخت، شماره و کد فعال‌سازی در اختیار شما قرار می‌گیرد.
▪️ کد ورود تنها یک‌بار ارسال می‌شود — از دست دادن آن قابل بازیابی نیست.

*۳. شرایط تعویض و بازگشت وجه*
▪️ در صورت نقص شماره یا کد، درخواست بررسی از طریق پشتیبانی ثبت کنید.
▪️ پس از استفاده موفق، امکان بازگشت وجه صرفاً به دلیل تغییر نظر وجود ندارد.

*۴. مسئولیت خریدار*
▪️ استفاده از شماره برای هرگونه فعالیت غیرقانونی ممنوع است.
▪️ حفظ اطلاعات حساب بر عهده خریدار است.

*۵. کیف پول*
▪️ سقف شارژ کیف پول ۲٬۰۰۰٬۰۰۰ تومان.
▪️ حداقل برداشت ۵۰٬۰۰۰ تومان.

با ثبت سفارش، شرایط فوق را پذیرفته‌اید. ❤️
"""

SUPABASE_SQL = """
-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
-- این SQL رو در Supabase SQL Editor اجرا کن
-- ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

create table if not exists splus_users (
  user_id       bigint primary key,
  first_name    text,
  username      text,
  accepted_terms bool default false,
  wallet        bigint default 0,
  created_at    timestamptz default now()
);

create table if not exists splus_country_prices (
  country       text primary key,
  price         bigint not null,
  flag          text default ''
);

create table if not exists splus_virtual_numbers (
  id            bigserial primary key,
  country       text not null,
  phone         text not null unique,
  sold          bool default false,
  sold_to       bigint,
  sold_at       timestamptz
);

create table if not exists splus_orders (
  id            bigserial primary key,
  user_id       bigint not null,
  number_id     bigint not null,
  phone         text not null,
  amount        bigint not null,
  status        text default 'pending_payment',
  receipt_file_id text,
  is_photo      bool default false,
  admin_msgs    jsonb default '{}'::jsonb,
  created_at    timestamptz default now(),
  confirmed_at  timestamptz
);

-- اگه جدول از قبل بدون این ستون‌ها ساخته شده، این خط‌ها اضافه‌شون میکنه:
alter table splus_orders add column if not exists is_photo   bool default false;
alter table splus_orders add column if not exists admin_msgs jsonb default '{}'::jsonb;

create table if not exists splus_support_threads (
  id            bigserial primary key,
  user_id       bigint not null,
  admin_id      bigint,
  last_msg_from text,
  open          bool default true,
  created_at    timestamptz default now()
);

create table if not exists splus_wallet_txns (
  id            bigserial primary key,
  user_id       bigint not null,
  amount        bigint not null,
  note          text,
  created_at    timestamptz default now()
);

insert into settings(key,value) values
  ('splus_card_number',''),
  ('splus_card_owner','')
on conflict(key) do nothing;

-- ⚠️ مهم: Supabase به‌صورت پیش‌فرض روی جدول‌های جدید RLS (Row Level
-- Security) رو فعال میکنه. اگه برای این جدول‌ها policy نذاری، حتی با
-- service_role key هم ممکنه insert/select رد بشه و بی‌صدا fail کنه.
-- چون این ربات از همون service key پروژه اصلی استفاده میکنه و از سمت
-- سرور کار میکنه (نه کلاینت عمومی)، RLS رو برای این جدول‌های جدید
-- غیرفعال کن:

alter table splus_users              disable row level security;
alter table splus_country_prices     disable row level security;
alter table splus_virtual_numbers    disable row level security;
alter table splus_orders             disable row level security;
alter table splus_support_threads    disable row level security;
alter table splus_wallet_txns        disable row level security;
"""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# تشخیص کشور از پیش‌شماره بین‌الملل
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# نقشه: پیش‌شماره → (نام کشور، پرچم)
# مرتب‌شده از بلندترین به کوتاه‌ترین برای greedy match
_COUNTRY_PREFIX_MAP: List[Tuple[str, str, str]] = [
    # ─── ۴ رقمی ───
    ("1242", "باهاما", "🇧🇸"),
    ("1246", "باربادوس", "🇧🇧"),
    ("1264", "آنگویلا", "🇦🇮"),
    ("1268", "آنتیگوا و باربودا", "🇦🇬"),
    ("1284", "جزایر ویرجین بریتانیا", "🇻🇬"),
    ("1340", "جزایر ویرجین آمریکا", "🇻🇮"),
    ("1345", "جزایر کیمن", "🇰🇾"),
    ("1441", "برمودا", "🇧🇲"),
    ("1473", "گرنادا", "🇬🇩"),
    ("1649", "جزایر تورکس و کایکوس", "🇹🇨"),
    ("1664", "مونتسرات", "🇲🇸"),
    ("1670", "جزایر ماریانای شمالی", "🇲🇵"),
    ("1671", "گوام", "🇬🇺"),
    ("1684", "ساموآی آمریکا", "🇦🇸"),
    ("1721", "سنت مارتن", "🇸🇽"),
    ("1758", "سنت لوسیا", "🇱🇨"),
    ("1767", "دومینیکا", "🇩🇲"),
    ("1784", "سنت وینسنت و گرنادین‌ها", "🇻🇨"),
    ("1787", "پورتوریکو", "🇵🇷"),
    ("1809", "جمهوری دومینیکن", "🇩🇴"),
    ("1829", "جمهوری دومینیکن", "🇩🇴"),
    ("1849", "جمهوری دومینیکن", "🇩🇴"),
    ("1868", "ترینیداد و توباگو", "🇹🇹"),
    ("1869", "سنت کیتس و نویس", "🇰🇳"),
    ("1876", "جامائیکا", "🇯🇲"),
    ("1939", "پورتوریکو", "🇵🇷"),
    # ─── ۳ رقمی ───
    ("355", "آلبانی", "🇦🇱"),
    ("213", "الجزایر", "🇩🇿"),
    ("376", "آندورا", "🇦🇩"),
    ("244", "آنگولا", "🇦🇴"),
    ("374", "ارمنستان", "🇦🇲"),
    ("297", "آروبا", "🇦🇼"),
    ("994", "آذربایجان", "🇦🇿"),
    ("973", "بحرین", "🇧🇭"),
    ("880", "بنگلادش", "🇧🇩"),
    ("375", "بلاروس", "🇧🇾"),
    ("501", "بلیز", "🇧🇿"),
    ("229", "بنین", "🇧🇯"),
    ("975", "بوتان", "🇧🇹"),
    ("591", "بولیوی", "🇧🇴"),
    ("387", "بوسنی و هرزگوین", "🇧🇦"),
    ("267", "بوتسوانا", "🇧🇼"),
    ("673", "برونئی", "🇧🇳"),
    ("359", "بلغارستان", "🇧🇬"),
    ("226", "بورکینافاسو", "🇧🇫"),
    ("257", "بوروندی", "🇧🇮"),
    ("855", "کامبوج", "🇰🇭"),
    ("237", "کامرون", "🇨🇲"),
    ("238", "کیپ‌ورد", "🇨🇻"),
    ("236", "جمهوری آفریقای مرکزی", "🇨🇫"),
    ("235", "چاد", "🇹🇩"),
    ("682", "جزایر کوک", "🇨🇰"),
    ("506", "کاستاریکا", "🇨🇷"),
    ("385", "کرواسی", "🇭🇷"),
    ("357", "قبرس", "🇨🇾"),
    ("420", "چک", "🇨🇿"),
    ("243", "جمهوری دموکراتیک کنگو", "🇨🇩"),
    ("253", "جیبوتی", "🇩🇯"),
    ("593", "اکوادور", "🇪🇨"),
    ("503", "السالوادور", "🇸🇻"),
    ("240", "گینه استوایی", "🇬🇶"),
    ("291", "اریتره", "🇪🇷"),
    ("372", "استونی", "🇪🇪"),
    ("268", "اسواتینی", "🇸🇿"),
    ("251", "اتیوپی", "🇪🇹"),
    ("679", "فیجی", "🇫🇯"),
    ("358", "فنلاند", "🇫🇮"),
    ("241", "گابن", "🇬🇦"),
    ("220", "گامبیا", "🇬🇲"),
    ("995", "گرجستان", "🇬🇪"),
    ("233", "غنا", "🇬🇭"),
    ("350", "جبل‌الطارق", "🇬🇮"),
    ("299", "گرینلند", "🇬🇱"),
    ("502", "گواتمالا", "🇬🇹"),
    ("224", "گینه", "🇬🇳"),
    ("245", "گینه‌بیسائو", "🇬🇼"),
    ("592", "گویان", "🇬🇾"),
    ("509", "هائیتی", "🇭🇹"),
    ("504", "هندوراس", "🇭🇳"),
    ("852", "هنگ‌کنگ", "🇭🇰"),
    ("354", "ایسلند", "🇮🇸"),
    ("964", "عراق", "🇮🇶"),
    ("353", "ایرلند", "🇮🇪"),
    ("972", "اسرائیل", "🇮🇱"),
    ("225", "ساحل عاج", "🇨🇮"),
    ("962", "اردن", "🇯🇴"),
    ("254", "کنیا", "🇰🇪"),
    ("686", "کیریباتی", "🇰🇮"),
    ("383", "کوزوو", "🇽🇰"),
    ("965", "کویت", "🇰🇼"),
    ("996", "قرقیزستان", "🇰🇬"),
    ("856", "لائوس", "🇱🇦"),
    ("371", "لتونی", "🇱🇻"),
    ("961", "لبنان", "🇱🇧"),
    ("266", "لسوتو", "🇱🇸"),
    ("231", "لیبریا", "🇱🇷"),
    ("218", "لیبی", "🇱🇾"),
    ("423", "لیختن‌اشتاین", "🇱🇮"),
    ("370", "لیتوانی", "🇱🇹"),
    ("352", "لوکزامبورگ", "🇱🇺"),
    ("853", "ماکائو", "🇲🇴"),
    ("261", "ماداگاسکار", "🇲🇬"),
    ("265", "مالاوی", "🇲🇼"),
    ("960", "مالدیو", "🇲🇻"),
    ("223", "مالی", "🇲🇱"),
    ("356", "مالت", "🇲🇹"),
    ("692", "جزایر مارشال", "🇲🇭"),
    ("222", "موریتانی", "🇲🇷"),
    ("230", "موریس", "🇲🇺"),
    ("262", "رئونیون", "🇷🇪"),
    ("691", "میکرونزی", "🇫🇲"),
    ("373", "مولداوی", "🇲🇩"),
    ("976", "مغولستان", "🇲🇳"),
    ("382", "مونته‌نگرو", "🇲🇪"),
    ("212", "مراکش", "🇲🇦"),
    ("258", "موزامبیک", "🇲🇿"),
    ("264", "نامیبیا", "🇳🇦"),
    ("674", "نائورو", "🇳🇷"),
    ("977", "نپال", "🇳🇵"),
    ("505", "نیکاراگوئه", "🇳🇮"),
    ("227", "نیجر", "🇳🇪"),
    ("234", "نیجریه", "🇳🇬"),
    ("683", "نیوئه", "🇳🇺"),
    ("968", "عمان", "🇴🇲"),
    ("680", "پالائو", "🇵🇼"),
    ("970", "فلسطین", "🇵🇸"),
    ("507", "پاناما", "🇵🇦"),
    ("675", "پاپوآ گینه نو", "🇵🇬"),
    ("595", "پاراگوئه", "🇵🇾"),
    ("974", "قطر", "🇶🇦"),
    ("242", "جمهوری کنگو", "🇨🇬"),
    ("381", "صربستان", "🇷🇸"),
    ("232", "سیرالئون", "🇸🇱"),
    ("677", "جزایر سلیمان", "🇸🇧"),
    ("252", "سومالی", "🇸🇴"),
    ("211", "سودان جنوبی", "🇸🇸"),
    ("249", "سودان", "🇸🇩"),
    ("597", "سورینام", "🇸🇷"),
    ("268", "اسواتینی", "🇸🇿"),
    ("963", "سوریه", "🇸🇾"),
    ("886", "تایوان", "🇹🇼"),
    ("992", "تاجیکستان", "🇹🇯"),
    ("255", "تانزانیا", "🇹🇿"),
    ("228", "توگو", "🇹🇬"),
    ("676", "تونگا", "🇹🇴"),
    ("216", "تونس", "🇹🇳"),
    ("993", "ترکمنستان", "🇹🇲"),
    ("688", "تووالو", "🇹🇻"),
    ("256", "اوگاندا", "🇺🇬"),
    ("380", "اوکراین", "🇺🇦"),
    ("971", "امارات", "🇦🇪"),
    ("998", "ازبکستان", "🇺🇿"),
    ("678", "وانواتو", "🇻🇺"),
    ("379", "واتیکان", "🇻🇦"),
    ("967", "یمن", "🇾🇪"),
    ("260", "زامبیا", "🇿🇲"),
    ("263", "زیمبابوه", "🇿🇼"),
    # ─── ۲ رقمی ───
    ("93",  "افغانستان", "🇦🇫"),
    ("54",  "آرژانتین", "🇦🇷"),
    ("61",  "استرالیا", "🇦🇺"),
    ("43",  "اتریش", "🇦🇹"),
    ("32",  "بلژیک", "🇧🇪"),
    ("55",  "برزیل", "🇧🇷"),
    ("95",  "میانمار", "🇲🇲"),
    ("56",  "شیلی", "🇨🇱"),
    ("86",  "چین", "🇨🇳"),
    ("57",  "کلمبیا", "🇨🇴"),
    ("243", "کنگو", "🇨🇩"),
    ("45",  "دانمارک", "🇩🇰"),
    ("20",  "مصر", "🇪🇬"),
    ("33",  "فرانسه", "🇫🇷"),
    ("49",  "آلمان", "🇩🇪"),
    ("30",  "یونان", "🇬🇷"),
    ("36",  "مجارستان", "🇭🇺"),
    ("91",  "هند", "🇮🇳"),
    ("62",  "اندونزی", "🇮🇩"),
    ("39",  "ایتالیا", "🇮🇹"),
    ("81",  "ژاپن", "🇯🇵"),
    ("7",   "روسیه/قزاقستان", "🇷🇺"),
    ("82",  "کره جنوبی", "🇰🇷"),
    ("850", "کره شمالی", "🇰🇵"),
    ("60",  "مالزی", "🇲🇾"),
    ("52",  "مکزیک", "🇲🇽"),
    ("31",  "هلند", "🇳🇱"),
    ("64",  "نیوزلند", "🇳🇿"),
    ("47",  "نروژ", "🇳🇴"),
    ("92",  "پاکستان", "🇵🇰"),
    ("63",  "فیلیپین", "🇵🇭"),
    ("48",  "لهستان", "🇵🇱"),
    ("351", "پرتغال", "🇵🇹"),
    ("40",  "رومانی", "🇷🇴"),
    ("966", "عربستان سعودی", "🇸🇦"),
    ("65",  "سنگاپور", "🇸🇬"),
    ("27",  "آفریقای جنوبی", "🇿🇦"),
    ("34",  "اسپانیا", "🇪🇸"),
    ("94",  "سریلانکا", "🇱🇰"),
    ("46",  "سوئد", "🇸🇪"),
    ("41",  "سوئیس", "🇨🇭"),
    ("66",  "تایلند", "🇹🇭"),
    ("90",  "ترکیه", "🇹🇷"),
    ("44",  "انگلستان", "🇬🇧"),
    ("1",   "آمریکا/کانادا", "🇺🇸"),
    ("58",  "ونزوئلا", "🇻🇪"),
    ("84",  "ویتنام", "🇻🇳"),
]

# ایندکس سریع‌تر: prefix → (country, flag)
_PREFIX_INDEX: Dict[str, Tuple[str, str]] = {}
for _pfx, _cname, _cflag in _COUNTRY_PREFIX_MAP:
    _PREFIX_INDEX[_pfx] = (_cname, _cflag)


def detect_country(phone: str) -> Tuple[str, str]:
    """
    از روی شماره بین‌المللی (با +) کشور رو تشخیص میده.
    خروجی: (نام_کشور_فارسی, پرچم_اموجی)
    اگه پیدا نشد: ("سایر", "🌐")
    """
    digits = re.sub(r"[^\d]", "", phone)
    # از بلندترین prefix شروع کن
    for length in (4, 3, 2, 1):
        pfx = digits[:length]
        if pfx in _PREFIX_INDEX:
            return _PREFIX_INDEX[pfx]
    return ("سایر", "🌐")


def is_iran_number(phone: str) -> bool:
    """آیا شماره ایرانی است (+98)؟"""
    digits = re.sub(r"[^\d]", "", phone)
    return digits.startswith("98")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SUPABASE WRAPPER
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _sb():
    from models.database import _get_client
    return _get_client()


def _setting(key: str, default: str = "") -> str:
    from models.database import get_setting
    return get_setting(key, default) or default


def _set_setting(key: str, value: str):
    from models.database import set_setting
    set_setting(key, value)


def _get_user(user_id: int) -> Optional[Dict]:
    res = _sb().table("splus_users").select("*").eq("user_id", user_id).limit(1).execute()
    return res.data[0] if res.data else None


def _upsert_user(user_id: int, first_name: str = "", username: str = ""):
    _sb().table("splus_users").upsert(
        {"user_id": user_id, "first_name": first_name, "username": username},
        ignore_duplicates=True,
    ).execute()


def _accept_terms(user_id: int):
    _sb().table("splus_users").update({"accepted_terms": True}).eq("user_id", user_id).execute()


def _count_available_by_country() -> Dict[str, int]:
    """
    به‌جای یه query جدا برای هر کشور (N+1 که باعث کندی میشد)، تمام
    شماره‌های فروخته‌نشده رو با یه query میگیره و توی پایتون میشمره.
    فقط ستون country رو میگیره (نه کل ردیف) تا سریع‌تر باشه.
    """
    res = (
        _sb().table("splus_virtual_numbers")
        .select("country")
        .eq("sold", False)
        .execute()
    )
    counts: Dict[str, int] = {}
    for row in (res.data or []):
        c = row.get("country", "")
        counts[c] = counts.get(c, 0) + 1
    return counts


def _get_countries() -> List[Dict]:
    """فقط کشورهایی که شماره موجود (فروخته‌نشده) دارند + قیمت تنظیم‌شده."""
    res = _sb().table("splus_country_prices").select("*").order("country").execute()
    countries = res.data or []
    counts = _count_available_by_country()
    result = []
    for c in countries:
        cnt = counts.get(c["country"], 0)
        if cnt > 0:
            c["available_count"] = cnt
            result.append(c)
    return result


def _get_all_countries_with_count() -> List[Dict]:
    """همه کشورها با تعداد شماره موجود (برای پنل ادمین)."""
    res = _sb().table("splus_country_prices").select("*").order("country").execute()
    countries = res.data or []
    counts = _count_available_by_country()
    result = []
    for c in countries:
        c["available_count"] = counts.get(c["country"], 0)
        result.append(c)
    return result


def _get_price(country: str) -> Optional[int]:
    res = _sb().table("splus_country_prices").select("price").eq("country", country).limit(1).execute()
    return res.data[0]["price"] if res.data else None


def _set_price(country: str, price: int, flag: str = ""):
    _sb().table("splus_country_prices").upsert(
        {"country": country, "price": price, "flag": flag}
    ).execute()


def _delete_country(country: str):
    _sb().table("splus_country_prices").delete().eq("country", country).execute()


def _available_numbers(country: str) -> List[Dict]:
    res = (
        _sb().table("splus_virtual_numbers")
        .select("*").eq("country", country).eq("sold", False)
        .order("id").execute()
    )
    return res.data or []


def _add_number(country: str, phone: str):
    _sb().table("splus_virtual_numbers").insert(
        {"country": country, "phone": phone}
    ).execute()


def _delete_number(number_id: int):
    _sb().table("splus_virtual_numbers").delete().eq("id", number_id).execute()


def _get_number(number_id: int) -> Optional[Dict]:
    res = _sb().table("splus_virtual_numbers").select("*").eq("id", number_id).limit(1).execute()
    return res.data[0] if res.data else None


def _mark_sold(number_id: int, user_id: int):
    _sb().table("splus_virtual_numbers").update(
        {"sold": True, "sold_to": user_id, "sold_at": "now()"}
    ).eq("id", number_id).execute()


def _restore_number(number_id: int):
    """شماره‌ی فروخته‌شده رو به حالت «نفروخته» برمیگردونه تا دوباره قابل‌خرید بشه."""
    _sb().table("splus_virtual_numbers").update(
        {"sold": False, "sold_to": None, "sold_at": None}
    ).eq("id", number_id).execute()


def _create_order(user_id: int, number_id: int, phone: str, amount: int) -> int:
    res = _sb().table("splus_orders").insert(
        {"user_id": user_id, "number_id": number_id, "phone": phone, "amount": amount}
    ).execute()
    return res.data[0]["id"]


def _get_order(order_id: int) -> Optional[Dict]:
    res = _sb().table("splus_orders").select("*").eq("id", order_id).limit(1).execute()
    return res.data[0] if res.data else None


def _update_order(order_id: int, **kwargs):
    _sb().table("splus_orders").update(kwargs).eq("id", order_id).execute()


def _get_user_orders(user_id: int) -> List[Dict]:
    res = (
        _sb().table("splus_orders").select("*")
        .eq("user_id", user_id).order("created_at", desc=True).limit(20).execute()
    )
    return res.data or []


def _all_orders(limit: int = 50) -> List[Dict]:
    res = _sb().table("splus_orders").select("*").order("created_at", desc=True).limit(limit).execute()
    return res.data or []


def _wallet_balance(user_id: int) -> int:
    res = _sb().table("splus_users").select("wallet").eq("user_id", user_id).limit(1).execute()
    return res.data[0]["wallet"] if res.data else 0


def _wallet_add(user_id: int, amount: int, note: str = ""):
    cur = _wallet_balance(user_id)
    new_bal = min(cur + amount, WALLET_MAX)
    _sb().table("splus_users").update({"wallet": new_bal}).eq("user_id", user_id).execute()
    _sb().table("splus_wallet_txns").insert(
        {"user_id": user_id, "amount": amount, "note": note}
    ).execute()
    return new_bal


def _wallet_deduct(user_id: int, amount: int, note: str = "") -> bool:
    cur = _wallet_balance(user_id)
    if cur < amount:
        return False
    _sb().table("splus_users").update({"wallet": cur - amount}).eq("user_id", user_id).execute()
    _sb().table("splus_wallet_txns").insert(
        {"user_id": user_id, "amount": -amount, "note": note}
    ).execute()
    return True


def _wallet_history(user_id: int) -> List[Dict]:
    res = (
        _sb().table("splus_wallet_txns").select("*")
        .eq("user_id", user_id).order("created_at", desc=True).limit(10).execute()
    )
    return res.data or []


def _open_support_thread(user_id: int) -> int:
    res = (
        _sb().table("splus_support_threads").select("id")
        .eq("user_id", user_id).eq("open", True).limit(1).execute()
    )
    if res.data:
        return res.data[0]["id"]
    res2 = _sb().table("splus_support_threads").insert(
        {"user_id": user_id, "last_msg_from": "user"}
    ).execute()
    return res2.data[0]["id"]


def _get_support_thread(thread_id: int) -> Optional[Dict]:
    res = _sb().table("splus_support_threads").select("*").eq("id", thread_id).limit(1).execute()
    return res.data[0] if res.data else None


def _close_support_thread(thread_id: int):
    _sb().table("splus_support_threads").update({"open": False}).eq("id", thread_id).execute()


def _all_users() -> List[Dict]:
    res = _sb().table("splus_users").select("*").order("created_at", desc=True).execute()
    return res.data or []


def _sold_numbers() -> List[Dict]:
    res = (
        _sb().table("splus_virtual_numbers").select("*")
        .eq("sold", True).order("sold_at", desc=True).execute()
    )
    return res.data or []


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# AUTO SYNC — شماره‌های accounts → splus_virtual_numbers
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _sync_numbers_from_accounts() -> Dict[str, Any]:
    """
    شماره‌های جدول accounts رو میخونه و اگه:
      - با +98 شروع نشن (ایران نباشن)
      - هنوز در splus_virtual_numbers نباشن
    اضافه‌شون میکنه.

    ⚠️ این تابع هیچ اتصالی به تلگرام (Telethon) برقرار نمیکنه —
    فقط یه select/insert ساده روی جدول accounts و splus_virtual_numbers
    توی Supabase انجام میده. اتصال واقعی به اکانت تلگرامی فقط توی
    _read_tg_code / _get_last_msg_id اتفاق میفته (موقع دریافت کد).

    خروجی یه گزارش کامل میده تا مشخص بشه دقیقاً چی شد:
      {
        "total_accounts":   تعداد کل ردیف‌های accounts با session,
        "no_phone":         تعداد ردیف‌هایی که phone خالی داشتن,
        "iran_filtered":    تعداد شماره‌های +98 که رد شدن,
        "already_existed":  تعداد شماره‌هایی که قبلاً در splus بودن,
        "added":            {country: count} شماره‌های تازه اضافه‌شده,
        "added_total":      مجموع شماره‌های تازه اضافه‌شده,
      }
    """
    report: Dict[str, Any] = {
        "total_accounts":  0,
        "no_phone":        0,
        "iran_filtered":   0,
        "already_existed": 0,
        "added":           {},
        "added_total":     0,
        "insert_failed":   0,
        "last_error":      "",
        "failed_examples": [],
    }

    try:
        from models.database import get_all_accounts
    except ImportError:
        log.error("sync: نمیتونم get_all_accounts رو ایمپورت کنم")
        return report

    accounts = get_all_accounts()
    report["total_accounts"] = len(accounts)
    if not accounts:
        return report

    existing_res = _sb().table("splus_virtual_numbers").select("phone").execute()
    existing_phones = {r["phone"] for r in (existing_res.data or [])}

    # ✅ PERF FIX: به‌جای یه select جدا برای هر شماره (که با ۸۵ تا شماره
    # یعنی ۸۵ query اضافه، حتی برای کشورهای تکراری)، یه بار همه‌ی
    # کشورهای موجود رو میگیریم و توی حافظه چک میکنیم. فقط وقتی کشوری
    # واقعاً جدیده، یه insert میزنیم و به کش اضافه‌ش میکنیم.
    known_countries_res = _sb().table("splus_country_prices").select("country").execute()
    known_countries = {r["country"] for r in (known_countries_res.data or [])}

    added: Dict[str, int] = {}
    for acc in accounts:
        phone = acc.get("phone", "")
        if not phone:
            report["no_phone"] += 1
            continue
        if is_iran_number(phone):
            report["iran_filtered"] += 1
            continue
        if phone in existing_phones:
            report["already_existed"] += 1
            continue

        country, flag = detect_country(phone)
        try:
            # جدول splus_virtual_numbers یه foreign key روی country داره
            # که به splus_country_prices.country وصله، پس باید اول مطمئن
            # بشیم رکورد کشور وجود داره (یا بسازیمش) و بعد شماره رو insert
            # کنیم — ولی این چک رو فقط یه‌بار به‌ازای هر کشور انجام میدیم.
            if country not in known_countries:
                _sb().table("splus_country_prices").insert(
                    {"country": country, "price": 0, "flag": flag}
                ).execute()
                known_countries.add(country)

            _sb().table("splus_virtual_numbers").insert(
                {"country": country, "phone": phone}
            ).execute()
            existing_phones.add(phone)
            added[country] = added.get(country, 0) + 1
        except Exception as e:
            # ❗️ دیگه خطا رو قورت نمیدیم — ثبتش میکنیم تا توی گزارش دیده بشه
            report["insert_failed"] += 1
            err_txt = str(e)
            report["last_error"] = err_txt[:300]
            if len(report["failed_examples"]) < 3:
                report["failed_examples"].append(f"{phone}: {err_txt[:150]}")
            log.warning("sync insert failed for %s: %s", phone, err_txt)

    report["added"] = added
    report["added_total"] = sum(added.values())

    if added:
        log.info("sync: %d شماره جدید اضافه شد — %s", report["added_total"], added)
    if report["insert_failed"]:
        log.warning(
            "sync: %d شماره insert نشد — آخرین خطا: %s",
            report["insert_failed"], report["last_error"],
        )
    return report


async def _auto_sync_loop():
    """حلقه background که هر SYNC_INTERVAL_SEC شماره‌ها رو sync میکنه."""
    await asyncio.sleep(10)  # چند ثانیه صبر کن تا ربات کامل بالا بیاد
    while True:
        try:
            report = await asyncio.to_thread(_sync_numbers_from_accounts)
            if report.get("added_total"):
                log.info("auto-sync: %s", report["added"])
        except Exception as e:
            log.warning("auto-sync error: %s", e)
        await asyncio.sleep(SYNC_INTERVAL_SEC)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# HTTP CLIENT برای سروش‌پلاس
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@dataclass
class SPUpdate:
    update_id: int
    chat_id: str
    user_id: str
    first_name: str
    username: str
    text: str
    callback_data: str
    callback_id: str
    message_id: str
    is_callback: bool
    photo_file_id: str = ""   # اگه پیام شامل عکس (مثل فیش واریزی) باشه


class SPlusClient:
    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._offset = 0

    async def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=35)
            )
        return self._session

    def _url(self, method: str) -> str:
        return f"{SPLUS_API_BASE}{SPLUS_BOT_TOKEN}/{method}"

    async def get_updates(self) -> List[SPUpdate]:
        sess = await self._sess()
        try:
            async with sess.get(
                self._url("getUpdates"),
                params={"offset": self._offset, "timeout": 25},
                timeout=aiohttp.ClientTimeout(total=35),
            ) as r:
                data = await r.json(content_type=None)
        except Exception as e:
            log.debug("splus getUpdates error: %s", e)
            await asyncio.sleep(2)
            return []

        if not data.get("ok"):
            await asyncio.sleep(3)
            return []

        updates: List[SPUpdate] = []
        for raw in data.get("result", []):
            upd = self._parse(raw)
            self._offset = raw.get("update_id", self._offset) + 1
            if upd:
                updates.append(upd)
        return updates

    def _parse(self, raw: Dict) -> Optional[SPUpdate]:
        cb = raw.get("callback_query")
        if cb:
            sender = cb.get("from", {})
            msg    = cb.get("message", {})
            return SPUpdate(
                update_id    = raw.get("update_id", 0),
                chat_id      = str(msg.get("chat", {}).get("id", sender.get("id", ""))),
                user_id      = str(sender.get("id", "")),
                first_name   = sender.get("first_name", ""),
                username     = sender.get("username", ""),
                text         = "",
                callback_data= cb.get("data", ""),
                callback_id  = str(cb.get("id", "")),
                message_id   = str(msg.get("message_id", "")),
                is_callback  = True,
            )
        msg = raw.get("message", {})
        if msg:
            sender = msg.get("from", {})
            if sender.get("is_bot"):
                return None

            # عکس (مثل فیش واریزی) توی فیلد "photo" میاد، نه "text".
            # یه آرایه از سایزهای مختلف همون عکسه؛ آخری (بزرگ‌ترین) رو برمیداریم.
            photo_file_id = ""
            photos = msg.get("photo")
            if photos:
                photo_file_id = photos[-1].get("file_id", "")

            # پیام‌های عکس‌دار متن‌شون توی "caption" میاد نه "text"
            text = msg.get("text", "") or msg.get("caption", "")

            return SPUpdate(
                update_id    = raw.get("update_id", 0),
                chat_id      = str(msg.get("chat", {}).get("id", "")),
                user_id      = str(sender.get("id", "")),
                first_name   = sender.get("first_name", ""),
                username     = sender.get("username", ""),
                text         = text,
                callback_data= "",
                callback_id  = "",
                message_id   = str(msg.get("message_id", "")),
                is_callback  = False,
                photo_file_id= photo_file_id,
            )
        return None

    async def send(
        self, chat_id: str, text: str,
        reply_markup: Optional[Dict] = None,
        parse_mode: str = "Markdown",
    ) -> Optional[str]:
        sess = await self._sess()
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text":    text,
            "parse_mode": parse_mode,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            async with sess.post(self._url("sendMessage"), json=payload) as r:
                data = await r.json(content_type=None)
                if data.get("ok"):
                    return str(data["result"].get("message_id", ""))
                log.warning("splus sendMessage rejected (chat_id=%s): %s", chat_id, data)
        except Exception as e:
            log.warning("splus send error: %s", e)
        return None

    async def send_photo(
        self, chat_id: str, photo_file_id: str, caption: str = "",
        reply_markup: Optional[Dict] = None, parse_mode: str = "Markdown",
    ) -> Optional[str]:
        """عکس رو با همون file_id (بدون آپلود دوباره) به یه چت دیگه می‌فرسته."""
        sess = await self._sess()
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "photo":   photo_file_id,
            "caption": caption,
            "parse_mode": parse_mode,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            async with sess.post(self._url("sendPhoto"), json=payload) as r:
                data = await r.json(content_type=None)
                if data.get("ok"):
                    return str(data["result"].get("message_id", ""))
                log.warning("splus sendPhoto rejected (chat_id=%s): %s", chat_id, data)
        except Exception as e:
            log.warning("splus send_photo error: %s", e)
        return None

    async def edit_caption(
        self, chat_id: str, message_id: str, caption: str,
        reply_markup: Optional[Dict] = None, parse_mode: str = "Markdown",
    ) -> bool:
        """کپشن یه پیام عکس‌دار رو ادیت میکنه (برای تغییر وضعیت فیش به تأیید/رد)."""
        sess = await self._sess()
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
            "parse_mode": parse_mode,
        }
        # همیشه reply_markup رو می‌فرستیم (حتی خالی) تا دکمه‌های قبلی
        # حذف/جایگزین بشن؛ وگرنه ممکنه دکمه‌های کهنه (مثل ✅ تأیید) باقی بمونن.
        payload["reply_markup"] = reply_markup or {"inline_keyboard": []}
        try:
            async with sess.post(self._url("editMessageCaption"), json=payload) as r:
                data = await r.json(content_type=None)
                if data.get("ok"):
                    return True
                log.warning("splus editMessageCaption rejected (chat_id=%s): %s", chat_id, data)
        except Exception as e:
            log.warning("splus edit_caption error: %s", e)
        return False

    async def edit_text(
        self, chat_id: str, message_id: str, text: str,
        reply_markup: Optional[Dict] = None, parse_mode: str = "Markdown",
    ) -> bool:
        """متن یه پیام متنی (نه عکسی) رو ادیت میکنه."""
        sess = await self._sess()
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode,
        }
        payload["reply_markup"] = reply_markup or {"inline_keyboard": []}
        try:
            async with sess.post(self._url("editMessageText"), json=payload) as r:
                data = await r.json(content_type=None)
                if data.get("ok"):
                    return True
                log.warning("splus editMessageText rejected (chat_id=%s): %s", chat_id, data)
        except Exception as e:
            log.warning("splus edit_text error: %s", e)
        return False

    async def answer_cb(self, callback_id: str, text: str = ""):
        sess = await self._sess()
        try:
            async with sess.post(
                self._url("answerCallbackQuery"),
                json={"callback_query_id": callback_id, "text": text},
            ) as r:
                await r.read()
        except Exception:
            pass

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TELEGRAM CODE READER — با fix باگ race condition
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _normalize_phone(phone: str) -> str:
    p = re.sub(r"[^\d+]", "", phone or "")
    if p and not p.startswith("+"):
        p = "+" + p
    return p


# آیدی عددی شناخته‌شده‌ی اکانت Verification Codes (برای fallback
# جست‌وجو توی دیالوگ‌ها وقتی resolve با یوزرنیم جواب نده)
_VERIFICATION_NUMERIC_ID = 489000

# آیدی‌های خاص تلگرام که با access_hash=0 قابل‌دسترسین (فقط همین چندتا،
# نه هر بات دلخواه). 777000 = Service Notifications رسمی تلگرام.
_ZERO_HASH_SPECIAL_IDS = {777000}


async def _resolve_verification_entity(client):
    """
    منبع کد تأیید سروش‌پلاس، بات @VerificationCodes (آیدی عددی 489000)
    هست — یه بات معمولیه، نه اکانت ویژه‌ی تلگرام مثل 777000. برای
    بات‌های معمولی نمیشه با access_hash=0 بهشون وصل شد (اون ترفند فقط
    برای چندتا اکانت خاص تلگرام مجازه)، پس باید واقعاً resolve بشه.

    سه لایه تلاش می‌کنیم:
      ۱. اگه TG_VERIFICATION_BOT یه آیدی عددی خاص (مثل 777000) باشه،
         مستقیم با InputPeerUser(id, 0) میسازیمش.
      ۲. وگرنه (مثل یوزرنیم @VerificationCodes) با resolve معمولی
         یوزرنیم تلگرام (client.get_entity) پیداش می‌کنیم — این همون
         کاریه که برای هر بات/اکانت عمومی دیگه هم انجام میشه.
      ۳. اگه مرحله‌ی ۲ fail شد (مثلاً یوزرنیم عوض شده یا موقتاً در
         دسترس نیست)، توی دیالوگ‌های همین اکانت می‌گردیم دنبال آیدی
         عددی 489000 — چون این بات قبلاً به این اکانت پیام داده، باید
         توی لیست چت‌هاش با access_hash معتبر باشه.
    """
    from telethon.tl.types import InputPeerUser

    # لایه‌ی ۱: آیدی عددی خاص تلگرام
    try:
        uid = int(TG_VERIFICATION_BOT)
        if uid in _ZERO_HASH_SPECIAL_IDS:
            return InputPeerUser(uid, 0)
    except ValueError:
        uid = None

    # لایه‌ی ۲: resolve با یوزرنیم معمولی
    username = TG_VERIFICATION_BOT.lstrip("@").strip()
    if username and not username.isdigit():
        try:
            return await client.get_entity(username)
        except Exception as e_username:
            last_err = e_username
    else:
        last_err = ValueError(f"TG_VERIFICATION_BOT='{TG_VERIFICATION_BOT}' نه یوزرنیمه نه آیدی خاص")

    # لایه‌ی ۳: گشتن توی دیالوگ‌های اکانت دنبال آیدی عددی شناخته‌شده
    try:
        async for d in client.iter_dialogs(limit=200):
            if d.id == _VERIFICATION_NUMERIC_ID:
                return d.entity
            name = (d.name or "") + (getattr(d.entity, "username", "") or "")
            if "VerificationCodes" in name or "Verification Codes" in name:
                return d.entity
    except Exception as e_dialogs:
        raise RuntimeError(
            f"نه با یوزرنیم resolve شد ({last_err}) نه توی دیالوگ‌ها پیدا شد ({e_dialogs})"
        )

    raise RuntimeError(
        f"نه resolve با یوزرنیم کار کرد ({last_err}) نه توی دیالوگ‌های این "
        f"اکانت، بات/آیدی {_VERIFICATION_NUMERIC_ID} پیدا شد — یعنی این "
        f"اکانت تلگرام هیچ‌وقت از این بات پیام نگرفته."
    )


async def _get_last_msg_id(phone: str) -> int:
    """
    آخرین ID پیام بات Verification Codes رو قبل از شروع خرید میگیره.
    این برای جلوگیری از باگ race condition استفاده میشه.
    """
    phone_norm = _normalize_phone(phone)
    try:
        from core.engine import make_client
        from models.database import get_session, get_account

        ss = await asyncio.to_thread(get_session, phone_norm)
        if not ss:
            return 0
        client = make_client(ss, phone=phone_norm)
        await asyncio.wait_for(client.connect(), timeout=10)
        entity = await _resolve_verification_entity(client)
        last_id = 0
        async for msg in client.iter_messages(entity, limit=1):
            last_id = msg.id
        await client.disconnect()
        return last_id
    except Exception as e:
        # قبلاً log.debug بود (یعنی توی لاگ‌های عادی دیده نمی‌شد) — اگه
        # این مرحله fail بشه آخرش last_known_id=0 میشه که توسط
        # _read_tg_code_detailed به‌صورت fallback دوباره تلاش میشه، ولی
        # بهتره fail شدنش قابل‌دیدن باشه تا بی‌سروصدا رد نشه.
        log.warning("_get_last_msg_id(%s) failed: %s", phone, e)
        return 0


@dataclass
class CodeResult:
    code:          Optional[str] = None
    error:         Optional[str] = None   # اگه fail شد، دقیقاً کجا و چرا
    elapsed_sec:   float = 0.0
    disconnected_by_pool: bool = False


async def _read_tg_code_detailed(
    phone: str,
    timeout: int = CODE_WAIT_SEC,
    last_known_id: int = 0,
) -> CodeResult:
    """
    منتظر کد میمونه. last_known_id باید از _get_last_msg_id قبل
    از تحویل شماره گرفته شده باشه تا race condition نداشته باشیم.

    ✅ FIX: برخلاف نسخه‌ی قبلی که هر خطایی (اتصال، پراکسی، احراز هویت،
    import ماژول) رو بی‌صدا می‌گرفت و فوری None برمی‌گردوند (در نتیجه
    کاربر حس می‌کرد اصلاً صبر نکرد)، این نسخه هر مرحله رو جدا try میکنه
    و دقیقاً گزارش میده کجا و با چه خطایی fail شده، به‌علاوه چند ثانیه
    واقعاً طول کشیده.
    """
    t0 = time.monotonic()
    phone_norm = _normalize_phone(phone)
    client = None
    try:
        try:
            from core.engine import make_client
            from models.database import get_session, get_account
        except Exception as e:
            return CodeResult(error=f"import ماژول‌های core/models شکست خورد: {e}",
                               elapsed_sec=time.monotonic() - t0)

        try:
            acc = await asyncio.to_thread(get_account, phone_norm)
        except Exception as e:
            return CodeResult(error=f"خطا در خوندن account از دیتابیس: {e}",
                               elapsed_sec=time.monotonic() - t0)
        if not acc:
            return CodeResult(error=f"اکانتی با شماره {phone_norm} در جدول accounts پیدا نشد",
                               elapsed_sec=time.monotonic() - t0)

        try:
            ss = await asyncio.to_thread(get_session, phone_norm)
        except Exception as e:
            return CodeResult(error=f"خطا در decrypt کردن session: {e}",
                               elapsed_sec=time.monotonic() - t0)
        if not ss:
            return CodeResult(error="session این اکانت خالیه (session_encrypted ندارد)",
                               elapsed_sec=time.monotonic() - t0)

        try:
            client = make_client(ss, phone=phone_norm)
        except Exception as e:
            return CodeResult(error=f"ساخت کلاینت تلگرام fail شد: {e}",
                               elapsed_sec=time.monotonic() - t0)

        try:
            await asyncio.wait_for(client.connect(), timeout=15)
        except asyncio.TimeoutError:
            return CodeResult(
                error="اتصال به تلگرام بیش از ۱۵ ثانیه طول کشید (timeout) — "
                      "احتمالاً مشکل پراکسی یا شبکه",
                elapsed_sec=time.monotonic() - t0,
            )
        except Exception as e:
            return CodeResult(error=f"اتصال به تلگرام fail شد: {e}",
                               elapsed_sec=time.monotonic() - t0)

        try:
            authorized = await client.is_user_authorized()
        except Exception as e:
            return CodeResult(error=f"چک احراز هویت fail شد: {e}",
                               elapsed_sec=time.monotonic() - t0)
        if not authorized:
            return CodeResult(
                error="این اکانت در تلگرام احراز هویت نشده (session منقضی/نامعتبره)",
                elapsed_sec=time.monotonic() - t0,
            )

        deadline = time.monotonic() + timeout
        # پیام سروش‌پلاس دقیقاً این شکلیه: Your code is `782011`
        # اول دنبال عدد داخل بک‌تیک می‌گردیم (دقیق‌تره و با عددهای
        # احتمالی دیگه‌ی توی متن اشتباه گرفته نمیشه)، اگه نبود به حالت
        # عمومی‌تر (هر رشته‌ی ۴ تا ۷ رقمی) برمی‌گردیم.
        code_re_strict = re.compile(r"`(\d{4,8})`")
        code_re_loose  = re.compile(r"\b(\d{4,8})\b")

        def _extract_code(text: str) -> Optional[str]:
            if not text:
                return None
            m = code_re_strict.search(text)
            if m:
                return m.group(1)
            m = code_re_loose.search(text)
            return m.group(1) if m else None

        try:
            entity = await _resolve_verification_entity(client)
        except Exception as e:
            return CodeResult(
                error=f"پیدا کردن اکانت {TG_VERIFICATION_BOT} (ارسال‌کننده‌ی کد) fail شد: {e}",
                elapsed_sec=time.monotonic() - t0,
            )

        try:
            if last_known_id == 0:
                async for msg in client.iter_messages(entity, limit=1):
                    last_known_id = msg.id
        except Exception as e:
            return CodeResult(error=f"خوندن پیام‌های اولیه‌ی {TG_VERIFICATION_BOT} fail شد: {e}",
                               elapsed_sec=time.monotonic() - t0)

        poll_errors = 0
        while time.monotonic() < deadline:
            await asyncio.sleep(3)
            try:
                async for msg in client.iter_messages(entity, limit=5):
                    if msg.id <= last_known_id:
                        continue
                    code = _extract_code(msg.text or "")
                    if code:
                        return CodeResult(code=code, elapsed_sec=time.monotonic() - t0)
            except Exception as e:
                # یه polling تکی fail شد — بیخیالش شو و دوباره تلاش کن،
                # ولی اگه پشت‌سرهم زیاد fail شد یعنی یه مشکل واقعیه
                poll_errors += 1
                log.debug("poll error (%d) for %s: %s", poll_errors, phone_norm, e)
                if poll_errors >= 5:
                    return CodeResult(
                        error=f"چک کردن پیام‌های جدید {poll_errors} بار پشت‌سرهم fail شد: {e}",
                        elapsed_sec=time.monotonic() - t0,
                    )

        return CodeResult(
            error=None,  # یعنی واقعاً ۹۰ ثانیه صبر کرد و چیزی نیومد (timeout واقعی)
            elapsed_sec=time.monotonic() - t0,
        )
    except Exception as e:
        log.exception("_read_tg_code_detailed unexpected error (%s)", phone_norm)
        return CodeResult(error=f"خطای پیش‌بینی‌نشده: {e}", elapsed_sec=time.monotonic() - t0)
    finally:
        # اگه کلاینت واقعی (نه _BorrowedClient از pool) خودمون باز کردیم، ببندیمش.
        # _BorrowedClient.disconnect() خودش no-op هست، پس صدا زدنش امنه.
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass


async def _read_tg_code(
    phone: str,
    timeout: int = CODE_WAIT_SEC,
    last_known_id: int = 0,
) -> Optional[str]:
    """سازگاری با کدهای قبلی — فقط کد رو برمیگردونه (بدون جزئیات خطا)."""
    r = await _read_tg_code_detailed(phone, timeout, last_known_id)
    return r.code


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STATE MACHINE
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@dataclass
class UserSession:
    state:      str = "idle"
    order_id:   Optional[int] = None
    number_id:  Optional[int] = None
    country:    Optional[str] = None
    thread_id:  Optional[int] = None
    target_uid: Optional[int] = None
    extra:      Dict          = field(default_factory=dict)

_sessions: Dict[str, UserSession] = {}

def _sess(uid: str) -> UserSession:
    if uid not in _sessions:
        _sessions[uid] = UserSession()
    return _sessions[uid]

def _reset(uid: str):
    _sessions[uid] = UserSession()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# KEYBOARDS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _inline(*rows: Tuple[str, str]) -> Dict:
    return {"inline_keyboard": [[{"text": t, "callback_data": d}] for t, d in rows]}

def _inline_grid(buttons: List[Tuple[str, str]], cols: int = 2) -> Dict:
    rows = []
    for i in range(0, len(buttons), cols):
        rows.append([{"text": t, "callback_data": d} for t, d in buttons[i:i+cols]])
    return {"inline_keyboard": rows}

def _reply_kb(*labels: str) -> Dict:
    return {
        "keyboard":          [[{"text": l}] for l in labels],
        "resize_keyboard":   True,
        "one_time_keyboard": False,
    }

MAIN_MENU_KB = _reply_kb(
    "🛍 خرید شماره مجازی",
    "💰 کیف پول",
    "📞 پشتیبانی",
    "ℹ️ درباره شماره مجازی",
)

OWNER_MENU_KB = _reply_kb(
    "👥 کاربران",
    "📋 شماره‌های فروخته‌شده",
    "🛒 خریدها",
    "💳 تنظیم کارت",
    "🌍 تنظیم قیمت کشورها",
    "🔄 Sync شماره‌ها از Accounts",
    "📢 پیام عمومی",
    "♻️ بازگردوندن شماره فروخته‌شده",
    "🔙 بازگشت به پنل کاربر",
)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BOT HANDLER
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class SPlusBot:
    def __init__(self, client: SPlusClient):
        self.sp = client

    async def _send(self, cid: str, text: str, kb=None, pm="Markdown"):
        return await self.sp.send(cid, text, kb, pm)

    async def _menu(self, cid: str, uid_int: int):
        if uid_int == OWNER_ID:
            await self._send(cid, "🔑 *پنل مالک*\nیه گزینه انتخاب کن:", OWNER_MENU_KB)
        else:
            await self._send(cid, "📱 *منوی اصلی*", MAIN_MENU_KB)

    # ── main dispatcher ───────────────────────────────────

    async def handle(self, upd: SPUpdate):
        uid   = upd.user_id
        uid_i = int(uid)
        cid   = upd.chat_id
        sess  = _sess(uid)

        await asyncio.to_thread(_upsert_user, uid_i, upd.first_name, upd.username)

        if upd.is_callback:
            await self._on_callback(upd, sess)
            return

        txt = upd.text.strip()

        if sess.state == "awaiting_receipt":
            await self._receipt_text_handler(upd, sess)
            return
        if sess.state == "awaiting_support_msg":
            await self._user_support_msg(upd, sess)
            return
        if sess.state == "awaiting_withdraw":
            await self._handle_withdraw_input(upd, sess)
            return
        if sess.state == "awaiting_add_number":
            await self._handle_add_number_input(upd, sess)
            return
        if sess.state == "awaiting_add_country":
            await self._handle_add_country_input(upd, sess)
            return
        if sess.state == "awaiting_set_price":
            await self._handle_set_price_input(upd, sess)
            return
        if sess.state == "awaiting_card":
            await self._handle_card_input(upd, sess)
            return
        if sess.state == "owner_reply":
            await self._handle_owner_reply(upd, sess)
            return
        if sess.state == "awaiting_broadcast":
            await self._handle_broadcast_input(upd, sess)
            return

        if txt in ("/start", "start"):
            await self._on_start(upd)
            return

        if txt in ("🔙 بازگشت به پنل کاربر", "/user"):
            _reset(uid)
            await self._menu(cid, uid_i)
            return

        if uid_i == OWNER_ID:
            if await self._owner_text(upd, txt):
                return

        if txt == "🛍 خرید شماره مجازی":
            await self._show_countries(cid)
        elif txt == "💰 کیف پول":
            await self._show_wallet(upd)
        elif txt == "📞 پشتیبانی":
            await self._start_support(upd)
        elif txt == "ℹ️ درباره شماره مجازی":
            await self._about(cid)
        else:
            await self._auto_support_relay(upd)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # START / TERMS
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _on_start(self, upd: SPUpdate):
        uid_i = int(upd.user_id)
        user  = await asyncio.to_thread(_get_user, uid_i)
        if user and user.get("accepted_terms"):
            await self._menu(upd.chat_id, uid_i)
            return

        mention = f"@{upd.username}" if upd.username else upd.first_name
        greeting = (
            f"👋 *سلام {mention} عزیز*\n\n"
            f"به فروشگاه شماره مجازی خوش آمدید ❤️\n\n"
            f"قبل از شروع، قوانین زیر را مطالعه و تأیید کنید:\n\n"
            f"{TERMS_FA}"
        )
        kb = _inline(("✅ پذیرش قوانین و ورود به ربات", "accept_terms"))
        await self._send(upd.chat_id, greeting, kb)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # CALLBACK DISPATCHER
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _on_callback(self, upd: SPUpdate, sess: UserSession):
        d   = upd.callback_data
        uid = upd.user_id
        cid = upd.chat_id

        await self.sp.answer_cb(upd.callback_id)

        if d == "accept_terms":
            await asyncio.to_thread(_accept_terms, int(uid))
            await self._send(cid, "✅ قوانین پذیرفته شد. به ربات خوش آمدید!")
            await self._menu(cid, int(uid))
            return

        if d.startswith("country:"):
            await self._show_numbers(cid, d.split(":", 1)[1], sess)
            return

        if d.startswith("buy:"):
            await self._start_purchase(upd, sess, int(d.split(":", 1)[1]))
            return

        if d == "pay_wallet":
            await self._pay_with_wallet(upd, sess)
            return

        if d == "pay_card":
            await self._ask_for_receipt(upd, sess)
            return

        if d.startswith("confirm_order:"):
            await self._admin_confirm_order(upd, int(d.split(":", 1)[1]))
            return

        if d.startswith("reject_order:"):
            await self._admin_reject_order(upd, int(d.split(":", 1)[1]))
            return

        if d.startswith("reply_user:"):
            await self._admin_start_reply(upd, sess, int(d.split(":", 1)[1]))
            return

        if d == "next_step":
            await self._start_code_wait(upd, sess)
            return

        if d == "done_registration":
            _reset(uid)
            await self._send(cid, "🎉 ثبت‌نام با موفقیت انجام شد! کانالمون رو دنبال کن.")
            return

        if d == "back_menu":
            _reset(uid)
            await self._menu(cid, int(uid))
            return

        if d.startswith("wallet_charge:"):
            await self._wallet_charge_step(upd, sess, int(d.split(":", 1)[1]))
            return

        if d == "wallet_withdraw":
            sess.state = "awaiting_withdraw"
            await self._send(cid, f"💸 مبلغ برداشت را وارد کن (حداقل {WALLET_WITHDRAW_MIN:,} تومان):")
            return

        if d.startswith("owner_set_price:"):
            sess.state   = "awaiting_set_price"
            sess.country = d.split(":", 1)[1]
            await self._send(cid, f"قیمت جدید برای *{sess.country}* (تومان) رو وارد کن:", pm="Markdown")
            return

        if d.startswith("owner_del_country:"):
            await asyncio.to_thread(_delete_country, d.split(":", 1)[1])
            await self._send(cid, "✅ کشور حذف شد.")
            return

        if d.startswith("owner_del_number:"):
            await asyncio.to_thread(_delete_number, int(d.split(":", 1)[1]))
            await self._send(cid, "✅ شماره حذف شد.")
            return

        if d == "owner_sync_now":
            await self._owner_sync_now(upd)
            return

        if d.startswith("restore_number:"):
            await self._owner_restore_number(upd, int(d.split(":", 1)[1]))
            return

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # PURCHASE FLOW
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _show_countries(self, cid: str):
        countries = await asyncio.to_thread(_get_countries)
        if not countries:
            await self._send(
                cid,
                "⚠️ در حال حاضر هیچ شماره‌ای موجود نیست.\n"
                "لطفاً بعداً مراجعه کنید یا با پشتیبانی تماس بگیرید."
            )
            return
        buttons = [
            (
                f"{c.get('flag','')} {c['country']} "
                f"({c.get('available_count',0)} شماره) — {c['price']:,} تومان",
                f"country:{c['country']}"
            )
            for c in countries
        ]
        lines = "\n".join(
            f"• {c.get('flag','')} *{c['country']}*: {c['price']:,} تومان "
            f"({c.get('available_count',0)} موجود)"
            for c in countries
        )
        await self._send(
            cid,
            f"🌍 *انتخاب کشور*\n\n{lines}\n\nروی کشور مورد نظر کلیک کن:",
            _inline_grid(buttons, cols=1),
        )

    async def _show_numbers(self, cid: str, country: str, sess: UserSession):
        numbers = await asyncio.to_thread(_available_numbers, country)
        if not numbers:
            await self._send(cid, f"⚠️ شماره موجود برای *{country}* تموم شد. بعداً چک کن.", pm="Markdown")
            return
        buttons = [(f"📱 {n['phone']}", f"buy:{n['id']}") for n in numbers[:20]]
        price   = await asyncio.to_thread(_get_price, country) or 0
        await self._send(
            cid,
            f"📋 شماره‌های موجود برای *{country}*\n💰 قیمت: {price:,} تومان\n\nیه شماره انتخاب کن:",
            _inline_grid(buttons, cols=1),
        )
        sess.country = country

    async def _start_purchase(self, upd: SPUpdate, sess: UserSession, number_id: int):
        uid_i  = int(upd.user_id)
        num    = await asyncio.to_thread(_get_number, number_id)
        if not num or num.get("sold"):
            await self._send(upd.chat_id, "⚠️ این شماره قبلاً فروخته شده. یه شماره دیگه انتخاب کن.")
            await self._show_countries(upd.chat_id)
            return

        country = num["country"]
        price   = await asyncio.to_thread(_get_price, country) or 0
        balance = await asyncio.to_thread(_wallet_balance, uid_i)

        sess.number_id = number_id
        sess.country   = country

        card_num  = await asyncio.to_thread(_setting, "splus_card_number")
        card_name = await asyncio.to_thread(_setting, "splus_card_owner")

        kb_btns = [("💳 پرداخت کارت‌به‌کارت", "pay_card")]
        if balance >= price:
            kb_btns.insert(0, (f"💰 پرداخت از کیف پول ({balance:,} تومان)", "pay_wallet"))

        await self._send(
            upd.chat_id,
            f"🛒 *اطلاعات سفارش*\n\n"
            f"📱 شماره: `{num['phone']}`\n"
            f"🌍 کشور: {country}\n"
            f"💰 مبلغ: {price:,} تومان\n\n"
            f"💳 شماره کارت: `{card_num}`\n"
            f"👤 به نام: *{card_name}*\n\n"
            f"روش پرداخت رو انتخاب کن:",
            _inline_grid(kb_btns, cols=1),
        )

    async def _pay_with_wallet(self, upd: SPUpdate, sess: UserSession):
        uid_i   = int(upd.user_id)
        num     = await asyncio.to_thread(_get_number, sess.number_id)
        country = sess.country or (num["country"] if num else "")
        price   = await asyncio.to_thread(_get_price, country) or 0

        ok = await asyncio.to_thread(
            _wallet_deduct, uid_i, price, f"خرید شماره {num['phone'] if num else ''}"
        )
        if not ok:
            await self._send(upd.chat_id, "❌ موجودی کیف پول کافی نیست.")
            return

        order_id = await asyncio.to_thread(
            _create_order, uid_i, sess.number_id, num["phone"], price
        )
        await asyncio.to_thread(_update_order, order_id, status="confirmed")
        await asyncio.to_thread(_mark_sold, sess.number_id, uid_i)
        await self._deliver_number(upd.chat_id, upd.user_id, num, order_id, sess)

    async def _ask_for_receipt(self, upd: SPUpdate, sess: UserSession):
        num   = await asyncio.to_thread(_get_number, sess.number_id)
        price = await asyncio.to_thread(_get_price, sess.country or "") or 0
        order_id = await asyncio.to_thread(
            _create_order, int(upd.user_id), sess.number_id, num["phone"], price
        )
        sess.order_id = order_id
        sess.state    = "awaiting_receipt"
        await self._send(
            upd.chat_id,
            f"💳 مبلغ *{price:,} تومان* را کارت‌به‌کارت کن.\n\n"
            f"بعد از واریز، تصویر فیش رو اینجا ارسال کن و منتظر تأیید پشتیبانی باشید.",
            _inline(("❌ انصراف", "back_menu")),
        )

    @staticmethod
    def _buyer_line(upd: SPUpdate) -> str:
        """یه خط استاندارد شامل اسم + یوزرنیم + آیدی خریدار میسازه."""
        uname = f"@{upd.username}" if upd.username else "_(بدون یوزرنیم)_"
        return f"{upd.first_name} — {uname} — `{upd.user_id}`"

    async def _receipt_text_handler(self, upd: SPUpdate, sess: UserSession):
        """
        ✅ هم عکس فیش (حالت عادی) و هم فالبک متنی رو پشتیبانی میکنه.
        ✅ یوزرنیم خریدار توی پیام ادمین میاد.
        ✅ message_id هر کپی که به هر ادمین فرستاده میشه ذخیره میشه تا
           بعداً (موقع تأیید/رد) بشه همون پیام رو ادیت کرد.
        """
        cid        = upd.chat_id
        has_photo  = bool(upd.photo_file_id)
        txt        = upd.text.strip()

        order = await asyncio.to_thread(_get_order, sess.order_id)
        if not order:
            _reset(upd.user_id)
            return

        if not has_photo and not txt:
            await self._send(cid, "📎 لطفاً عکس فیش واریزی رو ارسال کن (یا در صورت نیاز، به‌صورت متنی توضیح بده).")
            return

        await asyncio.to_thread(
            _update_order, sess.order_id,
            status="pending_confirm",
            receipt_file_id=(upd.photo_file_id if has_photo else txt[:500]),
            is_photo=has_photo,
        )

        num = await asyncio.to_thread(_get_number, order["number_id"])
        buyer_line = self._buyer_line(upd)
        caption = (
            f"📥 *فیش واریزی جدید*\n\n"
            f"سفارش: #{sess.order_id}\n"
            f"خریدار: {buyer_line}\n"
            f"شماره: `{num['phone'] if num else '—'}`\n"
            f"مبلغ: {order['amount']:,} تومان"
        )
        if not has_photo:
            caption += f"\n\nمتن فیش:\n{txt[:300]}"

        admin_msgs: Dict[str, str] = {}
        for admin_id in SUPPORT_IDS:
            kb = _inline_grid([
                (f"✅ تأیید سفارش #{sess.order_id}", f"confirm_order:{sess.order_id}"),
                (f"❌ رد سفارش #{sess.order_id}",    f"reject_order:{sess.order_id}"),
            ], cols=1)
            if has_photo:
                mid = await self.sp.send_photo(str(admin_id), upd.photo_file_id, caption, kb)
            else:
                mid = await self.sp.send(str(admin_id), caption, kb)
            if mid:
                admin_msgs[str(admin_id)] = mid

        await asyncio.to_thread(_update_order, sess.order_id, admin_msgs=admin_msgs)

        sess.state = "idle"
        await self._send(cid, "✅ فیش دریافت شد. منتظر تأیید پشتیبانی باشید.")

    async def _mark_receipt_messages(self, upd: SPUpdate, order: Dict, status_line: str):
        """
        پیام فیشی که قبلاً به هر ادمین فرستاده شده بود رو ادیت میکنه و
        وضعیت (تأیید/رد) رو بهش اضافه میکنه + دکمه‌ها رو حذف میکنه، به‌جای
        اینکه یه پیام جدید جدا بفرسته.

        اگه این سفارش به هر دلیلی (مثلاً سفارش‌های قدیمی‌تر یا شارژ کیف‌پول)
        پیام فیش ذخیره‌شده نداشته باشه، به‌جاش یه پیام ساده‌ی تأییدیه فقط
        برای همون ادمینی که دکمه رو زده می‌فرستیم تا بی‌جواب نمونه.
        """
        admin_msgs: Dict[str, str] = order.get("admin_msgs") or {}
        if not admin_msgs:
            await self._send(upd.chat_id, f"سفارش #{order['id']}:\n{status_line}")
            return

        is_photo = order.get("is_photo", False)
        base_caption = (
            f"📥 *فیش واریزی*\n\n"
            f"سفارش: #{order['id']}\n"
            f"مبلغ: {order['amount']:,} تومان\n\n"
            f"{status_line}"
        )
        any_edited = False
        for admin_id, msg_id in admin_msgs.items():
            try:
                ok = (
                    await self.sp.edit_caption(admin_id, msg_id, base_caption)
                    if is_photo else
                    await self.sp.edit_text(admin_id, msg_id, base_caption)
                )
                any_edited = any_edited or ok
            except Exception as e:
                log.warning("edit receipt message failed (admin=%s, msg=%s): %s", admin_id, msg_id, e)

        if not any_edited:
            # ادیت هیچ‌کدوم موفق نشد (مثلاً پیام خیلی قدیمیه و دیگه قابل‌ادیت
            # نیست) — حداقل به کسی که دکمه رو زده خبر بده
            await self._send(upd.chat_id, f"سفارش #{order['id']}:\n{status_line}")

    async def _admin_confirm_order(self, upd: SPUpdate, order_id: int):
        if int(upd.user_id) not in SUPPORT_IDS:
            return
        order = await asyncio.to_thread(_get_order, order_id)
        if not order or order["status"] == "delivered":
            await self._send(upd.chat_id, "⚠️ این سفارش قبلاً پردازش شده.")
            return

        await asyncio.to_thread(_update_order, order_id, status="confirmed")
        await asyncio.to_thread(_mark_sold, order["number_id"], order["user_id"])

        who = f"@{upd.username}" if upd.username else upd.first_name
        await self._mark_receipt_messages(upd, order, f"✅ *تأیید شد* توسط {who}")

        num = await asyncio.to_thread(_get_number, order["number_id"])
        fake_sess = UserSession(number_id=order["number_id"], country=num["country"] if num else "")
        await self._deliver_number(str(order["user_id"]), str(order["user_id"]), num, order_id, fake_sess)

    async def _admin_reject_order(self, upd: SPUpdate, order_id: int):
        if int(upd.user_id) not in SUPPORT_IDS:
            return
        order = await asyncio.to_thread(_get_order, order_id)
        if not order:
            return
        await asyncio.to_thread(_update_order, order_id, status="cancelled")

        who = f"@{upd.username}" if upd.username else upd.first_name
        await self._mark_receipt_messages(upd, order, f"❌ *رد شد* توسط {who}")

        await self.sp.send(
            str(order["user_id"]),
            f"❌ متأسفانه سفارش شما (#{order_id}) تأیید نشد.\n"
            f"برای اطلاعات بیشتر با پشتیبانی تماس بگیرید.",
        )

    async def _deliver_number(self, cid: str, uid: str, num: Optional[Dict], order_id: int, sess: UserSession):
        """
        شماره رو تحویل میده.
        FIX: last_known_id رو قبل از نمایش شماره میگیره تا race condition نداشته باشیم.
        """
        phone = num["phone"] if num else "—"
        await asyncio.to_thread(_update_order, order_id, status="delivered")

        # ✅ FIX: قبل از نمایش شماره، آخرین ID رو بگیر
        last_id = await _get_last_msg_id(phone)
        sess.extra["last_known_id"] = last_id

        await self.sp.send(
            cid,
            f"🎉 *شماره شما آماده است!*\n\n"
            f"📱 شماره: `{phone}`\n"
            f"_(برای کپی روش کلیک کن)_\n\n"
            f"⏳ بعد از وارد کردن شماره در سروش‌پلاس، دکمه زیر رو بزن:",
            _inline(("▶️ مرحله بعد — وارد کردن کد", "next_step")),
        )
        sess.number_id = num["id"] if num else None
        _sessions[uid] = sess
        _sessions[uid].state = "code_wait"

    async def _start_code_wait(self, upd: SPUpdate, sess: UserSession):
        cid   = upd.chat_id
        uid_i = int(upd.user_id)
        num   = await asyncio.to_thread(_get_number, sess.number_id) if sess.number_id else None
        phone = num["phone"] if num else ""

        if not phone:
            await self._send(cid, "⚠️ خطا: شماره‌ای برای این سفارش پیدا نشد.")
            _reset(upd.user_id)
            return

        # ✅ FIX: last_known_id از قبل ذخیره شده — race condition نداریم
        last_id = sess.extra.get("last_known_id", 0)

        await self._send(cid, f"⏳ منتظر کد برای شماره `{phone}` هستیم...\n_(حداکثر {CODE_WAIT_SEC} ثانیه)_")
        result = await _read_tg_code_detailed(phone, CODE_WAIT_SEC, last_known_id=last_id)

        if result.code:
            await self.sp.send(
                cid,
                f"✅ *کد ورود دریافت شد:*\n\n`{result.code}`\n\n"
                f"⚠️ *مهم:* اگه کد رو از دست دادی، دیگه نمیتونی وارد کنی.\n\n"
                f"بعد از ثبت‌نام در سروش‌پلاس دکمه زیر رو بزن:",
                _inline(("✅ وارد شدم", "done_registration")),
            )
        elif result.error:
            # ❗️ fail واقعی (نه timeout طبیعی) — یعنی زودتر از ۹۰ ثانیه
            # متوقف شده. علت دقیق رو به مالک/ادمین نشون میدیم تا دیگه
            # لازم نباشه حدس بزنیم مشکل کجاست.
            log.warning(
                "code_wait failed for %s after %.1fs: %s",
                phone, result.elapsed_sec, result.error,
            )
            user_msg = (
                f"⚠️ مشکلی در دریافت کد پیش اومد (بعد از {result.elapsed_sec:.0f} ثانیه).\n"
                f"صبر کن یا با پشتیبانی تماس بگیر."
            )
            await self.sp.send(
                cid, user_msg,
                _inline(
                    ("📞 پشتیبانی", "back_menu"),
                    ("✅ وارد شدم", "done_registration"),
                ),
            )
            # به مالک/پشتیبانی جزئیات دقیق خطا رو بفرست تا مشکل رو ببینن
            if uid_i not in SUPPORT_IDS:
                for admin_id in SUPPORT_IDS:
                    await self.sp.send(
                        str(admin_id),
                        f"🔴 *خطا در دریافت کد*\n\n"
                        f"شماره: `{phone}`\n"
                        f"زمان سپری‌شده: {result.elapsed_sec:.1f} ثانیه\n"
                        f"علت: `{result.error}`",
                    )
        else:
            # result.error هم None هست و code هم None — یعنی واقعاً
            # تمام ۹۰ ثانیه صبر کرد و کد نیومد (timeout واقعی و طبیعی)
            await self.sp.send(
                cid,
                f"⚠️ کد در {CODE_WAIT_SEC} ثانیه دریافت نشد.\n"
                f"ممکنه کمی دیر رسیده باشه — صبر کن یا با پشتیبانی تماس بگیر.",
                _inline(
                    ("📞 پشتیبانی", "back_menu"),
                    ("✅ وارد شدم", "done_registration"),
                ),
            )
        _reset(upd.user_id)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # WALLET
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _show_wallet(self, upd: SPUpdate):
        uid_i   = int(upd.user_id)
        balance = await asyncio.to_thread(_wallet_balance, uid_i)
        history = await asyncio.to_thread(_wallet_history, uid_i)
        lines = "\n".join(
            f"{'➕' if t['amount']>0 else '➖'} {abs(t['amount']):,} تومان — {t.get('note','')}"
            for t in history
        ) or "_(هنوز تراکنشی نداری)_"

        charge_btns = [
            (f"شارژ {amt:,} تومان", f"wallet_charge:{amt}")
            for amt in [50_000, 100_000, 200_000, 500_000, 1_000_000]
        ]
        kb = _inline_grid(charge_btns, cols=2)
        kb["inline_keyboard"].append([{"text": "💸 درخواست برداشت", "callback_data": "wallet_withdraw"}])

        await self._send(
            upd.chat_id,
            f"💰 *کیف پول شما*\n\n"
            f"موجودی: *{balance:,}* تومان\n"
            f"سقف: {WALLET_MAX:,} تومان\n\n"
            f"*آخرین تراکنش‌ها:*\n{lines}",
            kb,
        )

    async def _wallet_charge_step(self, upd: SPUpdate, sess: UserSession, amount: int):
        card_num  = await asyncio.to_thread(_setting, "splus_card_number")
        card_name = await asyncio.to_thread(_setting, "splus_card_owner")
        sess.state    = "awaiting_receipt"
        sess.extra    = {"wallet_charge": amount}
        sess.order_id = None

        await self._send(
            upd.chat_id,
            f"💳 برای شارژ *{amount:,} تومان*:\n\n"
            f"شماره کارت: `{card_num}`\n"
            f"به نام: *{card_name}*\n\n"
            f"بعد از واریز، فیش رو ارسال کن:",
            _inline(("❌ انصراف", "back_menu")),
        )

    async def _handle_withdraw_input(self, upd: SPUpdate, sess: UserSession):
        txt = upd.text.strip().replace(",", "")
        if not txt.isdigit():
            await self._send(upd.chat_id, "❌ مبلغ نامعتبر.")
            return
        amount = int(txt)
        if amount < WALLET_WITHDRAW_MIN:
            await self._send(upd.chat_id, f"❌ حداقل مبلغ برداشت {WALLET_WITHDRAW_MIN:,} تومان.")
            return
        bal = await asyncio.to_thread(_wallet_balance, int(upd.user_id))
        if amount > bal:
            await self._send(upd.chat_id, f"❌ موجودی کافی نیست. موجودی: {bal:,} تومان")
            return
        for admin_id in SUPPORT_IDS:
            kb = _inline((f"✅ تأیید برداشت — {int(upd.user_id)}", f"reply_user:{upd.user_id}"))
            await self.sp.send(
                str(admin_id),
                f"💸 *درخواست برداشت*\n\n"
                f"کاربر: {upd.first_name} (`{upd.user_id}`)\n"
                f"مبلغ: {amount:,} تومان\n"
                f"موجودی: {bal:,} تومان",
                kb,
            )
        _reset(upd.user_id)
        await self._send(upd.chat_id, "✅ درخواست برداشت ثبت شد. پشتیبانی تأیید میکنه.")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # SUPPORT
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _start_support(self, upd: SPUpdate):
        sess = _sess(upd.user_id)
        sess.state     = "awaiting_support_msg"
        thread_id      = await asyncio.to_thread(_open_support_thread, int(upd.user_id))
        sess.thread_id = thread_id
        await self._send(upd.chat_id, "📞 پشتیبانی آماده است. پیامت رو بفرست:")

    async def _user_support_msg(self, upd: SPUpdate, sess: UserSession):
        txt       = upd.text.strip()
        thread_id = sess.thread_id or await asyncio.to_thread(_open_support_thread, int(upd.user_id))
        sess.thread_id = thread_id

        for admin_id in SUPPORT_IDS:
            await self.sp.send(
                str(admin_id),
                f"📩 *پیام پشتیبانی #{thread_id}*\n"
                f"از: {upd.first_name} (`{upd.user_id}`)\n\n{txt}",
                _inline((f"↩️ پاسخ به {upd.first_name}", f"reply_user:{upd.user_id}")),
            )
        await self._send(upd.chat_id, "✅ پیام ارسال شد. منتظر پاسخ باش.")

    async def _auto_support_relay(self, upd: SPUpdate):
        pass  # در آینده میشه relay کرد

    async def _admin_start_reply(self, upd: SPUpdate, sess: UserSession, target_uid: int):
        if int(upd.user_id) not in SUPPORT_IDS:
            return
        sess.state      = "owner_reply"
        sess.target_uid = target_uid
        await self._send(upd.chat_id, f"↩️ پاسخ به کاربر `{target_uid}` رو بنویس:", pm="Markdown")

    async def _handle_owner_reply(self, upd: SPUpdate, sess: UserSession):
        if not sess.target_uid:
            _reset(upd.user_id)
            return
        txt = upd.text.strip()
        await self.sp.send(
            str(sess.target_uid),
            f"📨 *پاسخ پشتیبانی:*\n\n{txt}",
            _inline(("↩️ پاسخ", f"reply_user:{upd.user_id}")),
        )
        await self._send(upd.chat_id, "✅ پاسخ ارسال شد.")
        _reset(upd.user_id)

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # ABOUT
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _about(self, cid: str):
        await self._send(
            cid,
            "ℹ️ *درباره شماره مجازی*\n\n"
            "شماره مجازی یک شماره خارجی دائمی است که برای ثبت‌نام در سرویس‌هایی "
            "مثل سروش‌پلاس استفاده می‌شود.\n\n"
            "✅ دائمی و اختصاصی\n"
            "✅ از کشورهای مختلف\n"
            "✅ بدون نیاز به سیم‌کارت فیزیکی\n\n"
            "برای خرید از منوی *خرید شماره مجازی* اقدام کنید.",
        )

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # OWNER PANEL
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _owner_text(self, upd: SPUpdate, txt: str) -> bool:
        cid  = upd.chat_id
        sess = _sess(upd.user_id)

        if txt == "👥 کاربران":
            users = await asyncio.to_thread(_all_users)
            lines = "\n".join(
                f"• {u.get('first_name','—')} (`{u['user_id']}`) — {u.get('wallet',0):,} تومان"
                for u in users[:30]
            ) or "_(هنوز کاربری نیست)_"
            await self._send(cid, f"👥 *کاربران* ({len(users)} نفر)\n\n{lines}")
            return True

        if txt == "📋 شماره‌های فروخته‌شده":
            nums = await asyncio.to_thread(_sold_numbers)
            lines = "\n".join(
                f"• `{n['phone']}` ({n['country']}) → uid:{n.get('sold_to','')}"
                for n in nums[:30]
            ) or "_(هنوز شماره‌ای فروخته نشده)_"
            await self._send(cid, f"📋 *شماره‌های فروخته‌شده* ({len(nums)} تا)\n\n{lines}")
            return True

        if txt == "🛒 خریدها":
            orders = await asyncio.to_thread(_all_orders, 30)
            lines  = "\n".join(
                f"• #{o['id']} — uid:{o['user_id']} — {o['amount']:,}ت — {o['status']}"
                for o in orders
            ) or "_(هنوز خریدی نیست)_"
            await self._send(cid, f"🛒 *خریدها*\n\n{lines}")
            return True

        if txt == "💳 تنظیم کارت":
            sess.state = "awaiting_card"
            sess.extra = {"step": "number"}
            await self._send(cid, "شماره کارت جدید رو وارد کن:")
            return True

        if txt == "🌍 تنظیم قیمت کشورها":
            await self._owner_countries_panel(cid)
            return True

        if txt == "🔄 Sync شماره‌ها از Accounts":
            await self._owner_sync_now(upd)
            return True

        if txt == "📢 پیام عمومی":
            sess.state = "awaiting_broadcast"
            await self._send(
                cid,
                "📢 متن پیام عمومی رو بنویس (برای همه‌ی کاربرای ربات فرستاده میشه):",
            )
            return True

        if txt == "♻️ بازگردوندن شماره فروخته‌شده":
            await self._owner_restore_panel(cid)
            return True

        return False

    async def _owner_sync_now(self, upd: SPUpdate):
        """دستی sync میکنه و گزارش کامل (تشخیصی) نشون میده."""
        cid = upd.chat_id
        await self._send(cid, "🔄 در حال sync شماره‌ها از جدول accounts...")
        try:
            r = await asyncio.to_thread(_sync_numbers_from_accounts)

            added       = r.get("added", {})
            added_total = r.get("added_total", 0)
            total_acc   = r.get("total_accounts", 0)
            iran_n      = r.get("iran_filtered", 0)
            exist_n     = r.get("already_existed", 0)
            nophone_n   = r.get("no_phone", 0)
            failed_n    = r.get("insert_failed", 0)
            last_err    = r.get("last_error", "")
            examples    = r.get("failed_examples", [])

            report_lines = (
                f"📊 *گزارش Sync*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🗂 کل اکانت‌های دارای session در `accounts`: *{total_acc}*\n"
                f"🇮🇷 فیلتر شده (شماره +98 ایران): *{iran_n}*\n"
                f"♻️ قبلاً در لیست سروش‌پلاس بودن: *{exist_n}*\n"
            )
            if nophone_n:
                report_lines += f"⚠️ بدون شماره (نامعتبر): *{nophone_n}*\n"
            report_lines += f"🆕 تازه اضافه‌شده: *{added_total}*\n"
            if failed_n:
                report_lines += f"❌ خطا در ثبت (insert ناموفق): *{failed_n}*\n"

            if added:
                def _format_added_lines():
                    # flag_for ممکنه query بزنه، پس توی to_thread اجرا میشه
                    # تا event loop اصلی ربات برای بقیه کاربرا بلاک نشه
                    return "\n".join(
                        f"• {flag_for(c)} *{c}*: {n} شماره جدید"
                        for c, n in sorted(added.items(), key=lambda x: -x[1])
                    )
                lines = await asyncio.to_thread(_format_added_lines)
                report_lines += (
                    f"\n{lines}\n\n"
                    f"⚠️ کشورهایی که قیمت ندارند با 0 تومان اضافه شدند.\n"
                    f"از «🌍 تنظیم قیمت کشورها» قیمت‌گذاری کن."
                )

            if failed_n:
                ex_txt = "\n".join(f"  `{e}`" for e in examples)
                report_lines += (
                    f"\n\n🔴 *این {failed_n} شماره insert نشدن — علت:*\n"
                    f"{ex_txt}\n\n"
                    f"آخرین خطای کامل:\n`{last_err}`\n\n"
                    f"دلایل محتمل: محدودیت RLS روی جدول‌های `splus_virtual_numbers` "
                    f"یا `splus_country_prices`، نبودِ خود جدول‌ها (SQL متغیر "
                    f"`SUPABASE_SQL` رو اجرا کن)، یا تضاد foreign key/unique "
                    f"constraint. متن بالا رو بخون — معمولاً دقیقاً میگه کدوم "
                    f"جدول و کدوم ستون مشکل داره."
                )
            elif total_acc > 0 and iran_n == total_acc:
                report_lines += (
                    f"\n\nℹ️ همه‌ی {total_acc} اکانت موجود در دیتابیس ویو، "
                    f"شماره‌ی ایرانی (+98) دارن و طبق تنظیمات فعلی از فروشگاه "
                    f"حذف میشن.\n\n"
                    f"اگه میخوای شماره‌های ایرانی هم وارد فروشگاه بشن، بهم بگو "
                    f"تا فیلتر ایران رو برات غیرفعال کنم."
                )
            elif total_acc == 0:
                report_lines += (
                    f"\n\n⚠️ هیچ اکانتی با session معتبر در جدول accounts پیدا نشد. "
                    f"مطمئن شو ربات ویو به همون دیتابیس (Supabase) وصله که این ربات هم بهش وصله."
                )
            elif not added and not failed_n:
                report_lines += "\n\n✅ همه چیز از قبل sync شده بود."

            await self._send(cid, report_lines)
        except Exception as e:
            log.exception("owner_sync_now error")
            await self._send(cid, f"❌ خطا در sync:\n`{str(e)[:300]}`")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # BROADCAST (پیام عمومی)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _handle_broadcast_input(self, upd: SPUpdate, sess: UserSession):
        text = upd.text.strip()
        if not text:
            await self._send(upd.chat_id, "⚠️ پیام نمی‌تونه خالی باشه. دوباره بنویس:")
            return

        _reset(upd.user_id)
        await self._send(upd.chat_id, "📤 در حال ارسال پیام به همه‌ی کاربرا...")

        users = await asyncio.to_thread(_all_users)
        sent, failed = 0, 0
        for u in users:
            uid = u.get("user_id")
            if not uid:
                continue
            mid = await self.sp.send(str(uid), text)
            if mid:
                sent += 1
            else:
                failed += 1
            # یه تأخیر کوچیک تا به rate-limit نخوریم
            await asyncio.sleep(0.05)

        await self._send(
            upd.chat_id,
            f"✅ پیام عمومی ارسال شد.\n\n"
            f"✉️ موفق: {sent}\n"
            f"❌ ناموفق: {failed}\n"
            f"👥 کل کاربرا: {len(users)}",
        )

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RESTORE SOLD NUMBERS (بازگردوندن شماره‌ی فروخته‌شده)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    async def _owner_restore_panel(self, cid: str):
        nums = await asyncio.to_thread(_sold_numbers)
        if not nums:
            await self._send(cid, "📋 هیچ شماره‌ی فروخته‌شده‌ای برای بازگردوندن نیست.")
            return

        buttons = [
            (f"♻️ {n['phone']} ({n['country']})", f"restore_number:{n['id']}")
            for n in nums[:30]
        ]
        await self._send(
            cid,
            f"♻️ *بازگردوندن شماره‌ی فروخته‌شده*\n\n"
            f"روی شماره‌ای که میخوای دوباره قابل‌فروش بشه کلیک کن "
            f"({len(nums)} شماره‌ی فروخته‌شده، {min(len(nums),30)} تای اخیر نشون داده شده):",
            _inline_grid(buttons, cols=1),
        )

    async def _owner_restore_number(self, upd: SPUpdate, number_id: int):
        if int(upd.user_id) not in SUPPORT_IDS:
            return
        num = await asyncio.to_thread(_get_number, number_id)
        if not num:
            await self._send(upd.chat_id, "⚠️ این شماره پیدا نشد.")
            return
        await asyncio.to_thread(_restore_number, number_id)
        await self._send(
            upd.chat_id,
            f"✅ شماره‌ی `{num['phone']}` ({num['country']}) به حالت «نفروخته» "
            f"برگشت و الان توی فروشگاه دوباره قابل‌خریده.",
        )

    async def _owner_countries_panel(self, cid: str):
        countries = await asyncio.to_thread(_get_all_countries_with_count)
        if not countries:
            await self._send(
                cid,
                "🌍 هنوز کشوری نیست.\n\n"
                "از دکمه *🔄 Sync شماره‌ها از Accounts* استفاده کن تا "
                "شماره‌ها خودکار وارد بشن.",
            )
            return

        lines = "\n".join(
            f"• {c.get('flag','')} *{c['country']}*: "
            f"{c['price']:,} تومان ({c.get('available_count',0)} موجود)"
            for c in countries
        )
        btns = []
        for c in countries:
            btns.append((f"✏️ {c['country']} ({c['price']:,}ت)", f"owner_set_price:{c['country']}"))
            btns.append((f"🗑 حذف {c['country']}", f"owner_del_country:{c['country']}"))

        await self._send(
            cid,
            f"🌍 *قیمت‌گذاری کشورها*\n\n{lines}\n\n"
            f"_(کشورها خودکار از Accounts sync میشن)_",
            _inline_grid(btns, cols=2),
        )

    async def _handle_card_input(self, upd: SPUpdate, sess: UserSession):
        step = sess.extra.get("step", "number")
        if step == "number":
            sess.extra["card_number"] = upd.text.strip()
            sess.extra["step"]        = "owner"
            await self._send(upd.chat_id, "نام صاحب کارت رو وارد کن:")
        else:
            await asyncio.to_thread(_set_setting, "splus_card_number", sess.extra.get("card_number", ""))
            await asyncio.to_thread(_set_setting, "splus_card_owner", upd.text.strip())
            _reset(upd.user_id)
            await self._send(upd.chat_id, "✅ اطلاعات کارت ذخیره شد.")

    async def _handle_add_country_input(self, upd: SPUpdate, sess: UserSession):
        country = upd.text.strip()
        sess.country = country
        sess.state   = "awaiting_add_number"
        sess.extra   = {"mode": "country_then_number"}
        await self._send(
            upd.chat_id,
            f"کشور: *{country}*\nقیمت (تومان) رو وارد کن:",
            pm="Markdown",
        )

    async def _handle_add_number_input(self, upd: SPUpdate, sess: UserSession):
        mode = sess.extra.get("mode", "")
        if mode == "country_then_number":
            txt = upd.text.strip().replace(",", "")
            if not txt.isdigit():
                await self._send(upd.chat_id, "❌ مبلغ نامعتبر.")
                return
            await asyncio.to_thread(_set_price, sess.country, int(txt))
            sess.extra["mode"] = "number_input"
            await self._send(upd.chat_id, f"✅ قیمت ثبت شد.\nحالا شماره‌ها رو بفرست (هر خط یه شماره):")
        else:
            phones = [l.strip() for l in upd.text.splitlines() if l.strip()]
            for ph in phones:
                await asyncio.to_thread(_add_number, sess.country, ph)
            _reset(upd.user_id)
            await self._send(upd.chat_id, f"✅ {len(phones)} شماره برای *{sess.country}* اضافه شد.", pm="Markdown")

    async def _handle_set_price_input(self, upd: SPUpdate, sess: UserSession):
        if sess.country == "__new__":
            sess.country = upd.text.strip()
            sess.extra   = {"step": "price"}
            await self._send(upd.chat_id, f"قیمت *{sess.country}* (تومان):", pm="Markdown")
            return
        txt = upd.text.strip().replace(",", "")
        if not txt.isdigit():
            await self._send(upd.chat_id, "❌ مبلغ نامعتبر.")
            return
        # پرچم کشور رو از قبل بگیر
        res = _sb().table("splus_country_prices").select("flag").eq("country", sess.country).limit(1).execute()
        flag = res.data[0]["flag"] if res.data else ""
        await asyncio.to_thread(_set_price, sess.country, int(txt), flag)
        _reset(upd.user_id)
        await self._send(upd.chat_id, f"✅ قیمت {sess.country} به {int(txt):,} تومان تنظیم شد.")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# HELPERS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def flag_for(country: str) -> str:
    """
    پرچم یه کشور رو برمیگردونه.
    ✅ PERF: اول لیست محلی (بدون network) چک میشه که سریع‌تره؛
    فقط اگه توی لیست محلی نبود (کشور نامتعارف) سراغ دیتابیس میره.
    """
    for _, cname, cflag in _COUNTRY_PREFIX_MAP:
        if cname == country:
            return cflag
    try:
        res = _sb().table("splus_country_prices").select("flag").eq("country", country).limit(1).execute()
        if res.data and res.data[0].get("flag"):
            return res.data[0]["flag"]
    except Exception:
        pass
    return "🌐"


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ENTRY POINT
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

async def start_splus_bot():
    if not SPLUS_BOT_TOKEN:
        log.warning("SPLUS_BOT_TOKEN not set — splus sales bot disabled")
        return

    log.info("🟢 SroushPlus sales bot starting...")

    # اولین sync رو بلافاصله اجرا کن
    try:
        startup_report = await asyncio.to_thread(_sync_numbers_from_accounts)
        if startup_report.get("added_total"):
            log.info("startup sync: %s", startup_report["added"])
        else:
            log.info(
                "startup sync: no new numbers (total=%s, iran_filtered=%s, already=%s)",
                startup_report.get("total_accounts"),
                startup_report.get("iran_filtered"),
                startup_report.get("already_existed"),
            )
    except Exception as e:
        log.warning("startup sync error: %s", e)

    # background sync loop رو راه بنداز
    asyncio.ensure_future(_auto_sync_loop())

    client  = SPlusClient()
    bot     = SPlusBot(client)
    backoff = 1.0

    while True:
        try:
            updates = await client.get_updates()
            backoff  = 1.0
            for upd in updates:
                try:
                    await bot.handle(upd)
                except Exception as e:
                    log.exception("splus handle error uid=%s: %s", upd.user_id, e)
        except asyncio.CancelledError:
            await client.close()
            log.info("splus sales bot stopped")
            return
        except Exception as e:
            log.warning("splus poll error: %s — retry in %.0fs", e, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# INTEGRATION: در main.py اضافه کن:
#   from splus_sales_bot import start_splus_bot
#   spawn(start_splus_bot())
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(start_splus_bot())
