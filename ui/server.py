#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
رابط کاربری وب نگهبان اوت‌باند (فقط کتابخانه‌ی استاندارد پایتون)
------------------------------------------------------------
اجرا:
  python3 ui/server.py --config /etc/xui-failover/config.ini

همه‌ی تنظیمات از همان فایل config.ini خوانده و در همان نوشته می‌شود.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import secrets
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import http.server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
sys.path.insert(0, ROOT)

import xui_failover as XF  # noqa: E402

VERSION = "1.0"
ENGINE_SERVICE = "xui-failover"
CURRENT_CONFIG = ""
UI_SERVICE = "xui-failover-ui"

SESSIONS: dict[str, float] = {}
CONN_CACHE: dict = {"t": 0.0, "data": None}
TPL_CACHE: dict = {"t": 0.0, "data": None}
SESSIONS_LOCK = threading.Lock()
LOGIN_FAILS: dict[str, list[float]] = {}
ACTION_LOCK = threading.Lock()

MAX_BODY = 256 * 1024


def json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def tail_file(path: str, max_bytes: int = 200_000, lines: int = 200) -> list[str]:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    rows = data.splitlines()
    return rows[-lines:]


def systemctl(*args: str) -> tuple[bool, str]:
    try:
        r = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=10)
        return r.returncode == 0, (r.stdout or r.stderr or "").strip()
    except Exception as e:
        return False, str(e)


def service_state(name: str) -> dict:
    active, out = systemctl("is-active", name)
    enabled, _ = systemctl("is-enabled", name)
    state = out.strip()
    detail = ""
    if state != "active":
        _ok, st = systemctl("status", name, "--no-pager", "-n", "6")
        lines = [l.strip() for l in st.splitlines() if l.strip()]
        detail = "\n".join(lines[-6:])[:900]
    low = state.lower()
    unit_missing = False
    if state != "active":
        ok_cat, cat_out = systemctl("cat", name)
        if not ok_cat and ("no files found" in cat_out.lower()
                           or "not found" in cat_out.lower()
                           or "could not find" in cat_out.lower()):
            unit_missing = True
            if not detail:
                detail = "یونیت سرویس نصب نشده است (نصب‌کننده آن را نساخته)"
    unavailable = (state in ("", "unknown") or "failed to connect" in low
                   or "system has not been booted" in low or unit_missing)
    return {"name": name, "active": state == "active",
            "state": ("نامشخص" if unavailable else state), "enabled": enabled,
            "detail": detail, "available": not unavailable}


class QuickCfg:
    """نمای تنظیمات برای آزمایش بدون ذخیره."""

    def __init__(self, base, panel: dict):
        self.base = base
        self.panel = panel

    def s(self, sec, key, default=""):
        if sec == "panel" and key in self.panel:
            v = str(self.panel[key])
            return v if v else default
        return self.base.s(sec, key, default)

    def raw(self, sec, key, default=""):
        if sec == "panel" and key in self.panel:
            return str(self.panel[key])
        return self.base.raw(sec, key, default)

    def i(self, sec, key, default=0):
        try:
            return int(float(self.s(sec, key, str(default))))
        except Exception:
            return default

    def f(self, sec, key, default=0.0):
        try:
            return float(self.s(sec, key, str(default)))
        except Exception:
            return default

    def b(self, sec, key, default=False):
        return str(self.s(sec, key, default)).lower() in ("1", "true", "yes", "on")

    def pairs(self):
        return self.base.pairs()

    def password(self):
        p = str(self.panel.get("password") or "")
        return p if p else self.base.password()


class ApiError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code
        self.msg = msg




def _state_dir() -> str:
    try:
        cfg = XF.Cfg(CURRENT_CONFIG)
        d = cfg.s("state", "dir", "/var/lib/xui-failover")
    except Exception:
        d = "/var/lib/xui-failover"
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".write-test")
        with open(probe, "w") as f:
            f.write("ok")
        os.unlink(probe)
        return d
    except Exception:
        alt = os.path.join(tempfile.gettempdir(), "xui-failover-state")
        os.makedirs(alt, exist_ok=True)
        return alt


def _pid_path() -> str:
    return os.path.join(_state_dir(), "engine.pid")


def _read_pid() -> int | None:
    try:
        return int(open(_pid_path()).read().strip())
    except Exception:
        return None


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_stray_engine() -> str:
    """اگر نسخه‌ی مستقیم (بدون systemd) از قبل روشن است، ببندش."""
    pid = _read_pid()
    if not _alive(pid):
        try:
            os.unlink(_pid_path())
        except OSError:
            pass
        return ""
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return ""
    for _ in range(30):
        if not _alive(pid):
            break
        time.sleep(0.1)
    if _alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.unlink(_pid_path())
    except OSError:
        pass
    return f"نسخه‌ی مستقیم قبلی (شماره {pid}) بسته شد"


def _engine_out_tail(n: int = 8) -> str:
    try:
        with open(os.path.join(_state_dir(), "engine.out"), "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4000))
            data = f.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-n:])
    except Exception:
        return ""


def engine_state() -> dict:
    """اگر systemd بود از آن، وگرنه از فرآیند مستقیم."""
    st = service_state(ENGINE_SERVICE)
    if st.get("available"):
        st["mode"] = "systemd"
        return st
    pid = _read_pid()
    alive = _alive(pid)
    return {"name": ENGINE_SERVICE, "active": alive, "enabled": alive,
            "state": "روشن" if alive else "خاموش", "available": True, "mode": "process",
            "pid": pid, "detail": "" if alive else _engine_out_tail()}


def engine_start() -> tuple[bool, str]:
    try:
        return _engine_start()
    except Exception as e:
        return False, f"روشن نشد: {e}"


def _engine_start() -> tuple[bool, str]:
    if service_state(ENGINE_SERVICE).get("available"):
        note = _kill_stray_engine()
        ok, msg = systemctl("start", ENGINE_SERVICE)
        if note:
            msg = (msg + " · " + note).strip(" ·")
        return ok, msg
    pid = _read_pid()
    if _alive(pid):
        return True, "از قبل روشن است"
    os.makedirs(_state_dir(), exist_ok=True)
    logf = open(os.path.join(_state_dir(), "engine.out"), "ab", buffering=0)
    p = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "xui_failover.py"),
         "--config", CURRENT_CONFIG, "--loop"],
        stdout=logf, stderr=subprocess.STDOUT,
        start_new_session=True, cwd=ROOT)
    XF.atomic_write(_pid_path(), str(p.pid))
    time.sleep(2.0)
    if _alive(p.pid):
        return True, f"روشن شد (شناسه {p.pid})"
    return False, _engine_out_tail() or "روشن نشد"


def engine_stop() -> tuple[bool, str]:
    if service_state(ENGINE_SERVICE).get("available"):
        ok, msg = systemctl("stop", ENGINE_SERVICE)
        note = _kill_stray_engine()
        if note:
            msg = (msg + " · " + note).strip(" ·")
        return ok, msg
    pid = _read_pid()
    if not _alive(pid):
        try:
            os.unlink(_pid_path())
        except OSError:
            pass
        return True, "از قبل خاموش بود"
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(60):
        if not _alive(pid):
            break
        time.sleep(0.1)
    if _alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.3)
        except OSError:
            pass
    try:
        os.unlink(_pid_path())
    except OSError:
        pass
    return True, "خاموش شد"


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = f"xui-failover-ui/{VERSION}"
    protocol_version = "HTTP/1.1"

    config_path: str = ""

    # ------------------------------------------------------------------
    def log_message(self, fmt, *args):  # کاهش شلوغی
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
              headers: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self'; img-src 'self' data:; connect-src 'self'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200, headers: dict | None = None):
        self._send(code, json_bytes(obj), headers=headers)

    def _err(self, msg: str, code: int = 400):
        self._json({"error": msg}, code)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        if n > MAX_BODY:
            raise ApiError("بدنه‌ی درخواست بیش از حد بزرگ است", 413)
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiError("بدنه‌ی درخواست JSON معتبر نیست", 400)
        if not isinstance(obj, dict):
            raise ApiError("بدنه باید یک شیء JSON باشد", 400)
        return obj

    # ------------------------------------------------------------------
    def _token(self) -> str | None:
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("xfui="):
                return part[5:]
        return None

    def _authed(self) -> bool:
        tok = self._token()
        if not tok:
            return False
        with SESSIONS_LOCK:
            exp = SESSIONS.get(tok)
            if not exp:
                return False
            if exp < time.time():
                SESSIONS.pop(tok, None)
                return False
        return True

    def _require(self):
        if not self._authed():
            raise ApiError("ورود لازم است", 401)
        if self.command == "POST":
            if self.headers.get("X-Requested-With") != "xfui":
                raise ApiError("درخواست نامعتبر است", 403)
            origin = self.headers.get("Origin")
            if origin:
                host = self.headers.get("Host", "")
                if urllib.parse.urlparse(origin).netloc != host:
                    raise ApiError("مبدأ درخواست مجاز نیست", 403)

    # ------------------------------------------------------------------
    def _cfg(self) -> XF.Cfg:
        return XF.Cfg(self.config_path)

    def _values(self) -> tuple[dict, dict]:
        cfg = self._cfg()
        vals = XF.load_values(cfg)
        extra = XF.load_extra(cfg)
        return vals, extra

    # ------------------------------------------------------------------
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/api/login":
                return self._err("روش نامعتبر", 405)
            self._require()
            if path == "/api/me":
                return self._json({"user": self._cfg().s("ui", "username", "admin"), "version": VERSION})
            if path == "/api/status":
                data = self._status()
                try:
                    data["connection"] = self._connection()
                except Exception as e:
                    data["connection"] = {"ok": False, "message": str(e)}
                return self._json(data)
            if path == "/api/connection":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                force = (q.get("force") or ["0"])[0] == "1"
                return self._json(self._connection(force))
            if path == "/api/config":
                vals, extra = self._values()
                return self._json(self._config_payload(vals, extra))
            if path == "/api/outbounds":
                return self._json(self._outbounds())
            if path == "/api/log":
                return self._json(self._log())
            if path == "/api/service":
                return self._json({"engine": engine_state(),
                                   "ui": service_state(UI_SERVICE)})
            return self._err("مسیر ناشناخته", 404)
        except ApiError as e:
            return self._err(e.msg, e.code)
        except Exception as e:
            return self._err(f"خطای داخلی: {e}", 500)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/login":
                return self._login()
            self._require()
            if path == "/api/logout":
                tok = self._token()
                with SESSIONS_LOCK:
                    SESSIONS.pop(tok, None)
                return self._json({"ok": True}, headers={"Set-Cookie": "xfui=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
            if path == "/api/config":
                return self._save_config()
            if path == "/api/outbounds/add":
                return self._add_outbound()
            if path == "/api/outbounds/delete":
                return self._delete_outbound()
            if path == "/api/logs/clear":
                return self._clear_logs()
            if path == "/api/state/reset":
                return self._reset_state()
            if path == "/api/outbounds/push":
                return self._push_switch()
            if path == "/api/outbounds/ping":
                return self._ping_outbound()
            if path == "/api/outbounds/parse":
                return self._parse_link()
            if path == "/api/outbounds/test":
                return self._test_outbound()
            if path == "/api/connect":
                return self._connect()
            if path == "/api/action":
                return self._action()
            if path == "/api/service":
                return self._service()
            if path == "/api/outbounds":
                return self._save_outbounds()
            return self._err("مسیر ناشناخته", 404)
        except ApiError as e:
            return self._err(e.msg, e.code)
        except Exception as e:
            return self._err(f"خطای داخلی: {e}", 500)

    # ------------------------------------------------------------------
    def _static(self, name: str):
        name = os.path.basename(name)
        p = os.path.join(STATIC, name)
        if not os.path.isfile(p):
            return self._err("فایل پیدا نشد", 404)
        ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml"}.get(
            os.path.splitext(name)[1], "application/octet-stream")
        with open(p, "rb") as f:
            data = f.read()
        return self._send(200, data, ctype)

    # ------------------------------------------------------------------
    def _login(self):
        ip = self.client_address[0]
        now = time.time()
        fails = [t for t in LOGIN_FAILS.get(ip, []) if now - t < 60]
        if len(fails) >= 6:
            raise ApiError("تلاش‌های ناموفق زیاد؛ یک دقیقه بعد دوباره امتحان کنید", 429)
        body = self._body()
        cfg = self._cfg()
        user = str(body.get("username", ""))
        pwd = str(body.get("password", ""))
        want_user = cfg.s("ui", "username", "admin")
        want_pwd = cfg.raw("ui", "password", "")
        if not want_pwd:
            raise ApiError("رمز رابط کاربری در فایل تنظیمات خالی است", 403)
        ok = secrets.compare_digest(user, want_user) and secrets.compare_digest(pwd, want_pwd)
        if not ok:
            LOGIN_FAILS.setdefault(ip, []).append(now)
            raise ApiError("نام کاربری یا رمز اشتباه است", 401)
        LOGIN_FAILS.pop(ip, None)
        tok = secrets.token_urlsafe(32)
        hours = max(1, cfg.i("ui", "session_hours", 8))
        with SESSIONS_LOCK:
            SESSIONS[tok] = time.time() + hours * 3600
        cookie = f"xfui={tok}; Path=/; Max-Age={hours * 3600}; HttpOnly; SameSite=Strict"
        return self._json({"ok": True}, headers={"Set-Cookie": cookie})

    # ------------------------------------------------------------------
    def _status(self) -> dict:
        cfg = self._cfg()
        eng = XF.make_engine(cfg)
        st = eng.status()
        pairs = cfg.pairs()
        hist = list(eng.state.get("history") or [])[-40:]
        addr = {}
        pair_rules = 0
        try:
            _src, _tpl, _api, _lbl = self._panel_template()
            for ob in ((_tpl or {}).get("outbounds") or []):
                ep = XF.outbound_endpoint(ob)
                if ob.get("tag") and ep:
                    addr[ob["tag"]] = f"{ep[0]}:{ep[1]}"
            ptags = set(XF.managed_tags(_tpl or {}, cfg))
            pair_rules = sum(1 for r in (XF._rules(_tpl) if _tpl else [])
                             if r.get("outboundTag") in ptags)
        except Exception:
            pass
        data = {
            "active": st.get("active"),
            "template": st.get("template"),
            "rules_ready": st.get("rules_ready"),
            "outbounds": st.get("outbounds") or [],
            "fail": st.get("fail", 0),
            "fail_since": eng.state.get("fail_since"),
            "fail_after_seconds": cfg.i("check", "fail_after_seconds", 180),
            "ok": st.get("ok", 0),
            "last_check": st.get("last_check"),
            "last_switch": st.get("last_switch"),
            "mode": cfg.s("panel", "mode", "panel"),
            "active_mode": st.get("mode"),
            "pairs": [{"primary": a, "backup": b,
                       "primary_addr": addr.get(a, ""), "backup_addr": addr.get(b, "")}
                      for a, b in pairs],
            "interval": cfg.i("check", "interval", 600),
            "save_mode": cfg.s("panel", "save_mode", "auto"),
            "detect": cfg.s("check", "detect", "socks"),
            "timeout": cfg.i("check", "timeout", 8),
            "pair_rules": pair_rules,
            "test_host": cfg.s("check", "test_host", "www.gstatic.com"),
            "test_port": cfg.i("check", "test_port", 443),
            "auto_failback": cfg.b("check", "auto_failback", True),
            "history": hist,
            "config_path": self.config_path,
            "state": eng.state,
            "log_file": cfg.s("logging", "file", ""),
            "service": engine_state(),
            "ui_service": service_state(UI_SERVICE),
        }
        return data

    # ------------------------------------------------------------------
    def _config_payload(self, vals: dict, extra: dict) -> dict:
        sections = []
        for name, title, fields in XF.SCHEMA:
            rows = []
            for key, typ, default, desc, adv, choices in fields:
                rows.append({
                    "key": key, "type": typ, "default": default, "desc": desc,
                    "advanced": adv, "choices": choices or [],
                    "value": (vals.get(name, {}) or {}).get(key, default),
                    "label": XF.FIELD_LABELS.get(f"{name}.{key}", key),
                })
            sections.append({"name": name, "title": title, "fields": rows})
        try:
            rev = os.path.getmtime(self.config_path)
        except Exception:
            rev = 0
        return {"sections": sections, "extras": extra, "path": self.config_path, "rev": rev}

    def _save_config(self):
        body = self._body()
        values = body.get("values") or {}
        if not isinstance(values, dict):
            raise ApiError("ساختار مقدارها نامعتبر است", 400)
        clean, errors = XF.validate_values(values)
        if errors:
            raise ApiError("؛ ".join(errors), 422)
        cfg = self._cfg()
        rev = body.get("rev")
        try:
            cur_rev = os.path.getmtime(self.config_path)
        except Exception:
            cur_rev = 0
        if rev is not None and abs(float(rev) - cur_rev) > 0.001:
            raise ApiError("تنظیمات از جای دیگری تغییر کرده؛ صفحه را تازه کنید و دوباره ذخیره کنید", 409)
        # رمز خالی نباید رمز فعلی را پاک کند
        for sec, key in (("ui", "password"), ("panel", "password")):
            if not clean.get(sec, {}).get(key) and cfg.raw(sec, key, ""):
                clean[sec][key] = cfg.raw(sec, key, "")
        extra = XF.load_extra(cfg)
        text = XF.render_config_text(clean, extra)
        # پشتیبان از نسخه‌ی قبلی
        try:
            if os.path.exists(self.config_path):
                bak = self.config_path + time.strftime(".bak-%Y%m%d-%H%M%S")
                with open(self.config_path, "rb") as f, open(bak, "wb") as g:
                    g.write(f.read())
                os.chmod(bak, 0o600)
        except Exception:
            pass
        XF.atomic_write(self.config_path, text, 0o600)
        warnings = []
        need_restart = []
        try:
            newcfg = self._cfg()
            if newcfg.raw("ui", "password", "") == "":
                warnings.append("رمز رابط کاربری خالی است؛ دوباره راه‌اندازی نخواهد شد.")
            if newcfg.s("ui", "host", "") != cfg.s("ui", "host", "") or \
                    newcfg.i("ui", "port", 0) != cfg.i("ui", "port", 0):
                need_restart.append("تغییر نشانی/درگاه رابط کاربری بعد از راه‌اندازی مجدد سرویس اعمال می‌شود.")
            if newcfg.raw("ui", "password", "") != cfg.raw("ui", "password", ""):
                need_restart.append("تغییر رمز رابط کاربری بعد از راه‌اندازی مجدد اعمال می‌شود.")
            # آزمون این‌که برنامه با تنظیمات تازه بالا می‌آید
            XF.Engine(newcfg)
        except Exception as e:
            warnings.append(f"هشدار: {e}")
        return self._json({"ok": True, "warnings": warnings, "restart": need_restart})

    # ------------------------------------------------------------------
    def _connection(self, force: bool = False, two_factor: str = "") -> dict:
        now = time.time()
        if not two_factor and not force and CONN_CACHE.get("data") and now - CONN_CACHE["t"] < 30:
            return CONN_CACHE["data"]
        cfg = self._cfg()
        eng = XF.Engine(cfg)
        data = {
            "configured": bool(cfg.s("panel", "url", "") and cfg.s("panel", "username", "")),
            "url": cfg.s("panel", "url", ""),
            "base_path": cfg.s("panel", "base_path", "auto"),
            "username": cfg.s("panel", "username", ""),
            "has_password": bool(cfg.password()),
            "db_ok": os.path.exists(cfg.s("panel", "db_path", "")),
            "save_mode": cfg.s("panel", "save_mode", "auto"),
        }
        try:
            api = XF.PanelApi(cfg, eng.base_path(), XF.LOG)
            ok, msg, info = api.probe(two_factor)
            data.update({"ok": ok, "message": msg, "info": info})
        except Exception as e:
            data.update({"ok": False, "message": str(e), "info": {}})
        if not two_factor:
            CONN_CACHE.update({"t": now, "data": data})
        return data

    # ---------------- قالب ایکس‌ری: از پنل یا دیتابیس ----------------
    def _panel_template(self, force: bool = False) -> tuple[str, dict | None, object | None, str]:
        """قالب را (اول از پنل، بعد از دیتابیس) برمی‌گرداند. ۲۰ ثانیه کش می‌شود."""
        now = time.time()
        if not force and TPL_CACHE.get("data") and now - TPL_CACHE["t"] < 20:
            return TPL_CACHE["data"]
        cfg = self._cfg()
        try:
            api = XF.PanelApi(cfg, self._base_path(cfg), XF.LOG)
            ok, obj = api.get_xray_setting()
            if ok:
                tpl = obj.get("xraySetting")
                if isinstance(tpl, str):
                    tpl = json.loads(tpl) if tpl.strip() else None
                if isinstance(tpl, dict):
                    res = ("panel", tpl, api, "پنل متصل")
                    TPL_CACHE.update({"t": now, "data": res})
                    return res
                return "panel", None, api, "پنل متصل (قالب خالی)"
        except Exception as e:
            XF.LOG.warning("خواندن قالب از پنل ناموفق: %s", e)
        try:
            eng = XF.Engine(cfg)
            tpl = eng.load_template()
            if tpl:
                return "db", tpl, None, "دیتابیس محلی"
        except Exception:
            pass
        return "none", None, None, "قالب پیدا نشد"

    def _base_path(self, cfg) -> str:
        try:
            eng = XF.Engine(cfg)
            return eng.base_path()
        except Exception:
            return "/"

    @staticmethod
    def _rule_view(rule: dict, i: int) -> dict:
        def j(v):
            if v is None:
                return ""
            if isinstance(v, list):
                return "، ".join(str(x) for x in v)
            return str(v)
        return {
            "i": i,
            "outbound": rule.get("outboundTag") or "",
            "balancer": rule.get("balancerTag") or "",
            "inbound": j(rule.get("inboundTag")),
            "domain": j(rule.get("domain")),
            "ip": j(rule.get("ip")),
            "port": j(rule.get("port")),
            "protocol": j(rule.get("protocol")),
            "user": j(rule.get("user")),
            "network": j(rule.get("network")),
            "raw": json.dumps(rule, ensure_ascii=False),
        }

    def _outbounds(self) -> dict:
        cfg = self._cfg()
        src, tpl, api, label = self._panel_template()
        tags = [ob.get("tag") for ob in ((tpl or {}).get("outbounds") or []) if ob.get("tag")]
        pairs = cfg.pairs()
        pair_tags = {t for p in pairs for t in p}
        managed = set(XF.managed_tags(tpl or {}, cfg))
        obs = []
        for ob in ((tpl or {}).get("outbounds") or []):
            ep = XF.outbound_endpoint(ob)
            obs.append({
                "tag": ob.get("tag") or "",
                "protocol": ob.get("protocol") or "",
                "address": ep[0] if ep else "",
                "port": ep[1] if ep else "",
                "is_primary": ob.get("tag") == (pairs[0][0] if pairs else ""),
                "is_backup": ob.get("tag") == (pairs[0][1] if pairs else ""),
            })
        rules = list(((tpl or {}).get("routing") or {}).get("rules") or [])
        prim = pairs[0][0] if pairs else ""
        back = pairs[0][1] if pairs else ""
        panel_active = "none"
        for r in rules:
            if r.get("outboundTag") == prim:
                panel_active = "primary"
                break
            if r.get("outboundTag") == back:
                panel_active = "backup"
        return {
            "source": src,
            "panel_active": panel_active,
            "source_label": label,
            "template": bool(tpl),
            "tags": tags,
            "outbounds": obs,
            "rules": [self._rule_view(r, i) for i, r in enumerate(rules)][:300],
            "rules_count": len(rules),
            "affected": sum(1 for r in rules if r.get("outboundTag") in managed),
            "managed_tags": sorted(managed),
            "primary": cfg.s("failover", "primary", ""),
            "backup": cfg.s("failover", "backup", ""),
            "mode": cfg.s("failover", "switch_mode", "remap"),
            "pair_tags": sorted(pair_tags),
        }

    def _apply_template(self, tpl: dict, src: str, api, old_text: str) -> tuple[bool, str]:
        text = json.dumps(tpl, ensure_ascii=False, indent=2)
        cfg = self._cfg()
        # پشتیبان
        try:
            st = cfg.s("state", "dir", "/var/lib/xui-failover")
            os.makedirs(st, exist_ok=True)
            bak = os.path.join(st, "template-before-change.json")
            XF.atomic_write(bak, old_text, 0o600)
        except Exception:
            pass
        if src == "panel" and api is not None:
            if not api.save_template(text):
                return False, "ذخیره در پنل ناموفق بود"
            api.restart_xray()
        else:
            eng = XF.Engine(cfg)
            if not eng.save_template(tpl, text):
                return False, "ذخیره در دیتابیس ناموفق بود"
            eng.restart()
            eng.wait_ready()
        # بررسی این‌که پنل سالم برگشت
        TPL_CACHE.update({"t": 0.0, "data": None})
        for _ in range(6):
            time.sleep(1.5)
            try:
                src2, tpl2, _, _ = self._panel_template(force=True)
                if tpl2 is not None:
                    tags2 = {o.get("tag") for o in (tpl2.get("outbounds") or [])}
                    new_tags = {o.get("tag") for o in (tpl.get("outbounds") or [])}
                    if new_tags <= tags2:
                        return True, "اعمال شد"
            except Exception:
                pass
        return False, "اعمال شد ولی تأیید بازخوانی نگرفت"

    def _add_outbound(self):
        body = self._body()
        spec = body.get("outbound") or {}
        if not isinstance(spec, dict):
            raise ApiError("مشخصات اوت‌باند نامعتبر است", 422)
        try:
            ob = XF.build_outbound(spec)
        except ValueError as e:
            raise ApiError(str(e), 422)
        cfg = self._cfg()
        src, tpl, api, label = self._panel_template()
        if tpl is None:
            raise ApiError("قالب ایکس‌ری در دسترس نیست؛ اول اتصال را برقرار کنید", 409)
        tpl = copy.deepcopy(tpl)  # کش را دست‌کاری نکن
        old_text = json.dumps(tpl, ensure_ascii=False)
        exists = {o.get("tag") for o in (tpl.get("outbounds") or [])}
        if ob["tag"] in exists:
            raise ApiError("اوت‌باندی با این تگ از قبل هست", 409)
        tpl.setdefault("outbounds", []).append(ob)
        ok, msg = XF.validate_template(tpl, cfg.s("panel", "xray_bin", ""), XF.LOG)
        if not ok:
            raise ApiError("قالب معتبر نیست: " + msg[:400], 422)
        if body.get("dry_run"):
            return self._json({"ok": True, "dry_run": True, "outbound": ob,
                               "source": src, "source_label": label})
        ok2, msg2 = self._apply_template(tpl, src, api, old_text)
        if not ok2:
            raise ApiError(msg2, 502)
        TPL_CACHE.update({"t": 0.0, "data": None})
        data = self._outbounds()
        data["ok"] = True
        return self._json(data)

    def _delete_outbound(self):
        body = self._body()
        tag = str(body.get("tag", "")).strip()
        if not tag:
            raise ApiError("تگ اوت‌باند لازم است", 422)
        cfg = self._cfg()
        if tag in {t for p in cfg.pairs() for t in p}:
            raise ApiError("این اوت‌باند اصلی یا زاپاس است؛ اول از «اوت‌باند اصلی/زاپاس» انتخاب را عوض کنید", 409)
        api = XF.PanelApi(cfg, self._base_path(cfg), XF.LOG)
        ok, obj = api.get_xray_setting()
        if not ok:
            raise ApiError("پنل در دسترس نیست: " + str(obj.get("error")), 502)
        tpl = copy.deepcopy(obj.get("xraySetting") or {})
        found = [o for o in (tpl.get("outbounds") or []) if o.get("tag") == tag]
        if not found:
            raise ApiError("اوت‌باندی با این تگ پیدا نشد", 404)
        refs = [r for r in XF._rules(tpl) if r.get("outboundTag") == tag]
        if refs and not body.get("force"):
            raise ApiError(f"{len(refs)} قانون مسیریابی به این اوت‌باند اشاره می‌کند؛ اول آن‌ها را تغییر دهید", 409)
        tpl["outbounds"] = [o for o in (tpl.get("outbounds") or []) if o.get("tag") != tag]
        if refs:
            tpl["routing"]["rules"] = [r for r in XF._rules(tpl) if r.get("outboundTag") != tag]
        ok2, msg = XF.validate_template(tpl, cfg.s("panel", "xray_bin", ""), XF.LOG)
        if not ok2:
            raise ApiError("قالب پس از حذف معتبر نیست: " + msg[:300], 422)
        text = json.dumps(tpl, ensure_ascii=False, indent=2)
        if not api.save_template(text):
            raise ApiError("ذخیره در پنل ناموفق بود", 502)
        api.restart_xray()
        TPL_CACHE.update({"t": 0.0, "data": None})
        return self._json({"ok": True, "tag": tag, "removed_rules": len(refs)})

    def _clear_logs(self):
        cfg = self._cfg()
        path = cfg.s("logging", "file", "")
        if path and os.path.exists(path):
            try:
                open(path, "w").close()
            except Exception as e:
                raise ApiError(f"پاک کردن گزارش ناموفق: {e}", 500)
        return self._json({"ok": True})

    def _reset_state(self):
        cfg = self._cfg()
        d = cfg.s("state", "dir", "/var/lib/xui-failover")
        for name in ("state.json", "engine.out"):
            p = os.path.join(d, name)
            try:
                if os.path.exists(p):
                    os.unlink(p)
            except Exception:
                pass
        return self._json({"ok": True})

    def _push_switch(self):
        """همان جابه‌جایی قانون‌ها را روی خود پنل اعمال می‌کند (از راه ای‌پی‌آی)."""
        body = self._body()
        target = str(body.get("to", "backup"))
        if target not in ("backup", "primary"):
            raise ApiError("مقصد نامعتبر", 422)
        cfg = self._cfg()
        api = XF.PanelApi(cfg, self._base_path(cfg), XF.LOG)
        ok, obj = api.get_xray_setting()
        if not ok:
            raise ApiError("پنل در دسترس نیست: " + str(obj.get("error")), 502)
        tpl = copy.deepcopy(obj.get("xraySetting") or {})
        pairs = cfg.pairs()
        if not pairs:
            raise ApiError("اوت‌باند اصلی و زاپاس تعریف نشده", 409)
        target_tag = pairs[0][1] if target == "backup" else pairs[0][0]
        mapping = [(t, target_tag) for t in XF.managed_tags(tpl, cfg) if t != target_tag]
        changed = XF.remap(tpl, mapping, cfg)
        if changed == 0:
            raise ApiError("در پنل، قانونی به این اوت‌باند اشاره نمی‌کند", 409)
        if body.get("dry_run"):
            return self._json({"ok": True, "changed": changed, "to": target, "dry_run": True})
        text = json.dumps(tpl, ensure_ascii=False, indent=2)
        if not api.save_template(text):
            raise ApiError("ذخیره در پنل ناموفق بود", 502)
        api.restart_xray()
        TPL_CACHE.update({"t": 0.0, "data": None})
        return self._json({"ok": True, "changed": changed, "to": target})

    def _ping_outbound(self):
        body = self._body()
        tag = str(body.get("tag", "")).strip()
        src, tpl, api, label = self._panel_template()
        if tpl is None or api is None:
            raise ApiError("برای پینگ، اتصال به پنل لازم است", 409)
        obs = {o.get("tag"): o for o in (tpl.get("outbounds") or []) if o.get("tag")}
        if tag:
            ob = obs.get(tag)
            if not ob:
                raise ApiError("اوت‌باند پیدا نشد", 404)
            if not XF.outbound_endpoint(ob):
                return self._json({"ok": False, "tag": tag, "delay": 0,
                                   "message": "این اوت‌باند نشانی ندارد و آزمایش‌شدنی نیست"})
            ok, msg, delay = api.test_outbound(ob)
            return self._json({"ok": ok, "tag": tag, "delay": delay, "message": msg})
        results = []
        for t, ob in obs.items():
            if not XF.outbound_endpoint(ob):
                results.append({"tag": t, "ok": False, "delay": 0,
                                "message": "نشانی ندارد"})
                continue
            ok, msg, delay = api.test_outbound(ob)
            results.append({"tag": t, "ok": ok, "delay": delay, "message": msg})
        return self._json({"ok": True, "results": results})

    def _parse_link(self):
        body = self._body()
        try:
            spec = XF.parse_share_link(str(body.get("link", "")))
            ob = XF.build_outbound(spec)
        except ValueError as e:
            raise ApiError(str(e), 422)
        return self._json({"ok": True, "spec": spec, "outbound": ob})

    def _test_outbound(self):
        body = self._body()
        spec = body.get("outbound") or {}
        try:
            ob = XF.build_outbound(spec)
        except ValueError as e:
            raise ApiError(str(e), 422)
        cfg = self._cfg()
        try:
            api = XF.PanelApi(cfg, self._base_path(cfg), XF.LOG)
            ok, msg, delay = api.test_outbound(ob)
        except Exception as e:
            raise ApiError(str(e), 502)
        return self._json({"ok": ok, "message": msg, "delay": delay})

    def _connect(self):
        body = self._body()
        save = body.get("save", True) is not False
        cfg = self._cfg()
        vals = XF.load_values(cfg)
        url = str(body.get("url", vals["panel"].get("url", ""))).strip()
        user = str(body.get("username", vals["panel"].get("username", ""))).strip()
        base = str(body.get("base_path", vals["panel"].get("base_path", "auto"))).strip() or "auto"
        pwd = body.get("password")
        if pwd is None or pwd == "":
            pwd = vals["panel"].get("password", "")
        if not url or not user:
            raise ApiError("آدرس پنل و نام کاربری لازم است", 422)
        if not str(url).startswith(("http://", "https://")):
            raise ApiError("آدرس باید با http:// یا https:// شروع شود", 422)
        # اگر آدرس مسیر دارد (/panel/)، همان مسیر را base_path کن
        if base == "auto":
            _p = urllib.parse.urlparse(url)
            if _p.path and _p.path.strip("/"):
                base = "/" + _p.path.strip("/")
                url = f"{_p.scheme}://{_p.netloc}"
                self.log.info("مسیر پنل از آدرس خوانده شد: %s", base)
        if not save:
            view = QuickCfg(cfg, {"url": url, "username": user, "base_path": base,
                                  "password": str(pwd)})
            try:
                api = XF.PanelApi(view, base if base != "auto" else "/", XF.LOG)
                ok, msg, info = api.probe(str(body.get("two_factor", "") or ""))
            except Exception as e:
                ok, msg, info = False, str(e), {}
            return self._json({"ok": ok, "message": msg, "info": info, "saved": False,
                               "outbounds": [], "connection": {
                                   "ok": ok, "message": msg, "info": info,
                                   "url": url, "configured": True, "db_ok": True,
                                   "save_mode": cfg.s("panel", "save_mode", "auto")}})
        vals["panel"].update({"url": url, "username": user, "base_path": base,
                              "password": str(pwd)})
        clean, errors = XF.validate_values(vals)
        if errors:
            raise ApiError("؛ ".join(errors), 422)
        extra = XF.load_extra(cfg)
        bak = self.config_path + time.strftime(".bak-%Y%m%d-%H%M%S")
        try:
            with open(self.config_path, "rb") as f, open(bak, "wb") as g:
                g.write(f.read())
            os.chmod(bak, 0o600)
        except Exception:
            pass
        XF.atomic_write(self.config_path, XF.render_config_text(clean, extra), 0o600)
        CONN_CACHE.update({"t": 0.0, "data": None})
        TPL_CACHE.update({"t": 0.0, "data": None})
        data = self._connection(force=True, two_factor=str(body.get("two_factor", "") or ""))
        tags = []
        try:
            src, tpl, _, _ = self._panel_template()
            if tpl:
                tags = [o.get("tag") for o in (tpl.get("outbounds") or []) if o.get("tag")]
        except Exception:
            pass
        return self._json({"ok": bool(data.get("ok")), "message": data.get("message", ""),
                           "info": data.get("info") or {}, "saved": True,
                           "outbounds": tags, "connection": data})

    def _save_outbounds(self):
        body = self._body()
        primary = str(body.get("primary", "")).strip()
        backup = str(body.get("backup", "")).strip()
        if not primary or not backup:
            raise ApiError("تگ اصلی و زاپاس لازم است", 422)
        if primary == backup:
            raise ApiError("تگ اصلی و زاپاس نباید یکی باشند", 422)
        cfg = self._cfg()
        old = cfg.pairs()
        old_tags = {t for p in old for t in p}
        vals = XF.load_values(cfg)
        vals["failover"]["primary"] = primary
        vals["failover"]["backup"] = backup
        vals["failover"]["switch_mode"] = "remap"
        clean, errors = XF.validate_values(vals)
        if errors:
            raise ApiError("؛ ".join(errors), 422)
        extra = XF.load_extra(cfg)
        XF.atomic_write(self.config_path, XF.render_config_text(clean, extra), 0o600)
        TPL_CACHE.update({"t": 0.0, "data": None})

        # همین حالا روی پنل هم ست کن: هر قانونی که به اوت‌باندهای قبلی/زاپاس اشاره می‌کند → اصلی تازه
        msg = "ذخیره شد"
        changed = 0
        try:
            src, tpl, api, _lbl = self._panel_template(force=True)
            if tpl is None or api is None:
                return self._json({"ok": True, "changed": 0,
                                   "message": "ذخیره شد؛ پنل در دسترس نبود و روی آن اعمال نشد"})
            tpl = copy.deepcopy(tpl)
            targets = {t for t in XF.managed_tags(tpl, cfg) if t and t != primary}
            mapping = [(t, primary) for t in targets]
            _rules_list = XF._rules(tpl)
            on_primary = sum(1 for r in _rules_list if r.get("outboundTag") == primary)
            changed = XF.remap(tpl, mapping, cfg) if mapping else 0
            ok, vmsg = XF.validate_template(tpl, cfg.s("panel", "xray_bin", ""), XF.LOG)
            if not ok:
                return self._json({"ok": True, "changed": 0,
                                   "message": "ذخیره شد؛ ولی قالب پنل معتبر نبود و اعمال نشد: " + vmsg[:200]})
            if changed:
                text = json.dumps(tpl, ensure_ascii=False, indent=2)
                if api.save_template(text):
                    api.restart_xray()
                    TPL_CACHE.update({"t": 0.0, "data": None})
                    msg = f"ذخیره شد و {changed} قانون روی پنل به «{primary}» ست شد؛ ایکس‌ری ری‌استارت شد"
                else:
                    msg = "ذخیره شد؛ ولی نوشتن روی پنل ناموفق بود"
            elif on_primary:
                msg = f"ذخیره شد؛ پنل از قبل روی «{primary}» بود و تغییری لازم نبود"
            else:
                msg = "ذخیره شد؛ هیچ قانونی به این دو اوت‌باند وصل نبود که تغییر کند"
        except Exception as e:
            msg = f"ذخیره شد؛ ولی اعمال روی پنل انجام نشد: {e}"
        return self._json({"ok": True, "changed": changed, "message": msg})

    # ---------------- قالب ایکس‌ری: از پنل یا دیتابیس ----------------
    def _log(self) -> dict:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        lines = min(2000, max(20, int((q.get("lines") or ["300"])[0])))
        level = (q.get("level") or [""])[0].upper()
        cfg = self._cfg()
        path = cfg.s("logging", "file", "")
        rows = tail_file(path, lines=lines)
        if level:
            rows = [r for r in rows if f" {level} " in r]
        return {"lines": rows, "file": path, "count": len(rows)}

    # ------------------------------------------------------------------
    ACTION_ARGS = {
        "probe": ["--probe"],
        "check": ["--check"],
        "once": ["--once"],
        "setup": ["--setup"],
        "teardown": ["--teardown"],
        "force_backup": ["--force", "backup"],
        "force_primary": ["--force", "primary"],
        "dryrun": ["--dry-run", "--once"],
    }

    def _action(self):
        body = self._body()
        name = str(body.get("action", ""))
        args = self.ACTION_ARGS.get(name)
        if not args:
            raise ApiError("اقدام ناشناخته", 404)
        if not ACTION_LOCK.acquire(blocking=False):
            raise ApiError("اقدام دیگری در حال اجراست؛ چند لحظه صبر کنید", 409)
        try:
            cmd = [sys.executable, os.path.join(ROOT, "xui_failover.py"),
                   "--config", self.config_path, *args]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            if len(out) > 6000:
                out = "…" + out[-6000:]
            return self._json({"ok": r.returncode == 0, "code": r.returncode, "output": out,
                               "action": name})
        except subprocess.TimeoutExpired:
            raise ApiError("اقدام بیش از حد طول کشید", 504)
        finally:
            ACTION_LOCK.release()

    def _service(self):
        body = self._body()
        action = str(body.get("action", ""))
        target = str(body.get("service", ENGINE_SERVICE))
        if target not in (ENGINE_SERVICE, UI_SERVICE):
            raise ApiError("سرویس نامعتبر", 422)
        if action not in ("start", "stop", "restart"):
            raise ApiError("فرمان نامعتبر", 422)
        if target == ENGINE_SERVICE:
            if action == "start":
                ok, out = engine_start()
            elif action == "stop":
                ok, out = engine_stop()
            else:
                engine_stop()
                ok, out = engine_start()
            time.sleep(0.6)
            return self._json({"ok": ok, "output": out, "service": engine_state()})
        ok, out = systemctl(action, target)
        return self._json({"ok": ok, "output": out, "service": service_state(target)})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="رابط کاربری نگهبان اوت‌باند")
    ap.add_argument("--config", default="/etc/xui-failover/config.ini")
    args = ap.parse_args(argv)

    if not os.path.exists(args.config):
        defaults = XF.schema_defaults()
        pwd = secrets.token_urlsafe(9)
        defaults["ui"]["password"] = pwd
        os.makedirs(os.path.dirname(os.path.abspath(args.config)), exist_ok=True)
        XF.atomic_write(args.config, XF.render_config_text(defaults), 0o600)
        print(f"فایل تنظیمات ساخته شد: {args.config}", flush=True)
        print(f"رمز یک‌باره‌ی رابط کاربری: {pwd}", flush=True)
        print("این رمز را یادداشت کنید و بعداً از داخل رابط عوض کنید.", flush=True)
    try:
        cfg = XF.Cfg(args.config)
    except Exception as e:
        print(f"فایل تنظیمات خوانده نشد: {e}", file=sys.stderr)
        return 1
    if not cfg.raw("ui", "password", ""):
        print("رمز رابط کاربری در [ui] خالی است. اول رمز بگذارید:\n"
              f"  در {args.config} مقدار password را تنظیم کنید یا از install.sh استفاده کنید.",
              file=sys.stderr)
        return 1
    host = cfg.s("ui", "host", "127.0.0.1")
    port = cfg.i("ui", "port", 8088)
    global CURRENT_CONFIG
    CURRENT_CONFIG = args.config
    Handler.config_path = args.config
    srv = Server((host, port), Handler)
    print(f"رابط کاربری روی http://{host}:{port}/ بالا آمد", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
