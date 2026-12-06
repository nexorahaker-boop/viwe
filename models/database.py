\
\
\
   
import base64, hashlib, sys
from pathlib import Path
from cryptography.fernet import Fernet
from supabase import create_client, Client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import Config


_supabase: Client | None = None

def _get_client() -> Client:
    global _supabase
    if _supabase is None:
        _supabase = create_client(Config.SUPABASE_URL, Config.SUPABASE_KEY)
    return _supabase


def _reset_client():
                                                                                                     
    global _supabase
    _supabase = None


def _is_connection_drop_error(e: Exception) -> bool:
                                                                 
    name = type(e).__name__
    msg = str(e)
    return (
        "RemoteProtocolError" in name
        or "ConnectError" in name
        or "ConnectTimeout" in name
        or "ReadTimeout" in name
        or "Server disconnected" in msg
        or "Connection reset" in msg
    )


def _supabase_call(fn, *args, retries: int = 2, **kwargs):
\
\
\
\
\
\
\
\
       
    last_err = None
    for attempt in range(retries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if _is_connection_drop_error(e) and attempt < retries - 1:
                last_err = e
                _reset_client()
                continue
            raise
    if last_err:
        raise last_err


def _get_fernet() -> Fernet:
    kb = hashlib.sha256(Config.ENCRYPTION_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(kb))

FERNET = _get_fernet()

def encrypt(t: str) -> str:
    return FERNET.encrypt(t.encode()).decode()

def decrypt(t: str) -> str:
    return FERNET.decrypt(t.encode()).decode()


def init_db():
                                                                               
    sb = _get_client()
    defaults = {
        "target_group_id":   str(Config.TARGET_GROUP_ID),
        "target_group_id_2": "",                                                   
        "shift_min_sec":     str(Config.SHIFT_MIN_SEC),
        "shift_max_sec":     str(Config.SHIFT_MAX_SEC),
        "active_shift":      "1",
        "auto_view_enabled": "1",

        "fj_enabled":        "0",                  
        "fj_leave_days":     "1",                 
        "fj_acc_count":      "0",                     
        "fj_pending_leaves": "[]",                        
    }
    for key, value in defaults.items():
        sb.table("settings").upsert(
            {"key": key, "value": value},
            ignore_duplicates=True
        ).execute()
    print("✅ Supabase آماده شد")


def migrate_shifts():
                                                                                               
    sb = _get_client()
    rows = sb.table("accounts").select("id, phone, shift").order("id").execute().data or []
    buckets = {"1": 0, "2": 0, "3": 0, "4": 0}
    legacy = []
    for r in rows:
        sh = str(r.get("shift") or "")
        if sh in buckets:
            buckets[sh] += 1
        else:
            legacy.append(r["phone"])
    for phone in legacy:
        target = min(buckets, key=lambda k: buckets[k])
        sb.table("accounts").update({"shift": target}).eq("phone", phone).execute()
        buckets[target] += 1
    if legacy:
        print(f"✅ مایگریشن شیفت: {len(legacy)} اکانت → {buckets}", flush=True)


def set_status_bulk(phones: list, status: str, only_from=("online", "idle")):
                                                                                            
    if not phones:
        return
    sb = _get_client()
    for i in range(0, len(phones), 100):
        chunk = phones[i:i + 100]
        sb.table("accounts").update({"status": status})\
          .in_("phone", chunk).in_("status", list(only_from)).execute()


def get_setting(key: str, default=None):
    sb = _get_client()
    res = sb.table("settings").select("value").eq("key", key).limit(1).execute()
    return res.data[0]["value"] if res and res.data else default


def set_setting(key: str, value):
    def _do():
        sb = _get_client()
        sb.table("settings").upsert({"key": key, "value": str(value)}).execute()
    _supabase_call(_do)


def get_all_settings() -> dict:
    sb = _get_client()
    res = sb.table("settings").select("key, value").execute()
    return {r["key"]: r["value"] for r in res.data}


import re as _re
_USERNAME_RE = _re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_group_id(n: int) -> int:
                                                                                                           
    n = int(n or 0)
    if n > 0 and str(n).startswith("100") and len(str(n)) >= 12:
        return -n
    return n


_INVITE_HASH_RE = _re.compile(r"^[A-Za-z0-9_\-]{4,64}$")


def parse_group_ref(raw):
\
\
\
                                                                                                 
    s = str(raw or "").strip().translate(_FA_DIGITS).strip("/ ")
    if not s:
        return None

    m = _re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/c/(\d+)(?:/\d+)*/?$", s, _re.I)
    if m:
        return int(f"-100{m.group(1)}")


    m = _re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/\+([A-Za-z0-9_\-]+)/?$", s, _re.I)
    if m:
        return f"invite:{m.group(1)}"
    m = _re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/joinchat/([A-Za-z0-9_\-]+)/?$", s, _re.I)
    if m:
        return f"invite:{m.group(1)}"

    if s.startswith("+") and _INVITE_HASH_RE.match(s[1:]):
        return f"invite:{s[1:]}"

    m = _re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(.+)$", s, _re.I)
    if m:
        part = m.group(1).split("?")[0].split("/")[0]
        s = part
    s = s.lstrip("@")
    if _re.fullmatch(r"-?\d+", s):
        n = normalize_group_id(int(s))
        return n or None
    return s if _USERNAME_RE.match(s) else None


def fmt_group(ref) -> str:
    if not ref:
        return "تنظیم نشده"
    if isinstance(ref, str) and ref.startswith("invite:"):
        h = ref.split(":", 1)[1]
        tail = h[-6:] if len(h) > 6 else h
        return f"لینک دعوت (…{tail})"
    return f"@{ref}" if isinstance(ref, str) else str(ref)


def get_target_group():
                                                                                          
    v = get_setting("target_group_id", 0)
    ref = parse_group_ref(v) if v not in (None, "", 0, "0") else None
    if not ref:
        ref = parse_group_ref(getattr(Config, "TARGET_GROUP_ID", 0)) or 0
    return ref


get_target_group_id = get_target_group                             


def get_target_groups() -> list:
\
                                                               
    refs = []
    primary = get_target_group()
    if primary:
        refs.append(primary)
    v2 = get_setting("target_group_id_2", "")
    if v2 and v2 not in ("", "0"):
        ref2 = parse_group_ref(v2)
        if ref2 and ref2 != primary:
            refs.append(ref2)
    return refs


def get_target_group2():
                                         
    v = get_setting("target_group_id_2", "")
    if not v or v in ("", "0"):
        return None
    return parse_group_ref(v)


def set_target_group2(ref):
                                                                  
    if ref is None or ref == 0:
        set_setting("target_group_id_2", "")
    else:
        set_setting("target_group_id_2", str(ref))


def _fetch_all(table: str, columns: str = "*", order: str | None = None, page: int = 1000) -> list[dict]:
                                                                   
    out: list[dict] = []
    start = 0
    while True:
        def _do(start=start):
            sb = _get_client()
            q = sb.table(table).select(columns)
            if order:
                q = q.order(order)
            return q.range(start, start + page - 1).execute().data or []
        rows = _supabase_call(_do)
        out.extend(rows)
        if len(rows) < page:
            return out
        start += page


def add_account(phone: str, ss: str, pp: int | None = None, added_by: int | None = None) -> int:
                                                                                        
    sb = _get_client()
    try:
        _ns = int(get_setting("num_shifts", 4) or 4)
        _ns = max(1, min(_ns, 20))
    except Exception:
        _ns = 4


    loads = {str(i): 0 for i in range(1, _ns + 1)}
    for r in _fetch_all("accounts", "shift"):
        k = str(r.get("shift") or "")
        if k in loads:
            loads[k] += 1
    shift = min(loads, key=lambda k: (loads[k], int(k)))
    payload = {
        "phone":             phone,
        "session_encrypted": encrypt(ss),
        "proxy_port":        pp,
        "shift":             shift,
        "status":            "idle",
        "added_by":          added_by,
    }
    try:
        res = sb.table("accounts").insert(payload).execute()
    except Exception as e:

        if "added_by" in str(e):
            payload.pop("added_by", None)
            res = sb.table("accounts").insert(payload).execute()
        else:
            raise
    new_id = res.data[0]["id"]
    print(f"✅ اکانت {phone} اضافه شد → شیفت {shift} ({loads})", flush=True)
    return new_id


def get_accounts_by_admin(admin_id: int) -> list[dict]:
                                                                          
    return [
        r for r in _fetch_all("accounts", "*", order="id")
        if r.get("session_encrypted") and r.get("added_by") == admin_id
    ]


def get_admin_account_counts() -> dict:
\
                                                                          
    counts: dict = {}
    for r in _fetch_all("accounts", "added_by"):
        owner = r.get("added_by")
        key = owner if owner is not None else "unassigned"
        counts[key] = counts.get(key, 0) + 1
    return counts


def get_account(phone: str) -> dict | None:
    def _do():
        sb = _get_client()
        res = sb.table("accounts").select("*").eq("phone", phone).limit(1).execute()
        return res.data[0] if res and res.data else None
    return _supabase_call(_do)


def get_all_accounts() -> list[dict]:

    return [r for r in _fetch_all("accounts", "*", order="id") if r.get("session_encrypted")]


def get_accounts_by_shift(s: str) -> list[dict]:
    sb = _get_client()
    res = sb.table("accounts").select("*").eq("shift", s).execute()
    return res.data


def update_account_status(phone: str, status: str, error: str | None = None, until=None):
    sb = _get_client()
    payload: dict = {"status": status, "last_error": error}
    if until is not None:
        payload["flood_until"] = until if isinstance(until, str) else until.isoformat()
    sb.table("accounts").update(payload).eq("phone", phone).execute()


def update_account_shift(phone: str, shift: str):
    def _do():
        sb = _get_client()

        sb.table("accounts").update({"shift": shift})\
          .eq("phone", phone)\
          .not_.is_("session_encrypted", "null")\
          .execute()
    _supabase_call(_do)


def get_session(phone: str) -> str | None:
    a = get_account(phone)
    return decrypt(a["session_encrypted"]) if a else None


def delete_account(phone: str):
    def _do():
        sb = _get_client()
        sb.table("accounts").delete().eq("phone", phone).execute()
    _supabase_call(_do)


FATAL_SESSION_ERRORS: tuple = (
    "AuthKeyError",
    "SessionRevokedError",
    "UserDeactivatedBanError",
    "AuthKeyUnregisteredError",
    "AuthKeyDuplicatedError",
    "SessionExpiredError",
)


def is_fatal_session_error(exc: Exception) -> bool:
                                                               
    return type(exc).__name__ in FATAL_SESSION_ERRORS


def purge_account(phone: str, reason: str = "") -> bool:
\
\
\
\
\
\
\
       
    if not get_account(phone):
        return False


    try:
        import sys as _sys
        mod = _sys.modules.get("core.pool")
        pool = getattr(mod, "POOL", None) if mod else None
        if pool is not None:

            import asyncio as _aio
            try:
                loop = _aio.get_running_loop()
                loop.create_task(_async_pool_drop(pool, phone))
            except RuntimeError:

                _sync_pool_drop(pool, phone)
    except Exception as _pe:
        debug_log("purge", "pool_drop", "WARN", f"{phone}: {_pe}")


    delete_account(phone)
    debug_log("purge", "purge_account", "PURGED",
              f"{phone} حذف شد — {reason[:200]}")
    return True


def _sync_pool_drop(pool, phone: str):
                                                                             
    pool.blacklist.discard(phone)
    pool.errors.pop(phone, None)
    pool._retry_after.pop(phone, None)
    if phone in pool.all_phones:
        pool.all_phones.remove(phone)
    for v in pool.shifts.values():
        if phone in v:
            v.remove(phone)
    pool.clients.pop(phone, None)                                      


async def _async_pool_drop(pool, phone: str):
                                               
    await pool.drop(phone)                                    
    async with pool.lock:
        pool.blacklist.discard(phone)
        pool.errors.pop(phone, None)
        pool._retry_after.pop(phone, None)
        if phone in pool.all_phones:
            pool.all_phones.remove(phone)
        for v in pool.shifts.values():
            if phone in v:
                v.remove(phone)


def count_by_status() -> dict:
    counts: dict = {}
    for row in _fetch_all("accounts", "status"):
        s = row["status"]
        counts[s] = counts.get(s, 0) + 1
    return counts


import threading as _threading
import queue as _queue

_LOGQ: "_queue.Queue" = _queue.Queue(maxsize=2000)
_log_thread = None
_log_lock = _threading.Lock()


def _log_worker():
    sb = create_client(Config.SUPABASE_URL, Config.SUPABASE_KEY)                           
    while True:
        row = _LOGQ.get()
        try:
            sb.table("debug_log").insert(row).execute()
        except Exception as e:
            print(f"[LOG-FAIL] {e}", flush=True)


def debug_log(module: str, step: str, status: str, message: str = ""):
    global _log_thread
    print(f"[{status}] {module}.{step}: {message}", flush=True)
    with _log_lock:
        if _log_thread is None:
            _log_thread = _threading.Thread(target=_log_worker, daemon=True, name="debug-log")
            _log_thread.start()
    try:
        _LOGQ.put_nowait({"module": module, "step": step, "status": status, "message": message})
    except _queue.Full:
        pass


def count_debug_log_since(step: str, hours: int = 24) -> int:
                                                  
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    sb = _get_client()
    res = sb.table("debug_log").select("id", count="exact").eq("step", step).gte("created_at", since).execute()
    return res.count or 0


def chart_reads_last_12h() -> list[dict]:
                                                            
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    sb = _get_client()
    res = sb.table("debug_log").select("created_at").eq("step", "read_done").eq("status", "RESULT").gte("created_at", since).execute()

    counts: dict = {}
    for row in res.data:
        h = str(row["created_at"])[11:13]
        counts[h] = counts.get(h, 0) + 1
    return [{"h": h, "ok": c} for h, c in sorted(counts.items())]


def get_conn():
    raise RuntimeError(
        "get_conn() در نسخه Supabase وجود نداره. "
        "از db.count_debug_log_since() و db.chart_reads_last_12h() استفاده کن."
    )
