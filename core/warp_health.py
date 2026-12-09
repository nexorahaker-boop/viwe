import asyncio
import subprocess
import time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import Config
from models import database as db
from core.warp_pool import (
    POOL_DIR, get_all_configs, get_port_from_conf,
    remove_config, generate_one, find_free_slot, _existing_keys, MAX_SLOTS
)


MAP_FILE = Config.PROXY_DIR / "account_proxy.json"

# وقتی هدف از پنل ربات عوض میشه، این event گاردین رو فوراً بیدار می‌کنه
_WAKE: "asyncio.Event | None" = None
_WAKE_LOOP = None


def trigger_refill():
    """از handler ربات صدا زده میشه تا گاردین بدون انتظار برای چرخه‌ی بعدی
    شروع به ساخت پروکسی‌های جدید کنه."""
    if _WAKE is not None and _WAKE_LOOP is not None:
        _WAKE_LOOP.call_soon_threadsafe(_WAKE.set)
        return True
    return False


class WarpGuardian:
    def __init__(self, check_interval=120, target=75):
        self.check_interval = check_interval
        self.target = target
        self.running = False

    def _read_target(self):
        """هدف رو هر بار از دیتابیس می‌خونه تا تغییر از پنل بدون ری‌استارت اعمال بشه."""
        try:
            n = int(db.get_setting("warp_pool_target", str(self.target)))
            return max(1, min(n, MAX_SLOTS))
        except Exception:
            return self.target

    async def start(self):
        global _WAKE, _WAKE_LOOP
        self.running = True
        _WAKE = asyncio.Event()
        _WAKE_LOOP = asyncio.get_running_loop()
        db.debug_log("warp_health", "start", "OK",
                     f"نگهبان | هر {self.check_interval}s | هدف {self.target}")

        woken = False
        try:
            await asyncio.wait_for(_WAKE.wait(), timeout=30)
            woken = True
        except asyncio.TimeoutError:
            pass

        while self.running:
            try:
                self.target = await asyncio.get_running_loop().run_in_executor(
                    None, self._read_target)
                _WAKE.clear()
                if woken:
                    # هدف عوض شده: اول مستقیم شروع به ساخت می‌کنیم
                    await self._fill_gaps()
                    await self._ensure_running()
                    await self._redist()
                else:
                    await self._full_check()
                    await self._fill_gaps()
                    await self._ensure_running()
                    await self._redist()
            except Exception as e:
                db.debug_log("warp_health", "loop", "ERROR", f"{type(e).__name__}: {e}")
            # تا check_interval صبر می‌کنه، ولی اگه هدف عوض شد فوراً بیدار میشه
            woken = False
            try:
                await asyncio.wait_for(_WAKE.wait(), timeout=self.check_interval)
                woken = True
            except asyncio.TimeoutError:
                pass

    async def _redist(self):
                                                                        
        import json
        configs = [c for c in get_all_configs() if self._is_running(c)]
        if not configs:
            return
        try:
            accounts = await asyncio.get_event_loop().run_in_executor(
                None, db.get_all_accounts
            )
        except Exception as e:
            db.debug_log("warp_health", "redist", "ERROR", f"{e}")
            return
        if not accounts:
            return

        proxies = [{
            "source": "warp", "proxy_type": "socks5",
            "addr": "127.0.0.1", "port": get_port_from_conf(c),
        } for c in configs]

        mapping = {acc["phone"]: proxies[i % len(proxies)]
                   for i, acc in enumerate(accounts)}
        try:
            MAP_FILE.write_text(json.dumps(mapping, indent=2, ensure_ascii=False))
            db.debug_log("warp_health", "redist", "OK",
                         f"{len(accounts)} اکانت روی {len(proxies)} پروکسی")
        except Exception as e:
            db.debug_log("warp_health", "redist", "ERROR", f"{e}")

    async def _full_check(self):
        configs = get_all_configs()
        db.debug_log("warp_health", "check", "START", f"تست {len(configs)}")
        dead = []
        alive = 0
        for i in range(0, len(configs), 10):
            batch = configs[i:i+10]
            tasks = [self._test_port(get_port_from_conf(c)) for c in batch]
            results = await asyncio.gather(*tasks)
            for conf, ok in zip(batch, results):
                if ok:
                    alive += 1
                else:
                    dead.append(conf)
        for conf in dead:
            remove_config(conf)
        db.debug_log("warp_health", "check", "OK", f"سالم {alive} | خراب {len(dead)}")

    async def _fill_gaps(self):
        loop = asyncio.get_running_loop()
        current = len(get_all_configs())
        needed = self.target - current
        if needed <= 0:
            return
        db.debug_log("warp_health", "fill", "START", f"نیاز {needed}")
        existing = _existing_keys()
        fails = 0
        while len(get_all_configs()) < self.target and self.running:
            # اگه وسط ساخت، هدف عوض شد همون لحظه اعمال میشه
            self.target = await loop.run_in_executor(None, self._read_target)
            if len(get_all_configs()) >= self.target:
                break
            slot = find_free_slot()
            if slot == 0:
                break
            ok = await loop.run_in_executor(None, generate_one, slot, existing, 10)
            if ok:
                fails = 0
                self._start_wireproxy(slot)
                await asyncio.sleep(3)
            else:
                fails += 1
                if fails >= 15:      # API مشکل داره؛ چرخه‌ی بعدی دوباره تلاش می‌کنه
                    db.debug_log("warp_health", "fill", "ABORT", "۱۵ خطای پشت سر هم")
                    break
            await asyncio.sleep(8)
        final = len(get_all_configs())
        db.debug_log("warp_health", "fill", "DONE", f"مجموع {final}/{self.target}")

    async def _ensure_running(self):
        started = 0
        for conf in get_all_configs():
            if not self._is_running(conf):
                self._start_wireproxy_by_path(conf)
                started += 1
        if started > 0:
            db.debug_log("warp_health", "ensure", "OK", f"راه‌اندازی {started}")

    async def _test_port(self, port):
        if not port:
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                "curl", "-s", "--max-time", "10",
                "-x", f"socks5h://127.0.0.1:{port}",
                "https://api.ipify.org",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=13)
                return proc.returncode == 0 and len(stdout.strip()) > 5
            except asyncio.TimeoutError:
                proc.kill()
                return False
        except Exception:
            return False

    def _is_running(self, conf):
        try:
            r = subprocess.run(["pgrep", "-f", f"wireproxy.*{conf}"],
                               capture_output=True, timeout=3)
            return r.returncode == 0
        except Exception:
            return False

    def _start_wireproxy(self, slot):
        conf = POOL_DIR / f"warp_{slot:03d}.conf"
        self._start_wireproxy_by_path(conf)

    def _start_wireproxy_by_path(self, conf):
        if not conf.exists():
            return
        log = POOL_DIR / f"{conf.stem}.log"
        subprocess.run(["pkill", "-f", f"wireproxy.*{conf}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.3)
        subprocess.Popen(
            ["wireproxy", "--config", str(conf)],
            stdout=open(log, "a"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def stop(self):
        self.running = False
        db.debug_log("warp_health", "stop", "OK", "متوقف")
