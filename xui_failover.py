#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
نگهبان اوت‌باند پنل ایکس‌یو‌آی (xui-failover)
------------------------------------------------------------
کار این برنامه:
  ۱) هر چند دقیقه مسیر اوت‌باند فعال را از داخل خود ایکس‌ری آزمایش می‌کند.
  ۲) اگر مسیر قطع شد، با حفظ همان قانون‌های مسیریابی، ترافیک را به
     اوت‌باند زاپاس می‌برد و پنل را دوباره بالا می‌آورد.
  ۳) بعد از سالم‌شدن اوت‌باند اصلی، (اگر اجازه داده باشید) برمی‌گردد.
  ۴) همه‌چیز از فایل تنظیمات خوانده می‌شود؛ هیچ مقدار ثابتی در کد نیست.

استفاده:
  python3 xui_failover.py --config /etc/xui-failover/config.ini --setup
  python3 xui_failover.py --config /etc/xui-failover/config.ini --status
  python3 xui_failover.py --config /etc/xui-failover/config.ini --once
  python3 xui_failover.py --config /etc/xui-failover/config.ini --loop
"""

from __future__ import annotations

import argparse
import base64
import configparser
import copy
import fcntl
import json
import logging
import logging.handlers
import os
import shutil
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
from datetime import datetime

LOG = logging.getLogger("xui-failover")

TPL_KEY = "xrayTemplateConfig"
ORIG_SUFFIX = "__failover_orig"   # کپی موقت اوت‌باند اصلی برای سنجش سلامت


# ----------------------------------------------------------------------------
# ابزارهای عمومی
# ----------------------------------------------------------------------------

def now_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")




def writable_dir(path: str) -> str:
    """پوشه‌ی قابل‌نوشتن؛ اگر نبود، پوشه‌ی موقت."""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write-test")
        with open(probe, "w") as f:
            f.write("ok")
        os.unlink(probe)
        return path
    except Exception:
        alt = os.path.join(tempfile.gettempdir(), "xui-failover-state")
        os.makedirs(alt, exist_ok=True)
        return alt


def atomic_write(path: str, text: str, mode: int = 0o600) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class Cfg:
    """خواننده‌ی فایل تنظیمات با مقدارهای پیش‌فرض."""

    def __init__(self, path: str):
        self.path = path
        cp = configparser.RawConfigParser()
        if not os.path.exists(path):
            raise FileNotFoundError(f"فایل تنظیمات پیدا نشد: {path}")
        cp.read(path, encoding="utf-8")
        self.cp = cp

    # متن خام (برای رمز که ممکن است خالی باشد)
    def raw(self, sec: str, key: str, default: str = "") -> str:
        try:
            v = self.cp.get(sec, key)
        except Exception:
            return default
        return v.strip() if v is not None else default

    def s(self, sec: str, key: str, default: str = "") -> str:
        v = self.raw(sec, key, default)
        return v if v else default

    def i(self, sec: str, key: str, default: int = 0) -> int:
        try:
            return int(float(self.raw(sec, key, str(default))))
        except Exception:
            return default

    def f(self, sec: str, key: str, default: float = 0.0) -> float:
        try:
            return float(self.raw(sec, key, str(default)))
        except Exception:
            return default

    def b(self, sec: str, key: str, default: bool = False) -> bool:
        v = self.raw(sec, key, "").lower()
        if v in ("1", "true", "yes", "on", "بله"):
            return True
        if v in ("0", "false", "no", "off", "خیر"):
            return False
        return default

    def pairs(self) -> list[tuple[str, str]]:
        """جفت‌های (اصلی، زاپاس)."""
        raw = self.s("failover", "map", "")
        out: list[tuple[str, str]] = []
        if raw:
            for part in raw.split(","):
                part = part.strip()
                if not part:
                    continue
                if ":" not in part:
                    raise ValueError(f"در map باید هر جفت به شکل اصلی:زاپاس نوشته شود، نه «{part}»")
                a, b = part.split(":", 1)
                a, b = a.strip(), b.strip()
                if a and b:
                    out.append((a, b))
        if not out:
            p = self.s("failover", "primary", "")
            b = self.s("failover", "backup", "")
            if p and b:
                out.append((p, b))
        return out

    def password(self) -> str:
        p = self.raw("panel", "password", "")
        if p:
            return p
        env = self.s("panel", "password_env", "")
        if env:
            return os.environ.get(env, "")
        return ""



# ----------------------------------------------------------------------------
# ساختار تنظیمات (منبع یگانه برای رابط کاربری و برنامه)
# ----------------------------------------------------------------------------
# هر قلم: (کلید، نوع، پیش‌فرض، توضیح، پیشرفته؟، گزینه‌ها)
# نوع‌ها: str | int | float | bool | choice | secret

SCHEMA: list[tuple[str, str, list[tuple]]] = [
    ("panel", "پنل و دیتابیس", [
        ("url", "str", "http://127.0.0.1:3081", "اگر روی همین سرور است 127.0.0.1 و درگاه واقعی.", False, None),
        ("base_path", "str", "auto", "«auto» یعنی از دیتابیس خوانده شود.", False, None),
        ("username", "str", "admin", "", False, None),
        ("password", "secret", "", "خالی = خواندن از متغیر محیطی.", False, None),
        ("password_env", "str", "XUI_PASSWORD", "", True, None),
        ("timeout", "int", "10", "", False, None),
        ("mode", "choice", "panel", "مدیریت همیشه از راه ای‌پی‌آی پنل (حالت محلی حذف شد).", False, ["panel"]),
        ("save_mode", "choice", "auto", "auto: اول ای‌پی‌آی، بعد دیتابیس.", False, ["auto", "api", "db"]),
        ("db_path", "str", "/etc/x-ui/x-ui.db", "", True, None),
        ("xray_config", "str", "/usr/local/x-ui/bin/config.json", "", True, None),
        ("xray_bin", "str", "/usr/local/x-ui/bin/xray-linux-amd64", "", True, None),
        ("restart_cmd", "str", "systemctl restart x-ui", "", True, None),
        ("restart_wait", "int", "30", "", True, None),
    ]),
    ("check", "بررسی سلامت", [
        ("interval", "int", "1", "۱ = هر ثانیه. 600 = هر ۱۰ دقیقه.", False, None),
        ("timeout", "int", "8", "", False, None),
        ("retries", "int", "2", "", False, None),
        ("retry_gap", "int", "3", "", False, None),
        ("fail_threshold", "int", "1", "چند بررسی ناموفق پشت‌سرهم = قطع (وقتی آستانه‌ی زمانی صفر است).", True, None),
        ("fail_after_seconds", "int", "15", "چند ثانیه قطعی مداوم = سوییچ به زاپاس. صفر = از fail_threshold استفاده کن.", False, None),
        ("fail_retry_delay", "int", "20", "", True, None),
        ("recover_threshold", "int", "1", "چند بررسی سالم پشت‌سرهم = برگشت (۱ = فوری).", False, None),
        ("auto_failback", "bool", "true", "", False, None),
        ("test_host", "str", "www.gstatic.com", "", False, None),
        ("test_port", "int", "443", "", True, None),
        ("http_verify", "bool", "true", "خاموش = فقط دست‌دادن امن آزموده می‌شود.", True, None),
        ("full_every", "int", "60", "هر چند بررسی، آزمون کامل (TLS+HTTP) انجام شود.", True, None),
        ("detect", "choice", "socks", "socks: آزمون کامل مسیر · tcp: فقط باز بودن درگاه.", True, ["socks", "tcp"]),
        ("probe_inbound", "str", "failover-probe", "", True, None),
        ("probe_primary_inbound", "str", "failover-probe-primary", "", True, None),
        ("probe_port", "int", "20808", "", True, None),
        ("probe_primary_port", "int", "20809", "", True, None),
    ]),
    ("failover", "سوییچ", [
        ("primary", "str", "out-primary", "", False, None),
        ("backup", "str", "out-backup", "", False, None),
        ("map", "str", "", "a:a2, b:b2 — خالی یعنی همان دو تای بالا.", True, None),
        ("switch_mode", "choice", "remap", "remap: تغییر مقصد قانون‌ها · body: عوض‌کردن بدنه.", True, ["remap", "body"]),
        ("alarm_on_both_down", "bool", "true", "", True, None),
        ("adopt_all", "bool", "true", "همه‌ی قانون‌ها (کانفیگ‌های تازه‌ی پنل) هم با سوییچ جابجا شوند.", False, None),
    ]),
    ("logging", "گزارش", [
        ("file", "str", "/var/log/xui-failover.log", "", False, None),
        ("level", "choice", "info", "", False, ["debug", "info", "warning", "error"]),
        ("max_bytes", "int", "1048576", "", True, None),
        ("keep", "int", "3", "", True, None),
    ]),
    ("state", "وضعیت", [
        ("dir", "str", "/var/lib/xui-failover", "", True, None),
    ]),
    ("ui", "رابط کاربری", [
        ("host", "str", "127.0.0.1", "127.0.0.1 امن‌ترین است.", False, None),
        ("port", "int", "8088", "", False, None),
        ("username", "str", "admin", "", False, None),
        ("password", "secret", "", "خالی = خواندن از متغیر محیطی.", False, None),
        ("session_hours", "int", "8", "", True, None),
    ]),
]


def schema_defaults() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for sec, _title, fields in SCHEMA:
        out[sec] = {f[0]: f[2] for f in fields}
    return out


def schema_field(sec: str, key: str):
    for s, _t, fields in SCHEMA:
        if s == sec:
            for f in fields:
                if f[0] == key:
                    return f
    return None


def validate_values(values: dict[str, dict[str, str]]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """پاک‌سازی و بررسی مقدارها. خروجی: (مقدارهای درست، خطاها)"""
    errors: list[str] = []
    clean: dict[str, dict[str, str]] = {}
    for sec, _title, fields in SCHEMA:
        clean[sec] = {}
        for key, typ, default, desc, adv, choices in fields:
            raw = (values.get(sec, {}) or {}).get(key, default)
            if raw is None:
                raw = default
            raw = str(raw).strip()
            label = f"{sec}.{key}"
            if typ == "bool":
                low = raw.lower()
                if low in ("1", "true", "yes", "on", "بله"):
                    clean[sec][key] = "true"
                elif low in ("0", "false", "no", "off", "خیر", ""):
                    clean[sec][key] = "false"
                else:
                    errors.append(f"{label}: فقط true یا false")
            elif typ in ("int", "float"):
                try:
                    num = int(raw) if typ == "int" else float(raw)
                except ValueError:
                    errors.append(f"{label}: باید عدد باشد")
                    continue
                if num < 0:
                    errors.append(f"{label}: عدد منفی مجاز نیست")
                    continue
                clean[sec][key] = str(num)
            elif typ == "choice":
                if raw not in (choices or []):
                    errors.append(f"{label}: یکی از {'، '.join(choices or [])}")
                else:
                    clean[sec][key] = raw
            else:
                clean[sec][key] = raw
    # سنجش‌های منطقی
    def g(sec, key):
        return clean.get(sec, {}).get(key, "")
    if g("check", "fail_threshold") and int(g("check", "fail_threshold")) < 1:
        errors.append("check.fail_threshold باید حداقل ۱ باشد")
    if g("check", "recover_threshold") and int(g("check", "recover_threshold")) < 1:
        errors.append("check.recover_threshold باید حداقل ۱ باشد")
    if g("check", "interval") and int(g("check", "interval")) < 1:
        errors.append("check.interval باید حداقل ۱ ثانیه باشد")
    p1, p2 = g("check", "probe_inbound"), g("check", "probe_primary_inbound")
    if p1 and p1 == p2:
        errors.append("تگ دو اینباند آزمایش نباید یکی باشد")
    if g("check", "probe_port") == g("check", "probe_primary_port"):
        errors.append("درگاه دو اینباند آزمایش نباید یکی باشد")
    if g("failover", "map"):
        try:
            for part in g("failover", "map").split(","):
                part = part.strip()
                if part and ":" not in part:
                    errors.append("failover.map: هر جفت باید به شکل اصلی:زاپاس باشد")
                    break
        except Exception:
            pass
    if g("panel", "save_mode") == "api" and not g("panel", "password"):
        errors.append("در حالت api، رمز پنل لازم است")
    return clean, errors


def render_config_text(values: dict[str, dict[str, str]], extra: dict[str, dict[str, str]] | None = None) -> str:
    """تولید متن فایل تنظیمات با توضیح فارسی."""
    extra = extra or {}
    lines = [
        "# ============================================================",
        "#  تنظیمات نگهبان اوت‌باند  (xui-failover)",
        "#  این فایل با رابط کاربری نوشته شده است؛ ویرایش دستی هم مجاز است.",
        f"#  آخرین بازنویسی: {now_str()}",
        "#  دسترسی این فایل را 600 نگه دارید.",
        "# ============================================================",
        "",
    ]
    for sec, title, fields in SCHEMA:
        lines.append(f"[{sec}]")
        lines.append(f"# {title}")
        for key, typ, default, desc, adv, choices in fields:
            val = (values.get(sec, {}) or {}).get(key, default)
            hint = desc
            if typ == "bool":
                hint += "  (true/false)"
            if choices:
                hint += f"  ({'/'.join(choices)})"
            lines.append(f"# {hint}")
            lines.append(f"{key} = {val}")
        for key, val in (extra.get(sec) or {}).items():
            if schema_field(sec, key) is None:
                lines.append("# مقدار دستی (خارج از رابط)")
                lines.append(f"{key} = {val}")
        lines.append("")
    return "\n".join(lines) + "\n"



FIELD_LABELS: dict[str, str] = {
    "panel.url": "آدرس پنل",
    "panel.base_path": "مسیر مخفی پنل",
    "panel.username": "نام کاربری پنل",
    "panel.password": "رمز پنل",
    "panel.password_env": "متغیر محیطی رمز پنل",
    "panel.timeout": "مهلت درخواست (ثانیه)",
    "panel.save_mode": "روش ذخیره‌ی قالب",
    "panel.db_path": "مسیر دیتابیس پنل",
    "panel.xray_config": "مسیر فایل قالب ایکس‌ری",
    "panel.xray_bin": "فایل اجرایی ایکس‌ری",
    "panel.restart_cmd": "فرمان راه‌اندازی مجدد",
    "panel.restart_wait": "انتظار بالا آمدن (ثانیه)",
    "check.interval": "فاصله‌ی بررسی (ثانیه)",
    "check.timeout": "مهلت اتصال (ثانیه)",
    "check.retries": "تعداد تلاش",
    "check.retry_gap": "فاصله‌ی تلاش‌ها (ثانیه)",
    "check.fail_threshold": "آستانه‌ی قطع",
    "check.fail_retry_delay": "فاصله‌ی تلاش مجدد هنگام قطع",
    "check.recover_threshold": "آستانه‌ی برگشت",
    "check.auto_failback": "برگشت خودکار",
    "check.test_host": "مقصد آزمایش",
    "check.test_port": "درگاه مقصد آزمایش",
    "check.http_verify": "بررسی کامل اچ‌تی‌تی‌پی",
    "check.detect": "روش تشخیص",
    "check.probe_inbound": "تگ اینباند آزمایش فعال",
    "check.probe_primary_inbound": "تگ اینباند آزمایش اصلی",
    "check.probe_port": "درگاه آزمایش فعال",
    "check.probe_primary_port": "درگاه آزمایش اصلی",
    "failover.primary": "اوت‌باند اصلی",
    "failover.backup": "اوت‌باند زاپاس",
    "failover.map": "جفت‌های اضافه",
    "failover.switch_mode": "روش سوییچ",
    "failover.alarm_on_both_down": "هشدار قطعی هر دو مسیر",
    "logging.file": "فایل گزارش",
    "logging.level": "سطح گزارش",
    "logging.max_bytes": "حداکثر اندازه‌ی گزارش",
    "logging.keep": "تعداد نسخه‌های گزارش",
    "state.dir": "پوشه‌ی وضعیت",
    "ui.host": "نشانی رابط کاربری",
    "ui.port": "درگاه رابط کاربری",
    "ui.username": "نام کاربری رابط",
    "ui.password": "رمز رابط کاربری",
    "ui.session_hours": "مدت اعتبار ورود (ساعت)",
}


def load_values(cfg: "Cfg") -> dict[str, dict[str, str]]:
    vals: dict[str, dict[str, str]] = {}
    for sec, _t, fields in SCHEMA:
        vals[sec] = {}
        for key, typ, default, desc, adv, choices in fields:
            vals[sec][key] = cfg.raw(sec, key, default)
    return vals


def load_extra(cfg: "Cfg") -> dict[str, dict[str, str]]:
    known = {(s, f[0]) for s, _t, fs in SCHEMA for f in fs}
    extra: dict[str, dict[str, str]] = {}
    for sec in cfg.cp.sections():
        for key, value in cfg.cp.items(sec):
            if (sec, key) not in known:
                extra.setdefault(sec, {})[key] = value
    return extra


# ----------------------------------------------------------------------------
# دیتابیس پنل
# ----------------------------------------------------------------------------

class PanelDB:
    def __init__(self, path: str):
        self.path = path

    def _conn(self, readonly: bool = False) -> sqlite3.Connection:
        if readonly:
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        else:
            con = sqlite3.connect(self.path, timeout=20, isolation_level=None)
            con.execute("PRAGMA busy_timeout=15000")
        return con

    def check(self) -> None:
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"دیتابیس پنل پیدا نشد: {self.path}")
        with self._conn(readonly=True) as con:
            con.execute("SELECT 1 FROM settings LIMIT 1").fetchone()

    def get_setting(self, key: str, readonly: bool = True) -> str | None:
        with self._conn(readonly=readonly) as con:
            row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else None

    def read_template(self) -> str | None:
        return self.get_setting(TPL_KEY)

    def write_template(self, text: str) -> None:
        last = None
        for attempt in range(4):
            try:
                con = self._conn()
                try:
                    row = con.execute("SELECT id FROM settings WHERE key = ?", (TPL_KEY,)).fetchone()
                    if row:
                        con.execute("UPDATE settings SET value = ? WHERE key = ?", (text, TPL_KEY))
                    else:
                        con.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (TPL_KEY, text))
                finally:
                    con.close()
                return
            except sqlite3.OperationalError as e:  # قفل موقت
                last = e
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"نوشتن در دیتابیس نشد: {last}")

    def list_inbounds(self) -> list[dict]:
        with self._conn(readonly=True) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id, remark, enable, listen, port, protocol, settings, stream_settings, tag, sniffing FROM inbounds"
            ).fetchall()
        return [dict(r) for r in rows]

    def probe_inbounds(self, tags: list[str]) -> dict[str, dict]:
        if not tags:
            return {}
        q = ",".join("?" for _ in tags)
        with self._conn(readonly=True) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                f"SELECT id, remark, enable, listen, port, protocol, settings, stream_settings, tag, sniffing "
                f"FROM inbounds WHERE tag IN ({q})", tags).fetchall()
        return {r["tag"]: dict(r) for r in rows}

    def ensure_probe_inbounds(self, defs: list[dict], dry: bool = False) -> list[str]:
        """ساخت یا اصلاح اینباندهای آزمایش؛ خروجی: فهرست کارهای انجام‌شده."""
        actions: list[str] = []
        existing = self.probe_inbounds([d["tag"] for d in defs])
        con = None if dry else self._conn()
        try:
            for d in defs:
                cur = existing.get(d["tag"])
                if cur is None:
                    actions.append(f"ساخت اینباند آزمایش «{d['tag']}» روی درگاه {d['port']}")
                    if dry:
                        continue
                    con.execute(
                        "INSERT INTO inbounds (user_id, up, down, total, remark, enable, expiry_time, "
                        "listen, port, protocol, settings, stream_settings, tag, sniffing) "
                        "VALUES (0,0,0,0,?,1,0,?,?,?,?,?,?,?)",
                        (d["remark"], "127.0.0.1", d["port"], "socks",
                         d["settings"], d["stream"], d["tag"], d["sniffing"]))
                else:
                    fixes = []
                    if int(cur.get("port") or 0) != d["port"]:
                        fixes.append("port")
                    if (cur.get("listen") or "") != "127.0.0.1":
                        fixes.append("listen")
                    if cur.get("protocol") != "socks":
                        fixes.append("protocol")
                    if int(cur.get("enable") or 0) != 1:
                        fixes.append("enable")
                    if fixes:
                        actions.append(f"اصلاح اینباند آزمایش «{d['tag']}» ({'، '.join(fixes)})")
                        if dry:
                            continue
                        sets, vals = [], []
                        if "port" in fixes:
                            sets.append("port = ?"); vals.append(d["port"])
                        if "listen" in fixes:
                            sets.append("listen = ?"); vals.append("127.0.0.1")
                        if "protocol" in fixes:
                            sets.append("protocol = ?"); vals.append("socks")
                        if "enable" in fixes:
                            sets.append("enable = 1")
                        vals.append(d["tag"])
                        con.execute(f"UPDATE inbounds SET {', '.join(sets)} WHERE tag = ?", vals)
                if not dry and cur is None:
                    pass
        finally:
            if con is not None:
                con.close()
        return actions

    def delete_inbounds(self, tags: list[str], dry: bool = False) -> list[str]:
        done = []
        if not tags:
            return done
        if dry:
            return [f"حذف اینباند آزمایش «{t}»" for t in tags]
        con = self._conn()
        try:
            for t in tags:
                con.execute("DELETE FROM client_traffics WHERE inbound_id IN (SELECT id FROM inbounds WHERE tag = ?)", (t,))
                con.execute("DELETE FROM inbounds WHERE tag = ?", (t,))
                done.append(f"حذف اینباند آزمایش «{t}»")
        finally:
            con.close()
        return done

    def backup(self, dest: str) -> None:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        src = sqlite3.connect(self.path, timeout=20)
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()


# ----------------------------------------------------------------------------
# کار با قالب ایکس‌ری
# ----------------------------------------------------------------------------

SOCKS_SETTINGS = json.dumps({
    "auth": "noauth",
    "accounts": [{"user": "", "pass": ""}],
    "udp": False,
    "ip": "127.0.0.1",
    "userLevel": 0,
}, ensure_ascii=False)

PROBE_STREAM = json.dumps({
    "network": "tcp",
    "security": "none",
    "tcpSettings": {"acceptProxyProtocol": False, "header": {"type": "none"}},
}, ensure_ascii=False)

PROBE_SNIFF = json.dumps({
    "enabled": False,
    "destOverride": ["http", "tls"],
    "metadataOnly": False,
    "routeOnly": False,
}, ensure_ascii=False)


def probe_defs(cfg: Cfg) -> list[dict]:
    return [
        {"tag": cfg.s("check", "probe_inbound", "failover-probe"),
         "port": cfg.i("check", "probe_port", 20808),
         "remark": "failover-probe",
         "settings": SOCKS_SETTINGS, "stream": PROBE_STREAM, "sniffing": PROBE_SNIFF},
        {"tag": cfg.s("check", "probe_primary_inbound", "failover-probe-primary"),
         "port": cfg.i("check", "probe_primary_port", 20809),
         "remark": "failover-probe-primary",
         "settings": SOCKS_SETTINGS, "stream": PROBE_STREAM, "sniffing": PROBE_SNIFF},
    ]


def parse_template(text: str) -> dict:
    try:
        tpl = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"قالب ایکس‌ری JSON معتبر نیست: {e}")
    if not isinstance(tpl, dict):
        raise ValueError("قالب ایکس‌ری باید یک شیء JSON باشد")
    return tpl


def _rules(tpl: dict) -> list:
    routing = tpl.setdefault("routing", {})
    if not isinstance(routing, dict):
        routing = tpl["routing"] = {}
    rules = routing.setdefault("rules", [])
    if not isinstance(rules, list):
        rules = routing["rules"] = []
    return rules


def _rule_tags(rule: dict) -> list[str]:
    tags = rule.get("inboundTag")
    if isinstance(tags, str):
        return [tags]
    if isinstance(tags, list):
        return [t for t in tags if isinstance(t, str)]
    return []


def rules_ready(tpl: dict, cfg: Cfg) -> bool:
    """آیا قانون‌های آزمایش در بالای فهرست هستند؟"""
    rules = _rules(tpl)
    p1 = cfg.s("check", "probe_inbound", "failover-probe")
    p2 = cfg.s("check", "probe_primary_inbound", "failover-probe-primary")
    head_tags = [_rule_tags(r) for r in rules[:2]]
    return any(p1 in t for t in head_tags) and any(p2 in t for t in head_tags)


def ensure_probe_rules(tpl: dict, cfg: Cfg) -> bool:
    """قانون‌های آزمایش را (اگر نبودند) به بالای فهرست اضافه می‌کند."""
    rules = _rules(tpl)
    p1 = cfg.s("check", "probe_inbound", "failover-probe")
    p2 = cfg.s("check", "probe_primary_inbound", "failover-probe-primary")
    primary = cfg.pairs()[0][0] if cfg.pairs() else ""

    have1 = any(p1 in _rule_tags(r) for r in rules)
    have2 = any(p2 in _rule_tags(r) for r in rules)
    changed = False
    if not have2:
        rules.insert(0, {"type": "field", "inboundTag": [p2], "outboundTag": primary})
        changed = True
    if not have1:
        active = _current_probe_target(tpl, cfg) or primary
        rules.insert(0, {"type": "field", "inboundTag": [p1], "outboundTag": active})
        changed = True
    # اطمینان از این‌که در بالای فهرست‌اند
    for tag in (p1, p2):
        for i, r in enumerate(rules):
            if tag in _rule_tags(r) and i >= 2:
                rules.insert(0, rules.pop(i))
                changed = True
    return changed


def _current_probe_target(tpl: dict, cfg: Cfg) -> str | None:
    p1 = cfg.s("check", "probe_inbound", "failover-probe")
    for r in _rules(tpl):
        if p1 in _rule_tags(r):
            return r.get("outboundTag")
    return None


def detect_active(tpl: dict, cfg: Cfg, mode: str = "remap") -> str:
    """حالت فعلی: primary یا backup."""
    if mode == "body":
        pairs = cfg.pairs()
        first = pairs[0][0] if pairs else None
        if first and outbound_by_tag(tpl, first + ORIG_SUFFIX) is not None:
            return "backup"
        return "primary"
    tag = _current_probe_target(tpl, cfg)
    backups = {b for _, b in cfg.pairs()}
    if tag and tag in backups:
        return "backup"
    return "primary"


def set_probe_primary_target(tpl: dict, cfg: Cfg, tag: str) -> None:
    p2 = cfg.s("check", "probe_primary_inbound", "failover-probe-primary")
    for r in _rules(tpl):
        if p2 in _rule_tags(r):
            r["outboundTag"] = tag
            return


def remap(tpl: dict, pairs: list[tuple[str, str]], cfg: Cfg) -> int:
    """مقصد قانون‌ها را از تگ مبدأ به تگ مقصد عوض می‌کند. خروجی: تعداد تغییر."""
    p2 = cfg.s("check", "probe_primary_inbound", "failover-probe-primary")
    frm = {a for a, _ in pairs}
    to = {a: b for a, b in pairs}
    count = 0
    for r in _rules(tpl):
        if p2 in _rule_tags(r):
            continue  # قانون آزمایش اصلی همیشه به اصلی می‌ماند
        tag = r.get("outboundTag")
        if isinstance(tag, str) and tag in frm:
            r["outboundTag"] = to[tag]
            count += 1
    return count


SPECIAL_PROTOCOLS = {"freedom", "blackhole", "dns", "loopback"}


def proxy_tags(tpl: dict) -> list[str]:
    """تگ اوت‌باندهایی که واقعاً پروکسی‌اند (نه freedom/blackhole/dns)."""
    out = []
    for o in tpl.get("outbounds") or []:
        tag = o.get("tag")
        proto = str(o.get("protocol") or "").lower()
        if tag and proto not in SPECIAL_PROTOCOLS:
            out.append(tag)
    return out


def managed_tags(tpl: dict, cfg: "Cfg") -> list[str]:
    """تگ‌هایی که هنگام سوییچ باید به مقصد فعال منتقل شوند."""
    pairs = cfg.pairs()
    tags = {t for p in pairs for t in p if t}
    if cfg.b("failover", "adopt_all", True):
        tags.update(proxy_tags(tpl))
    return sorted(tags)


def body_swap(tpl: dict, pair: tuple[str, str]) -> dict | None:
    """بدنه‌ی اوت‌باند اصلی را با بدنه‌ی زاپاس عوض می‌کند (تگ دست‌نخورده)."""
    a, b = pair
    src = dst = None
    for ob in tpl.get("outbounds") or []:
        if ob.get("tag") == a:
            src = ob
        elif ob.get("tag") == b:
            dst = ob
    if src is None or dst is None:
        return None
    saved = copy.deepcopy({k: v for k, v in src.items() if k != "tag"})
    for k in list(src.keys()):
        if k != "tag":
            del src[k]
    for k, v in dst.items():
        if k != "tag":
            src[k] = copy.deepcopy(v)
    return saved


def restore_body(tpl: dict, tag: str, saved: dict) -> bool:
    for ob in tpl.get("outbounds") or []:
        if ob.get("tag") == tag:
            for k in list(ob.keys()):
                if k != "tag":
                    del ob[k]
            ob.update(copy.deepcopy(saved))
            return True
    return False


OUTBOUND_PROTOCOLS = ["vless", "vmess", "trojan", "shadowsocks", "socks", "http"]
SHADOWSOCKS_METHODS = ["aes-128-gcm", "aes-256-gcm", "chacha20-poly1305", "xchacha20-poly1305"]


def build_outbound(spec: dict) -> dict:
    """از مشخصات فرم یک اوت‌باند معتبر ایکس‌ری می‌سازد."""
    tag = str(spec.get("tag", "")).strip()
    proto = str(spec.get("protocol", "")).strip().lower()
    server = str(spec.get("server", "")).strip()
    if not tag:
        raise ValueError("تگ اوت‌باند را بنویسید")
    if proto not in OUTBOUND_PROTOCOLS:
        raise ValueError("پروتکل پشتیبانی نمی‌شود")
    if not server:
        raise ValueError("نشانی سرور را بنویسید")
    try:
        port = int(str(spec.get("port", "")).strip())
    except ValueError:
        raise ValueError("درگاه باید عدد باشد")
    if not (1 <= port <= 65535):
        raise ValueError("درگاه باید بین ۱ تا ۶۵۵۳۵ باشد")

    ob: dict = {"tag": tag, "protocol": proto}
    if proto == "vless":
        uid = str(spec.get("uuid", "")).strip()
        if not uid:
            raise ValueError("شناسه‌ی کاربر (UUID) لازم است")
        st = {"address": server, "port": port, "id": uid, "encryption": "none"}
        flow = str(spec.get("flow", "")).strip()
        if flow:
            st["flow"] = flow
        ob["settings"] = st
    elif proto == "vmess":
        uid = str(spec.get("uuid", "")).strip()
        if not uid:
            raise ValueError("شناسه‌ی کاربر (UUID) لازم است")
        st = {"address": server, "port": port, "id": uid, "security": "auto"}
        try:
            aid = int(str(spec.get("alter_id", "0") or "0"))
        except ValueError:
            aid = 0
        if aid:
            st["alterId"] = aid
        ob["settings"] = st
    elif proto == "trojan":
        pwd = str(spec.get("password", "")).strip()
        if not pwd:
            raise ValueError("رمز اوت‌باند لازم است")
        ob["settings"] = {"address": server, "port": port, "password": pwd}
    elif proto == "shadowsocks":
        pwd = str(spec.get("password", "")).strip()
        method = str(spec.get("method", "")).strip() or "aes-256-gcm"
        if not pwd:
            raise ValueError("رمز اوت‌باند لازم است")
        if method not in SHADOWSOCKS_METHODS:
            raise ValueError("روش رمزنگاری پشتیبانی نمی‌شود")
        ob["settings"] = {"address": server, "port": port, "method": method, "password": pwd}
    else:  # socks / http
        srv = {"address": server, "port": port}
        user = str(spec.get("username", "")).strip()
        if user:
            srv["user"] = user
            srv["pass"] = str(spec.get("password", ""))
        ob["settings"] = srv

    net = str(spec.get("network", "tcp") or "tcp").lower()
    sec = str(spec.get("security", "none") or "none").lower()
    stream: dict = {"network": net, "security": sec}
    if net == "tcp":
        stream["tcpSettings"] = {"header": {"type": "none"}}
    if net == "ws":
        path = str(spec.get("path", "") or "/")
        ws: dict = {"path": path}
        host = str(spec.get("host", "")).strip()
        if host:
            ws["headers"] = {"Host": host}
        stream["wsSettings"] = ws
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": str(spec.get("service_name", "")).strip()}
    if sec == "tls":
        sni = str(spec.get("server_name", "")).strip() or server
        stream["tlsSettings"] = {
            "serverName": sni,
            "allowInsecure": bool(spec.get("allow_insecure")),
            "fingerprint": str(spec.get("fingerprint", "") or "chrome"),
        }
    elif sec == "reality":
        sni = str(spec.get("server_name", "")).strip()
        pbk = str(spec.get("public_key", "")).strip()
        if not sni or not pbk:
            raise ValueError("در حالت reality نام سرور و کلید عمومی لازم است")
        stream["realitySettings"] = {
            "serverName": sni,
            "publicKey": pbk,
            "shortId": str(spec.get("short_id", "")).strip(),
            "fingerprint": str(spec.get("fingerprint", "") or "chrome"),
            "spiderX": "",
        }
    ob["streamSettings"] = stream
    return ob


def _b64pad(txt: str) -> str:
    return txt + "=" * (-len(txt) % 4)


def parse_share_link(link: str) -> dict:
    """لینک vless/vmess/trojan/ss را به مشخصات فرم تبدیل می‌کند."""
    link = (link or "").strip()
    if not link:
        raise ValueError("لینک خالی است")
    u = urllib.parse.urlparse(link)
    scheme = (u.scheme or "").lower()
    q = dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
    spec: dict = {"security": "none", "network": "tcp", "allow_insecure": False}
    tag = urllib.parse.unquote(u.fragment or "").strip()

    if scheme == "vless":
        spec.update(protocol="vless", uuid=urllib.parse.unquote(u.username or ""),
                    server=u.hostname or "", port=str(u.port or ""))
        spec["flow"] = q.get("flow", "")
        spec["security"] = (q.get("security") or "none").lower()
        spec["network"] = (q.get("type") or "tcp").lower()
        spec["server_name"] = q.get("sni") or q.get("serverName") or ""
        spec["public_key"] = q.get("pbk", "")
        spec["short_id"] = q.get("sid", "")
        spec["fingerprint"] = q.get("fp", "")
        spec["allow_insecure"] = q.get("allowInsecure", "") in ("1", "true", "True")
        spec["path"] = urllib.parse.unquote(q.get("path", ""))
        spec["host"] = q.get("host", "")
        spec["service_name"] = q.get("serviceName", "")
    elif scheme == "trojan":
        spec.update(protocol="trojan", password=urllib.parse.unquote(u.username or ""),
                    server=u.hostname or "", port=str(u.port or ""))
        spec["security"] = (q.get("security") or "tls").lower()
        spec["network"] = (q.get("type") or "tcp").lower()
        spec["server_name"] = q.get("sni") or q.get("peer") or ""
        spec["path"] = urllib.parse.unquote(q.get("path", ""))
        spec["host"] = q.get("host", "")
        spec["service_name"] = q.get("serviceName", "")
        spec["allow_insecure"] = q.get("allowInsecure", "") in ("1", "true")
    elif scheme in ("ss", "shadowsocks"):
        body = link[len("ss://"):]
        body = body.split("#", 1)[0]
        main, _, _frag = body.partition("?")
        if "@" in main:
            userinfo, hostport = main.rsplit("@", 1)
            try:
                decoded = urllib.parse.unquote(base64.urlsafe_b64decode(_b64pad(userinfo)).decode())
            except Exception:
                decoded = urllib.parse.unquote(userinfo)
            method, _, pwd = decoded.partition(":")
            host, _, port = hostport.rpartition(":")
        else:
            decoded = base64.urlsafe_b64decode(_b64pad(main)).decode()
            method, _, rest = decoded.partition(":")
            pwd, _, hostport = rest.rpartition("@")
            host, _, port = hostport.rpartition(":")
        spec.update(protocol="shadowsocks", method=method, password=pwd,
                    server=host, port=port)
    elif scheme == "vmess":
        raw = link[len("vmess://"):].strip()
        try:
            obj = json.loads(base64.urlsafe_b64decode(_b64pad(raw)).decode())
        except Exception:
            raise ValueError("لینک vmess قابل خواندن نیست")
        spec.update(protocol="vmess", uuid=str(obj.get("id", "")),
                    server=str(obj.get("add", "")), port=str(obj.get("port", "")),
                    network=(obj.get("net") or "tcp").lower(),
                    security=(obj.get("tls") or "none").lower(),
                    server_name=obj.get("sni") or "", path=obj.get("path") or "/",
                    host=obj.get("host") or "")
        if spec["security"] == "tls":
            spec["security"] = "tls"
        tag = tag or str(obj.get("ps") or "")
    else:
        raise ValueError("این نوع لینک پشتیبانی نمی‌شود (vless، vmess، trojan، ss)")

    if tag:
        spec["tag"] = tag
    if not spec.get("server"):
        raise ValueError("نشانی سرور در لینک پیدا نشد")
    if not spec.get("tag"):
        base = str(spec.get("server", "out")).replace(".", "-")[:18]
        spec["tag"] = f"backup-{base}-{spec.get('port', '')}"
    return spec


def outbound_by_tag(tpl: dict, tag: str) -> dict | None:
    for ob in tpl.get("outbounds") or []:
        if ob.get("tag") == tag:
            return ob
    return None


def outbound_endpoint(ob: dict | None) -> tuple[str, int] | None:
    """استخراج نشانی و درگاه سرور از بدنه‌ی اوت‌باند."""
    if not ob:
        return None
    s = ob.get("settings") or {}
    cands = []
    if isinstance(s, dict):
        for key in ("vnext", "servers"):
            arr = s.get(key)
            if isinstance(arr, list) and arr:
                for item in arr:
                    if isinstance(item, dict):
                        cands.append((item.get("address") or item.get("server"), item.get("port")))
        for key in ("address", "server", "serverName"):
            if s.get(key):
                cands.append((s.get(key), s.get("port")))
    stream = ob.get("streamSettings") or {}
    if isinstance(stream, dict) and stream.get("serverName"):
        pass
    for host, port in cands:
        if host and port:
            try:
                return str(host), int(port)
            except Exception:
                continue
    return None


def validate_template(tpl: dict, xray_bin: str, log=LOG) -> tuple[bool, str]:
    if not xray_bin or not os.path.exists(xray_bin):
        log.warning("فایل اجرایی ایکس‌ری پیدا نشد؛ بررسی صحت قالب انجام نشد: %s", xray_bin)
        return True, "بررسی نشد"
    fd, path = tempfile.mkstemp(suffix=".json", prefix="xui-failover-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(tpl, f, ensure_ascii=False)
        r = subprocess.run([xray_bin, "-test", "-config", path],
                           capture_output=True, text=True, timeout=45)
        out = (r.stdout or "") + (r.stderr or "")
        return r.returncode == 0, out.strip()[:800]
    except subprocess.TimeoutExpired:
        return False, "بررسی صحت قالب بیش از حد طول کشید"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ----------------------------------------------------------------------------
# آزمایش مسیر از داخل ایکس‌ری (SOCKS5)
# ----------------------------------------------------------------------------

def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("اتصال بسته شد")
        buf += chunk
    return buf


def socks5_connect(proxy_host: str, proxy_port: int, dest_host: str, dest_port: int,
                   timeout: float) -> socket.socket:
    s = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    s.settimeout(timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("پاسخ نامعتبر از واسط ساکس")
        host_b = dest_host.encode("idna") if not dest_host.replace(".", "").isdigit() else dest_host.encode()
        if len(host_b) > 255:
            raise OSError("نام مقصد بیش از حد بلند است")
        req = b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + struct.pack("!H", dest_port)
        s.sendall(req)
        head = _recv_exact(s, 4)
        if head[1] != 0:
            raise OSError(f"واسط ساکس اتصال را رد کرد (کد {head[1]})")
        atyp = head[3]
        if atyp == 1:
            _recv_exact(s, 4)
        elif atyp == 3:
            n = _recv_exact(s, 1)[0]
            _recv_exact(s, n)
        elif atyp == 4:
            _recv_exact(s, 16)
        else:
            raise OSError("نوع نشانی ناشناخته در پاسخ ساکس")
        _recv_exact(s, 2)
        return s
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        raise


def probe_https(proxy_port: int, host: str, port: int, timeout: float,
                http_verify: bool = True, verify_cert: bool = True,
                tls: bool = True) -> tuple[bool, str, float]:
    t0 = time.time()
    try:
        raw = socks5_connect("127.0.0.1", proxy_port, host, port, timeout)
    except Exception as e:
        return False, f"اتصال از مسیر واسط برقرار نشد: {e}", (time.time() - t0) * 1000
    if not tls:
        raw.close()
        return True, "مسیر باز است", (time.time() - t0) * 1000
    try:
        ctx = ssl.create_default_context()
        if not verify_cert:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        try:
            tls = ctx.wrap_socket(raw, server_hostname=host)
        except ssl.SSLError as e:
            return False, f"دست‌دادن امن ناموفق: {e}", (time.time() - t0) * 1000
        except Exception as e:
            return False, f"دست‌دادن امن ناموفق: {e}", (time.time() - t0) * 1000
        if not http_verify:
            return True, "مسیر باز است", (time.time() - t0) * 1000
        try:
            path = "/generate_204"
            tls.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                         "User-Agent: xui-failover/1.0\r\nConnection: close\r\n\r\n").encode())
            data = b""
            while len(data) < 2048:
                chunk = tls.recv(1024)
                if not chunk:
                    break
                data += chunk
            if not data:
                return False, "پاسخ اچ‌تی‌تی‌پی خالی بود", (time.time() - t0) * 1000
            status_line = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            parts = status_line.split()
            code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            ok = 200 <= code < 400
            return ok, f"پاسخ اچ‌تی‌تی‌پی {code}", (time.time() - t0) * 1000
        except Exception as e:
            return False, f"درخواست اچ‌تی‌تی‌پی ناموفق: {e}", (time.time() - t0) * 1000
    finally:
        try:
            raw.close()
        except Exception:
            pass


def probe_port_open(port: int, host: str = "127.0.0.1", timeout: float = 3.0) -> bool:
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except OSError:
        return False


def probe_tcp_endpoint(host: str, port: int, timeout: float) -> tuple[bool, str, float]:
    t0 = time.time()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True, f"درگاه {host}:{port} باز است", (time.time() - t0) * 1000
    except OSError as e:
        return False, f"درگاه {host}:{port} باز نشد: {e}", (time.time() - t0) * 1000


# ----------------------------------------------------------------------------
# ای‌پی‌آی پنل
# ----------------------------------------------------------------------------

class PanelApi:
    def __init__(self, cfg: Cfg, base_path: str, log=LOG):
        self.cfg = cfg
        self.log = log
        url = cfg.s("panel", "url", "").rstrip("/")
        if not url:
            raise ValueError("آدرس پنل در تنظیمات خالی است")
        bp = (base_path or "").strip("/")
        self.base = url + "/" + (bp + "/" if bp else "")
        self.timeout = cfg.i("panel", "timeout", 10)
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.logged_in = False
        self.last_status = 0
        self.last_msg = ""

    def _post(self, path: str, data: dict | None = None, timeout: float | None = None) -> tuple[int, str]:
        body = urllib.parse.urlencode(data or {}).encode()
        req = urllib.request.Request(self.base + path, data=body, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        req.add_header("User-Agent", "xui-failover/1.0")
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, (e.read() or b"").decode("utf-8", "replace")

    def login(self, two_factor: str = "") -> bool:
        user = self.cfg.s("panel", "username", "")
        pwd = self.cfg.password()
        if not user or not pwd:
            self.log.warning("نام کاربری یا رمز پنل خالی است؛ ورود به پنل انجام نشد")
            return False
        try:
            form = {"username": user, "password": pwd}
            if two_factor:
                form["twoFactorCode"] = two_factor
            code, txt = self._post("login", form)
        except Exception as e:
            self.log.warning("ارتباط با پنل برقرار نشد: %s", e)
            return False
        ok = False
        self.last_status = code
        try:
            obj = json.loads(txt)
            ok = bool(obj.get("success"))
            self.last_msg = str(obj.get("msg") or obj.get("message") or "").strip()
        except Exception:
            ok = code == 200 and "\"success\":true" in txt.replace(" ", "")
            self.last_msg = txt.strip()[:200]
        self.logged_in = ok
        if not ok:
            self.log.warning("ورود به پنل ناموفق بود (کد %s): %s", code, self.last_msg or "بدون پیام")
        return ok

    def _get(self, path: str) -> tuple[int, str]:
        req = urllib.request.Request(self.base + path, method="GET")
        req.add_header("User-Agent", "xui-failover/1.0")
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, (e.read() or b"").decode("utf-8", "replace")

    def probe(self, two_factor: str = "") -> tuple[bool, str, dict]:
        """آزمون کامل اتصال به پنل. خروجی: (موفق، پیام، اطلاعات)"""
        if not self.login(two_factor):
            if self.last_status == 404:
                msg = "مسیر ورود پیدا نشد (کد ۴۰۴)؛ مسیر مخفی پنل را درست وارد کنید"
            elif self.last_status in (401, 403):
                msg = f"پنل درخواست را رد کرد (کد {self.last_status})"
            elif self.last_status == 0:
                msg = "ارتباط با پنل برقرار نشد؛ آدرس و درگاه را بررسی کنید"
            else:
                msg = f"ورود ناموفق (کد {self.last_status})"
            if self.last_msg:
                msg += f" — پاسخ پنل: {self.last_msg}"
            info = {"http": self.last_status, "panel_msg": self.last_msg}
            return False, msg, info
        info: dict = {"url": self.base.rstrip("/")}
        try:
            code, txt = self._get("panel/api/server/status")
            obj = json.loads(txt)
            payload = obj.get("obj") or {}
            if isinstance(payload, dict):
                xr = payload.get("xray") if isinstance(payload.get("xray"), dict) else {}
                info["xray_state"] = xr.get("state") or payload.get("xrayState")
                info["xray_version"] = xr.get("version") or payload.get("xrayVersion")
                info["cpu"] = payload.get("cpu")
                info["mem"] = payload.get("mem")
            info["http"] = code
        except Exception as e:
            info["status_error"] = str(e)
        return True, "اتصال به پنل برقرار است", info

    def get_xray_setting(self) -> tuple[bool, dict]:
        """قالب کامل ایکس‌ری، تگ اینباندها و مقصد آزمایش را از پنل می‌خواند."""
        if not self.logged_in and not self.login():
            return False, {"error": f"ورود ناموفق (کد {self.last_status}): {self.last_msg}"}
        try:
            code, txt = self._post("panel/xray/", {})
            obj = json.loads(txt)
        except Exception as e:
            return False, {"error": str(e)}
        if not obj.get("success"):
            return False, {"error": obj.get("msg") or f"کد {code}"}
        payload = obj.get("obj") or {}
        if isinstance(payload, str):  # پنل پاسخ را یک بار دیگر به رشته تبدیل می‌کند
            payload = json.loads(payload) if payload.strip() else {}
        return True, payload

    def test_outbound(self, ob: dict) -> tuple[bool, str, float]:
        """اوت‌باند را در خود پنل آزمایش می‌کند. خروجی: (موفق، پیام، تأخیر میلی‌ثانیه)"""
        if not self.logged_in and not self.login():
            return False, "ورود به پنل ناموفق بود", 0.0
        payload = {"outbound": json.dumps(ob, ensure_ascii=False)}
        last = "آزمون ناموفق"
        for _ in range(3):
            try:
                code, txt = self._post("panel/xray/testOutbound", payload,
                                       timeout=max(self.timeout, 30))
                obj = json.loads(txt)
            except Exception as e:
                last = f"پنل پاسخ نداد: {e}"
                time.sleep(2)
                continue
            res = obj.get("obj")
            if isinstance(res, dict) and "success" in res:
                if res.get("success"):
                    try:
                        delay = float(res.get("delay") or 0)
                    except Exception:
                        delay = 0.0
                    return True, "پاسخ گرفت", delay
                err = str(res.get("error") or "پاسخ نگرفت")
                last = err
                if "already running" in err.lower():
                    time.sleep(2)
                    continue
                return False, err, 0.0
            last = str(obj.get("msg") or obj.get("error") or "پاسخ نامعتبر از پنل")
            if "already running" in last.lower():
                time.sleep(2)
                continue
            return False, last, 0.0
        return False, last, 0.0

    def save_template(self, text: str) -> bool:
        if not self.logged_in and not self.login():
            return False
        try:
            code, txt = self._post("panel/xray/update",
                                   {"xraySetting": text, "xraySettings": text})
        except Exception as e:
            self.log.warning("ذخیره‌ی قالب از راه پنل ناموفق بود: %s", e)
            return False
        try:
            return bool(json.loads(txt).get("success"))
        except Exception:
            return code == 200 and "\"success\":true" in txt.replace(" ", "")

    def restart_xray(self) -> bool:
        if not self.logged_in:
            return False
        try:
            code, txt = self._post("panel/api/server/restartXrayService")
            self.log.info("درخواست راه‌اندازی مجدد ایکس‌ری از راه پنل فرستاده شد (کد %s)", code)
            return code == 200
        except Exception as e:
            self.log.warning("راه‌اندازی مجدد از راه پنل ناموفق بود: %s", e)
            return False


# ----------------------------------------------------------------------------
# موتور اصلی
# ----------------------------------------------------------------------------

class Engine:
    def __init__(self, cfg: Cfg, dry_run: bool = False, log=LOG):
        self.cfg = cfg
        self.log = log
        self.dry = dry_run
        self.pairs = cfg.pairs()
        if not self.pairs:
            raise ValueError("هیچ جفت اوت‌باندی تعریف نشده است (primary/backup یا map)")
        self.db = PanelDB(cfg.s("panel", "db_path", "/etc/x-ui/x-ui.db"))
        self.state_dir = writable_dir(cfg.s("state", "dir", "/var/lib/xui-failover"))
        self.state_path = os.path.join(self.state_dir, "state.json")
        self.backup_dir = os.path.join(self.state_dir, "backup")
        self.xray_bin = cfg.s("panel", "xray_bin", "/usr/local/x-ui/bin/xray-linux-amd64")
        self.http_verify = cfg.b("check", "http_verify", True)
        self.detect = cfg.s("check", "detect", "socks").lower()
        self.switch_mode = cfg.s("failover", "switch_mode", "remap").lower()
        self.state = self._load_state()

    # ---------------- وضعیت ----------------
    def _load_state(self) -> dict:
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                return st
        except Exception:
            pass
        return {"active": "primary", "fail": 0, "ok": 0, "last_check": None,
                "last_switch": None, "body_snapshot": None, "mode": None, "history": []}

    def _record_history(self, ok: bool, ms: float, path: str) -> None:
        hist = self.state.setdefault("history", [])
        hist.append({"t": now_str(), "ok": bool(ok), "ms": int(ms or 0), "path": path})
        del hist[:-60]

    def _save_state(self) -> None:
        if self.dry:
            return
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            state = dict(self.state)
            state["updated"] = now_str()
            atomic_write(self.state_path, json.dumps(state, ensure_ascii=False, indent=2))
        except Exception as e:
            self.log.warning("ذخیره‌ی وضعیت نشد (ادامه می‌دهیم): %s", e)

    # ---------------- قالب ----------------
    def load_template(self) -> dict | None:
        text = self.db.read_template()
        if not text:
            return None
        return parse_template(text)

    def base_path(self) -> str:
        bp = self.cfg.s("panel", "base_path", "auto")
        if bp and bp.lower() != "auto":
            return bp
        try:
            return (self.db.get_setting("webBasePath") or "").strip() or "/"
        except Exception:
            return "/"

    # ---------------- آزمایش ----------------
    def fail_threshold(self) -> int:
        import math
        intv = max(1, self.cfg.i("check", "interval", 1))
        secs = self.cfg.i("check", "fail_after_seconds", 0)
        if secs > 0:
            return max(1, math.ceil(secs / intv))
        return max(1, self.cfg.i("check", "fail_threshold", 1))

    def probe_active(self) -> tuple[bool, str, float]:
        port = self.cfg.i("check", "probe_port", 20808)
        if self.detect == "tcp":
            tpl = self.load_template()
            tag = self._active_tag(tpl)
            ep = outbound_endpoint(outbound_by_tag(tpl, tag) if tpl else None)
            if not ep:
                return False, "نشانی سرور اوت‌باند فعال پیدا نشد", 0.0
            return probe_tcp_endpoint(ep[0], ep[1], self.cfg.f("check", "timeout", 8))
        full_every = max(1, self.cfg.i("check", "full_every", 60))
        n = int(self.state.get("checks") or 0) + 1
        self.state["checks"] = n
        fast = full_every > 1 and (n % full_every != 0)
        ok, detail, ms = self._retry(
            lambda: probe_https(port, self.cfg.s("check", "test_host", "www.gstatic.com"),
                                self.cfg.i("check", "test_port", 443),
                                self.cfg.f("check", "timeout", 8),
                                self.http_verify and not fast, True, True))
        return ok, detail, ms

    def probe_primary(self) -> tuple[bool, str, float]:
        port = self.cfg.i("check", "probe_primary_port", 20809)
        ok, detail, ms = self._retry(
            lambda: probe_https(port, self.cfg.s("check", "test_host", "www.gstatic.com"),
                                self.cfg.i("check", "test_port", 443),
                                self.cfg.f("check", "timeout", 8), self.http_verify))
        return ok, detail, ms

    def _retry(self, fn):
        retries = max(1, self.cfg.i("check", "retries", 2))
        gap = self.cfg.f("check", "retry_gap", 3)
        last = (False, "بدون تلاش", 0.0)
        for i in range(retries):
            ok, detail, ms = fn()
            if ok:
                return ok, detail, ms
            last = (ok, detail, ms)
            if i < retries - 1:
                time.sleep(gap)
        return last

    def _active_tag(self, tpl: dict | None) -> str:
        if not tpl:
            return self.pairs[0][0]
        if self.switch_mode == "body":
            return self.pairs[0][0]
        return self.pairs[0][1] if detect_active(tpl, self.cfg) == "backup" else self.pairs[0][0]

    # ---------------- ذخیره و راه‌اندازی ----------------
    def save_template(self, tpl: dict, text: str) -> bool:
        """ذخیره با اولویت ای‌پی‌آی، سپس دیتابیس؛ با بازخوانی و بررسی."""
        mode = self.cfg.s("panel", "save_mode", "auto").lower()
        if self.dry:
            self.log.info("[آزمایشی] قالب جدید ذخیره نمی‌شود")
            return True
        saved = False
        if mode in ("auto", "api") and self.cfg.password():
            try:
                api = PanelApi(self.cfg, self.base_path(), self.log)
                if api.login() and api.save_template(text):
                    saved = self._verify_saved(tpl)
                    if saved:
                        self.log.info("قالب از راه ای‌پی‌آی پنل ذخیره شد")
            except Exception as e:
                self.log.warning("ذخیره از راه ای‌پی‌آی ناموفق: %s", e)
        if not saved and mode in ("auto", "db"):
            self.db.write_template(text)
            saved = self._verify_saved(tpl)
            if saved:
                self.log.info("قالب مستقیم در دیتابیس ذخیره شد")
        if not saved:
            self.log.error("ذخیره‌ی قالب در هیچ روشی تأیید نشد")
        return saved

    def _verify_saved(self, tpl: dict) -> bool:
        try:
            text = self.db.read_template()
            if not text:
                return False
            on_disk = parse_template(text)
            if self.switch_mode == "body":
                a, b = self.pairs[0]
                return outbound_by_tag(on_disk, a) == outbound_by_tag(tpl, a)
            return _rules_signature(on_disk) == _rules_signature(tpl)
        except Exception as e:
            self.log.warning("بازخوانی قالب برای بررسی ذخیره ناموفق: %s", e)
            return False

    def restart(self) -> bool:
        if self.dry:
            self.log.info("[آزمایشی] پنل راه‌اندازی مجدد نمی‌شود")
            return True
        mode = self.cfg.s("panel", "save_mode", "auto").lower()
        if mode in ("auto", "api") and self.cfg.password():
            try:
                api = PanelApi(self.cfg, self.base_path(), self.log)
                if api.login() and api.restart_xray():
                    return True
            except Exception:
                pass
        cmd = self.cfg.s("panel", "restart_cmd", "systemctl restart x-ui")
        if not cmd:
            self.log.warning("فرمان راه‌اندازی مجدد تنظیم نشده است")
            return False
        self.log.info("اجرای فرمان راه‌اندازی مجدد: %s", cmd)
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            self.log.error("راه‌اندازی مجدد ناموفق (کد %s): %s", r.returncode,
                           (r.stderr or r.stdout or "").strip()[:400])
            return False
        return True

    def wait_ready(self) -> bool:
        if self.dry:
            return True
        port = self.cfg.i("check", "probe_port", 20808)
        deadline = time.time() + self.cfg.i("panel", "restart_wait", 30)
        while time.time() < deadline:
            if probe_port_open(port, timeout=2):
                return True
            time.sleep(1)
        return False

    def backup_artifacts(self, tpl_text: str) -> None:
        if self.dry:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        os.makedirs(self.backup_dir, exist_ok=True)
        atomic_write(os.path.join(self.backup_dir, f"template-{stamp}.json"), tpl_text)
        try:
            self.db.backup(os.path.join(self.backup_dir, f"db-{stamp}.sqlite"))
        except Exception as e:
            self.log.warning("نسخه‌ی پشتیبان دیتابیس گرفته نشد: %s", e)

    # ---------------- سوییچ ----------------
    def switch_to(self, target: str) -> bool:
        tpl = self.load_template()
        if tpl is None:
            self.log.error("قالب ایکس‌ری در دیتابیس نیست")
            return False
        old_text = json.dumps(tpl, ensure_ascii=False)
        if self.switch_mode == "body":
            pair = self.pairs[0]
            a, b = pair
            orig_tag = a + ORIG_SUFFIX
            if target == "backup":
                saved = body_swap(tpl, pair)
                if not saved:
                    self.log.error("اوت‌باند اصلی یا زاپاس در قالب پیدا نشد: %s / %s", a, b)
                    return False
                self.state["body_snapshot"] = {a: {"body": saved}}
                # کپی اصلی برای سنجش سلامت واقعی مسیر اصلی
                tpl["outbounds"] = [ob for ob in (tpl.get("outbounds") or [])
                                    if ob.get("tag") != orig_tag]
                copy_ob = copy.deepcopy(saved)
                copy_ob["tag"] = orig_tag
                tpl["outbounds"].append(copy_ob)
                set_probe_primary_target(tpl, self.cfg, orig_tag)
            else:
                snap = (self.state.get("body_snapshot") or {}).get(a)
                if not snap or not snap.get("body"):
                    self.log.error("نسخه‌ی اصلی بدنه‌ی اوت‌باند ذخیره نشده است")
                    return False
                if not restore_body(tpl, a, snap["body"]):
                    self.log.error("بازگرداندن بدنه‌ی اوت‌باند اصلی ناموفق بود")
                    return False
                tpl["outbounds"] = [ob for ob in (tpl.get("outbounds") or [])
                                    if ob.get("tag") != orig_tag]
                set_probe_primary_target(tpl, self.cfg, a)
                self.state["body_snapshot"] = None
            applied = 1
        else:
            target_tag = self.pairs[0][1] if target == "backup" else self.pairs[0][0]
            mapping = [(t, target_tag) for t in managed_tags(tpl, self.cfg) if t != target_tag]
            applied = remap(tpl, mapping, self.cfg)
            if applied == 0:
                self.log.error("هیچ قانونی به اوت‌باند مبدأ اشاره نکرد؛ سوییچ انجام نشد")
                return False

        ensure_probe_rules(tpl, self.cfg)
        ok, msg = validate_template(tpl, self.xray_bin, self.log)
        if not ok:
            self.log.error("قالب جدید معتبر نیست؛ سوییچ لغو شد:\n%s", msg)
            return False

        self.backup_artifacts(old_text)
        new_text = json.dumps(tpl, ensure_ascii=False, indent=2)
        if not self.save_template(tpl, new_text):
            return False
        restarted = self.restart()
        if not restarted:
            self.log.warning("راه‌اندازی مجدد گزارش خطا داد؛ ادامه می‌دهیم")
        self.wait_ready()
        probe = self.probe_active()
        if not probe[0] and target == "backup":
            self.log.error("بعد از سوییچ به زاپاس، مسیر سالم نشد: %s", probe[1])
            self.rollback(old_text)
            return False

        self.state.update({"active": target, "fail": 0, "ok": 0,
                           "last_switch": now_str(), "last_probe": probe[1],
                           "last_probe_ok": probe[0]})
        self._save_state()
        self.log.warning("سوییچ انجام شد → اوت‌باند %s (%d قانون). وضعیت مسیر: %s",
                         "زاپاس" if target == "backup" else "اصلی", applied, probe[1])
        return True

    def rollback(self, old_text: str) -> None:
        self.log.warning("بازگرداندن قالب قبلی...")
        old_tpl = parse_template(old_text)
        new_text = json.dumps(old_tpl, ensure_ascii=False, indent=2)
        if self.save_template(old_tpl, new_text) and self.restart():
            self.wait_ready()
            self.log.warning("قالب قبلی بازگردانده شد")

    # ---------------- نصب ----------------
    def setup(self) -> int:
        self.log.info("نصب/بازبینی: اینباندهای آزمایش")
        actions = self.db.ensure_probe_inbounds(probe_defs(self.cfg), self.dry)
        for a in actions:
            self.log.info("  - %s", a)

        tpl = self.load_template()
        if tpl is None:
            path = self.cfg.s("panel", "xray_config", "/usr/local/x-ui/bin/config.json")
            self.log.warning("قالب در دیتابیس نبود؛ از فایل جاری ساخته می‌شود: %s", path)
            with open(path, "r", encoding="utf-8") as f:
                tpl = json.load(f)
            tpl["inbounds"] = []
            tpl.setdefault("outbounds", [])
            tpl.setdefault("routing", {"domainStrategy": "AsIs", "rules": []})
            tpl["routing"].setdefault("rules", [])

        missing = [t for pair in self.pairs for t in pair
                   if outbound_by_tag(tpl, t) is None]
        if missing:
            self.log.error("این تگ‌ها در اوت‌باندهای قالب نیستند: %s", "، ".join(missing))
            return 3

        changed = ensure_probe_rules(tpl, self.cfg)
        if changed:
            ok, msg = validate_template(tpl, self.xray_bin, self.log)
            if not ok:
                self.log.error("قالب معتبر نیست:\n%s", msg)
                return 4
            text = json.dumps(tpl, ensure_ascii=False, indent=2)
            self.backup_artifacts(json.dumps(tpl, ensure_ascii=False))
            if not self.save_template(tpl, text):
                return 5
            if not self.restart():
                return 6
            self.wait_ready()
        self.state["active"] = detect_active(tpl, self.cfg, self.switch_mode)
        self._save_state()
        ok, detail, ms = self.probe_active()
        self.log.info("آزمایش مسیر فعال: %s (%.0f میلی‌ثانیه) → %s", detail, ms,
                      "سالم" if ok else "قطع (نگهبان در دور بعدی سوییچ می‌کند)")
        return 0

    def teardown(self) -> int:
        tpl = self.load_template()
        if tpl:
            p1 = self.cfg.s("check", "probe_inbound", "failover-probe")
            p2 = self.cfg.s("check", "probe_primary_inbound", "failover-probe-primary")
            rules = _rules(tpl)
            keep = [r for r in rules if not (p1 in _rule_tags(r) or p2 in _rule_tags(r))]
            if len(keep) != len(rules):
                tpl["routing"]["rules"] = keep
                text = json.dumps(tpl, ensure_ascii=False, indent=2)
                self.save_template(tpl, text)
                self.restart()
                self.wait_ready()
        if tpl and self.switch_mode == "body" and self.pairs:
            a = self.pairs[0][0]
            orig = a + ORIG_SUFFIX
            if any(ob.get("tag") == orig for ob in (tpl.get("outbounds") or [])):
                tpl["outbounds"] = [ob for ob in tpl["outbounds"] if ob.get("tag") != orig]
                snap = (self.state.get("body_snapshot") or {}).get(a)
                if snap and snap.get("body"):
                    restore_body(tpl, a, snap["body"])
                set_probe_primary_target(tpl, self.cfg, a)
                text = json.dumps(tpl, ensure_ascii=False, indent=2)
                self.save_template(tpl, text)
                self.restart()
                self.wait_ready()
        for a in self.db.delete_inbounds([self.cfg.s("check", "probe_inbound", "failover-probe"),
                                          self.cfg.s("check", "probe_primary_inbound", "failover-probe-primary")],
                                         self.dry):
            self.log.info("  - %s", a)
        return 0

    # ---------------- یک دور ----------------
    def _ensure_ready(self, tpl: dict) -> dict:
        """اگر اینباند/قانون آزمایش نبود یا جابه‌جا شده بود، دوباره بسازد."""
        defs = probe_defs(self.cfg)
        have = self.db.probe_inbounds([d["tag"] for d in defs])
        missing = [d for d in defs if d["tag"] not in have]
        bad_rules = not rules_ready(tpl, self.cfg)
        if not missing and not bad_rules:
            return tpl
        self.log.warning("ساختار آزمایش ناقص یا جابه‌جا شده است؛ اصلاح می‌شود")
        if not self.dry:
            for a in self.db.ensure_probe_inbounds(defs, self.dry):
                self.log.info("  - %s", a)
        ensure_probe_rules(tpl, self.cfg)
        if self.dry:
            return tpl
        ok, msg = validate_template(tpl, self.xray_bin, self.log)
        if not ok:
            self.log.error("قالب اصلاح‌شده معتبر نیست:\n%s", msg)
            return tpl
        text = json.dumps(tpl, ensure_ascii=False, indent=2)
        self.backup_artifacts(json.dumps(tpl, ensure_ascii=False))
        if self.save_template(tpl, text):
            self.restart()
            self.wait_ready()
            return self.load_template() or tpl
        return tpl

    def run_once(self) -> int:
        tpl = self.load_template()
        if tpl is None:
            self.log.error("قالب ایکس‌ری در دیتابیس نیست؛ اول «--setup» را اجرا کنید")
            return 2

        tpl = self._ensure_ready(tpl)

        active = detect_active(tpl, self.cfg, self.switch_mode)
        self.state["active"] = active
        self.state["last_check"] = now_str()
        threshold = self.fail_threshold()

        if active == "primary":
            ok, detail, ms = self.probe_active()
            self._record_history(ok, ms, "primary")
            if ok:
                self.state["fail"] = 0
                self.state["fail_since"] = None
                self.log.debug("مسیر اصلی سالم: %s (%.0fms)", detail, ms)
                if int(self.state.get("quiet") or 0) % max(1, self.cfg.i("check", "full_every", 60)) == 0:
                    self.log.info("مسیر اصلی سالم است (%s)", detail)
            else:
                fails = int(self.state.get("fail") or 0) + 1
                self.state["fail"] = fails
                self.state.setdefault("fail_since", now_str())
                self.log.debug("مسیر اصلی قطع: %s (%d/%d)", detail, fails, threshold)
                if fails == 1:
                    self.log.warning("مسیر اصلی قطع شد؛ اگر %s ثانیه ادامه یابد سوییچ می‌کند",
                                     self.cfg.i("check", "fail_after_seconds", 180))
                if fails >= threshold:
                    self.log.error("مسیر اصلی قطع است (%d بررسی): %s", fails, detail)
                    self._save_state()
                    return 0 if self.switch_to("backup") else 10
            self.state["quiet"] = int(self.state.get("quiet") or 0) + 1
        else:
            ok, detail, ms = self.probe_primary()
            self._record_history(ok, ms, "primary-check")
            if ok:
                self.state["ok"] = int(self.state.get("ok") or 0) + 1
            else:
                self.state["ok"] = 0
            self.log.debug("اوت‌باند اصلی (در حال زاپاس): %s", detail)
            if ok and self.state["ok"] >= max(1, self.cfg.i("check", "recover_threshold", 1)) \
                    and self.cfg.b("check", "auto_failback", True):
                self.log.warning("اوت‌باند اصلی دوباره پاسخ داد؛ برگشت")
                self._save_state()
                if not self.switch_to("primary"):
                    self.log.error("برگشت به اوت‌باند اصلی ناموفق بود")
            if not ok:
                cur_ok, cur_detail, _ = self.probe_active()
                if not cur_ok and self.cfg.b("failover", "alarm_on_both_down", True):
                    last = float(self.state.get("last_alarm_ts") or 0)
                    if time.time() - last > 60:
                        self.state["last_alarm_ts"] = time.time()
                        self.log.critical("هشدار: اوت‌باند زاپاس هم قطع است: %s", cur_detail)
            self.state["quiet"] = int(self.state.get("quiet") or 0) + 1

        self._save_state()
        return 0

    def status(self) -> dict:
        tpl = self.load_template()
        info = {"active": self.state.get("active", "?"),
                "fail": self.state.get("fail", 0),
                "ok": self.state.get("ok", 0),
                "last_check": self.state.get("last_check"),
                "last_switch": self.state.get("last_switch"),
                "template": bool(tpl),
                "mode": self.switch_mode}
        if tpl:
            info["active"] = detect_active(tpl, self.cfg, self.switch_mode)
            info["outbounds"] = [ob.get("tag") for ob in (tpl.get("outbounds") or [])]
            info["rules_ready"] = rules_ready(tpl, self.cfg)
        return info



class RemoteEngine:
    """نگهبان دور: از راه ای‌پی‌آی پنل می‌خواند، آزمایش می‌کند و می‌نویسد."""

    def __init__(self, cfg: "Cfg", log=LOG):
        self.cfg = cfg
        self.log = log
        self.pairs = cfg.pairs()
        if not self.pairs:
            raise ValueError("هیچ جفت اوت‌باندی تعریف نشده است")
        self.api = PanelApi(cfg, self._base_path(), log)
        self.state_dir = writable_dir(cfg.s("state", "dir", "/var/lib/xui-failover"))
        self.state_path = os.path.join(self.state_dir, "state.json")
        self.state = self._load_state()

    def _base_path(self) -> str:
        bp = self.cfg.s("panel", "base_path", "auto")
        if bp and bp.lower() != "auto":
            return bp
        try:
            return (PanelDB(self.cfg.s("panel", "db_path", "")).get_setting("webBasePath") or "/").strip() or "/"
        except Exception:
            return "/"

    def _load_state(self) -> dict:
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                st.setdefault("history", [])
                return st
        except Exception:
            pass
        return {"active": "primary", "fail": 0, "ok": 0, "last_check": None,
                "last_switch": None, "fail_since": None, "history": []}

    def _save_state(self) -> None:
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            st = dict(self.state)
            st["updated"] = now_str()
            atomic_write(self.state_path, json.dumps(st, ensure_ascii=False, indent=2))
        except Exception as e:
            self.log.warning("ذخیره‌ی وضعیت نشد (ادامه می‌دهیم): %s", e)

    def _record(self, ok: bool, ms: float, path: str) -> None:
        hist = self.state.setdefault("history", [])
        hist.append({"t": now_str(), "ok": bool(ok), "ms": int(ms or 0), "path": path})
        del hist[:-60]

    def fail_threshold(self) -> int:
        import math
        intv = max(1, self.cfg.i("check", "interval", 1))
        secs = self.cfg.i("check", "fail_after_seconds", 0)
        if secs > 0:
            return max(1, math.ceil(secs / intv))
        return max(1, self.cfg.i("check", "fail_threshold", 1))

    def template(self) -> dict:
        ok, obj = self.api.get_xray_setting()
        if not ok:
            raise RuntimeError("پنل در دسترس نیست: " + str(obj.get("error", "")))
        tpl = obj.get("xraySetting")
        if isinstance(tpl, str):
            tpl = json.loads(tpl)
        if not isinstance(tpl, dict):
            raise RuntimeError("قالب پنل خوانده نشد")
        return tpl

    def active(self, tpl: dict | None = None) -> str:
        tpl = tpl or self.template()
        backups = {b for _, b in self.pairs}
        for r in _rules(tpl):
            if r.get("outboundTag") in backups:
                return "backup"
        return "primary"

    def check_primary(self) -> tuple[bool, str, float]:
        tpl = self.template()
        ob = outbound_by_tag(tpl, self.pairs[0][0])
        if ob is None:
            return False, "اوت‌باند اصلی در قالب پنل پیدا نشد", 0.0
        return self.api.test_outbound(ob)

    def switch_to(self, target: str) -> bool:
        try:
            tpl = self.template()
        except Exception as e:
            self.log.error("خواندن قالب پنل ناموفق: %s", e)
            return False
        target_tag = self.pairs[0][1] if target == "backup" else self.pairs[0][0]
        mapping = [(t, target_tag) for t in managed_tags(tpl, self.cfg) if t != target_tag]
        changed = remap(tpl, mapping, self.cfg)
        if changed == 0:
            self.log.error("قانونی که به این اوت‌باند اشاره کند در پنل نبود")
            return False
        ok, msg = validate_template(tpl, self.cfg.s("panel", "xray_bin", ""), self.log)
        if not ok:
            self.log.error("قالب تازه معتبر نیست: %s", msg)
            return False
        text = json.dumps(tpl, ensure_ascii=False, indent=2)
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            atomic_write(os.path.join(self.state_dir, "template-before-change.json"),
                         json.dumps(tpl, ensure_ascii=False), 0o600)
        except Exception:
            pass
        if not self.api.save_template(text):
            self.log.error("ذخیره‌ی قالب در پنل ناموفق بود")
            return False
        self.api.restart_xray()
        for _ in range(8):
            time.sleep(1.0)
            try:
                if self.active(self.template()) == target:
                    self.state.update({"active": target, "fail": 0, "ok": 0,
                                       "last_switch": now_str(), "fail_since": None})
                    self._save_state()
                    self.log.warning("سوییچ روی پنل انجام شد → %s (%d قانون)", target, changed)
                    return True
            except Exception:
                pass
        self.log.error("سوییچ نوشته شد ولی بازخوانی پنل تأیید نکرد")
        return False

    def run_once(self) -> int:
        try:
            tpl = self.template()
        except Exception as e:
            self.log.error("%s", e)
            return 2
        active = self.active(tpl)
        self.state["active"] = active
        self.state["last_check"] = now_str()
        ok, msg, delay = self.check_primary()
        self._record(ok, delay, "primary")
        now = time.time()
        secs = max(1, self.cfg.i("check", "fail_after_seconds", 20))
        if ok:
            if self.state.get("fail"):
                self.log.warning("اوت‌باند اصلی دوباره پاسخ داد")
            self.state["fail"] = 0
            self.state["fail_since"] = None
            self.state["fail_since_ts"] = 0
            if active == "backup":
                self.state["ok"] = int(self.state.get("ok") or 0) + 1
                if self.state["ok"] >= max(1, self.cfg.i("check", "recover_threshold", 1)) \
                        and self.cfg.b("check", "auto_failback", True):
                    self.log.warning("اوت‌باند اصلی سالم شد؛ برگشت به اصلی")
                    self._save_state()
                    self.switch_to("primary")
        else:
            self.state["ok"] = 0
            self.state["fail"] = int(self.state.get("fail") or 0) + 1
            ts = float(self.state.get("fail_since_ts") or 0)
            if not ts:
                ts = now
                self.state["fail_since_ts"] = ts
                self.state["fail_since"] = now_str()
                self.log.warning("اوت‌باند اصلی پاسخ نداد (%s)؛ اگر %d ثانیه ادامه یابد سوییچ می‌کند",
                                 msg, secs)
            elapsed = now - ts
            if active == "primary" and elapsed >= secs:
                self.log.error("اوت‌باند اصلی %d ثانیه قطع بود؛ سوییچ به زاپاس", int(elapsed))
                self._save_state()
                self.switch_to("backup")
            else:
                self.log.debug("قطع از %.0f ثانیه پیش (%d/%d ثانیه)", elapsed, int(elapsed), secs)
        self._save_state()
        return 0

    def status(self) -> dict:
        try:
            tpl = self.template()
            active = self.active(tpl)
            rules_ready = True
        except Exception:
            tpl, active, rules_ready = None, self.state.get("active", "?"), False
        return {"active": active, "template": bool(tpl), "rules_ready": rules_ready,
                "outbounds": [o.get("tag") for o in ((tpl or {}).get("outbounds") or [])],
                "fail": self.state.get("fail", 0), "ok": self.state.get("ok", 0),
                "last_check": self.state.get("last_check"), "last_switch": self.state.get("last_switch"),
                "mode": "panel", "state": self.state}


def _rules_signature(tpl: dict) -> list:
    sig = []
    for r in _rules(tpl):
        sig.append((tuple(_rule_tags(r)), r.get("outboundTag"), r.get("balancerTag")))
    return sig


# ----------------------------------------------------------------------------
# راه‌اندازی فرمان‌خطی
# ----------------------------------------------------------------------------

def setup_logging(cfg: Cfg | None, level: str = "info") -> None:
    LOG.setLevel(getattr(logging, level.upper(), logging.INFO))
    LOG.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    LOG.addHandler(sh)
    if cfg is not None:
        path = cfg.s("logging", "file", "/var/log/xui-failover.log")
        if path:
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                fh = logging.handlers.RotatingFileHandler(
                    path, maxBytes=cfg.i("logging", "max_bytes", 1048576),
                    backupCount=cfg.i("logging", "keep", 3), encoding="utf-8")
                fh.setFormatter(fmt)
                LOG.addHandler(fh)
            except Exception as e:
                LOG.warning("فایل گزارش باز نشد (%s): %s", path, e)


def lock_path(cfg: "Cfg") -> str:
    return os.path.join(cfg.s("state", "dir", "/var/lib/xui-failover"), "lock")


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def lock_holder(cfg: "Cfg") -> int | None:
    """شماره‌ی نگهبانی که قفل را در دست دارد (اگر زنده باشد)."""
    try:
        with open(lock_path(cfg), "r", encoding="utf-8") as f:
            pid = int((f.read().strip() or "0"))
    except Exception:
        return None
    if pid and pid != os.getpid() and pid_alive(pid):
        return pid
    return None


def acquire_lock(cfg: Cfg):
    d = cfg.s("state", "dir", "/var/lib/xui-failover")
    try:
        os.makedirs(d, exist_ok=True)
        f = open(lock_path(cfg), "w")
    except Exception:
        return None
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    try:
        f.write(str(os.getpid()))
        f.flush()
    except Exception:
        pass
    return f



def check_env(cfg: Cfg, eng: Engine) -> list[tuple[bool, str]]:
    rows: list[tuple[bool, str]] = []
    pairs = cfg.pairs()
    rows.append((bool(pairs), "جفت اوت‌باند تعریف شده: " +
                 ("، ".join(f"{a} → {b}" for a, b in pairs) if pairs else "هیچ")))
    dbp = cfg.s("panel", "db_path", "")
    rows.append((os.path.exists(dbp), f"دیتابیس پنل: {dbp}"))
    tpl = None
    try:
        tpl = eng.load_template()
        rows.append((tpl is not None, "قالب ایکس‌ری در دیتابیس"))
    except Exception as e:
        rows.append((False, f"خواندن قالب: {e}"))
    if tpl:
        for tag in [t for p in pairs for t in p]:
            rows.append((outbound_by_tag(tpl, tag) is not None,
                         f"تگ اوت‌باند «{tag}» در قالب"))
    xb = cfg.s("panel", "xray_bin", "")
    rows.append((os.path.exists(xb), f"فایل اجرایی ایکس‌ری: {xb}"))
    try:
        have = eng.db.probe_inbounds([d["tag"] for d in probe_defs(cfg)])
        rows.append((True, "اینباندهای آزمایش: " + ("ساخته شده" if have else "هنوز ساخته نشده (با --setup)")))
    except Exception as e:
        rows.append((False, f"خواندن اینباندها: {e}"))
    cmd = cfg.s("panel", "restart_cmd", "").split()
    ok_cmd = bool(cmd) and (os.path.exists(cmd[0]) or shutil.which(cmd[0]) is not None)
    rows.append((ok_cmd, f"فرمان راه‌اندازی مجدد: {cfg.s('panel', 'restart_cmd', '')}"))
    if cfg.s("panel", "save_mode", "auto").lower() == "api":
        rows.append((bool(cfg.password()), "رمز پنل برای حالت ای‌پی‌آی"))
    sd = cfg.s("state", "dir", "/var/lib/xui-failover")
    rows.append((os.access(os.path.dirname(sd) or "/", os.W_OK) or os.access(sd, os.W_OK),
                 f"پوشه‌ی وضعیت: {sd}"))
    return rows



def make_engine(cfg: "Cfg", dry_run: bool = False):
    """همیشه از راه ای‌پی‌آی پنل؛ حالت محلی بازنشسته شد."""
    if cfg.s("panel", "mode", "panel").lower() == "local":
        LOG.warning("حالت محلی بازنشسته شده؛ از حالت پنل استفاده می‌شود")
    return RemoteEngine(cfg)


def run_loop(config_path: str, cfg: "Cfg", interval: int) -> int:
    """حلقه‌ی پایدار: اگر تنظیمات یا قفل مشکل داشت، می‌میرد و دوباره شروع می‌شود."""
    while True:
        try:
            cfg = Cfg(config_path)
            make_engine(cfg)
        except Exception as e:
            LOG.error("تنظیمات هنوز آماده نیست: %s — ۳۰ ثانیه بعد دوباره تلاش می‌کنم", e)
            time.sleep(30)
            continue
        lock = acquire_lock(cfg)
        if lock is None:
            holder = lock_holder(cfg)
            if holder:
                LOG.warning("نگهبان دیگری (شماره %s) در حال اجراست؛ این نسخه اجرا نمی‌شود", holder)
            else:
                LOG.warning("قفل نگهبان در اختیار فرآیند دیگری است؛ این نسخه اجرا نمی‌شود")
            return 0
        LOG.info("شروع حلقه‌ی بررسی؛ فاصله %s ثانیه", interval)
        try:
            while True:
                try:
                    cfg = Cfg(config_path)   # تنظیمات هر دور تازه خوانده می‌شود
                    make_engine(cfg).run_once()
                except Exception as e:
                    LOG.exception("خطای غیرمنتظره در دور بررسی: %s", e)
                    time.sleep(5)
                time.sleep(max(1, interval))
        finally:
            try:
                lock.close()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="نگهبان اوت‌باند پنل ایکس‌یو‌آی")
    ap.add_argument("--config", default="/etc/xui-failover/config.ini",
                    help="مسیر فایل تنظیمات")
    ap.add_argument("--setup", action="store_true", help="ساخت اینباندها و قانون‌های آزمایش")
    ap.add_argument("--teardown", action="store_true", help="حذف اینباندها و قانون‌های آزمایش")
    ap.add_argument("--once", action="store_true", help="یک دور بررسی")
    ap.add_argument("--loop", action="store_true", help="بررسی پیوسته (برای سرویس)")
    ap.add_argument("--status", action="store_true", help="نمایش وضعیت")
    ap.add_argument("--check", action="store_true", help="بررسی پیش‌نیازها و تنظیمات")
    ap.add_argument("--panel-test", action="store_true", help="آزمون اتصال به پنل")
    ap.add_argument("--force", choices=["primary", "backup"], help="سوییچ دستی")
    ap.add_argument("--probe", action="store_true", help="فقط آزمایش مسیر فعال")
    ap.add_argument("--dry-run", action="store_true", help="بدون هیچ تغییری")
    ap.add_argument("--interval", type=int, help="بازنویسی فاصله‌ی بررسی (ثانیه)")
    ap.add_argument("--log-level", default=None)
    args = ap.parse_args(argv)

    try:
        cfg = Cfg(args.config)
    except Exception as e:
        setup_logging(None)
        LOG.error("%s", e)
        return 1

    setup_logging(cfg, args.log_level or cfg.s("logging", "level", "info"))

    if args.loop:
        return run_loop(args.config, cfg, args.interval or cfg.i("check", "interval", 1))

    if not cfg.pairs():
        LOG.error("هیچ جفت اوت‌باندی در تنظیمات نیست")
        return 1

    try:
        eng = Engine(cfg, dry_run=args.dry_run)
    except Exception as e:
        LOG.error("%s", e)
        return 1

    try:
        if args.check:
            rows = check_env(cfg, eng)
            bad = 0
            for ok, msg in rows:
                LOG.info("%s %s", "✔" if ok else "✘", msg)
                if not ok:
                    bad += 1
            LOG.info("نتیجه: %s", "همه‌چیز آماده است" if bad == 0 else f"{bad} مورد ایراد دارد")
            return 0 if bad == 0 else 1

        if args.status:
            st = eng.status()
            LOG.info("وضعیت: اوت‌باند فعال=%s | آماده=%s | قانون‌های آزمایش=%s | "
                     "بررسی آخر=%s | سوییچ آخر=%s | خطاهای پیاپی=%s | سالم‌های پیاپی=%s",
                     st.get("active"), st.get("template"), st.get("rules_ready"),
                     st.get("last_check"), st.get("last_switch"), st.get("fail"), st.get("ok"))
            if st.get("outbounds"):
                LOG.info("اوت‌باندهای قالب: %s", "، ".join(st["outbounds"]))
            return 0
    except Exception as e:
        LOG.error("خطا در خواندن وضعیت: %s", e)
        return 1

    if args.dry_run and not (args.probe or args.status):
        LOG.info("حالت آزمایشی: هیچ تغییری اعمال نمی‌شود")

    need_lock = not (args.dry_run or args.probe or args.check or args.status)
    lock = acquire_lock(cfg) if need_lock else None
    if need_lock and lock is None:
        LOG.error("نگهبان روشن است و مشغول بررسی؛ برای اقدام دستی چند ثانیه صبر کنید یا اول خاموشش کنید")
        return 9

    try:
        if args.setup:
            return eng.setup()
        if args.teardown:
            return eng.teardown()
        if args.panel_test:
            try:
                api = PanelApi(cfg, eng.base_path(), LOG)
            except Exception as e:
                LOG.error("آزمون اتصال ناموفق: %s", e)
                return 1
            ok, msg, info = api.probe()
            LOG.info("%s %s", "✔" if ok else "✘", msg)
            if info:
                LOG.info("اطلاعات پنل: %s", json.dumps(info, ensure_ascii=False))
            return 0 if ok else 1
        if args.probe:
            ok, detail, ms = eng.probe_active()
            LOG.info("آزمایش مسیر فعال: %s (%.0f میلی‌ثانیه) → %s", detail, ms,
                     "سالم" if ok else "قطع")
            return 0 if ok else 1
        if args.force:
            return 0 if eng.switch_to(args.force) else 1
        if args.once:
            return eng.run_once()
    except Exception as e:
        LOG.exception("خطا: %s", e)
        return 1

    LOG.error("یکی از گزینه‌های --setup / --once / --loop / --status / --probe / --force را بدهید")
    return 2

if __name__ == "__main__":
    sys.exit(main())
