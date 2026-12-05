#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""آزمون رابط کاربری: ورود، وضعیت، تنظیمات، اتصال به پنل شبیه‌سازی‌شده، گزارش."""

import http.cookiejar
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import run_test as RT  # noqa: E402

UI_PORT = 18088
PANEL_PORT = 18090
FAILS = []


def check(name, cond, extra=""):
    print(("✔ " if cond else "✘ ") + name + ((" — " + str(extra)) if (extra and not cond) else ""))
    if not cond:
        FAILS.append(name)


class FakePanel(BaseHTTPRequestHandler):
    template = None

    def log_message(self, *a):
        pass

    def _j(self, obj, cookie=None):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        from urllib.parse import parse_qs
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        form = parse_qs(raw)
        path = self.path.rstrip("/")
        if path.endswith("/login"):
            self._j({"success": True, "msg": "ok"}, cookie="3x-ui=fake; Path=/")
        elif path.endswith("/panel/xray"):
            self._j({"success": True, "obj": {
                "xraySetting": FakePanel.template,
                "inboundTags": ["inbound-1"],
                "outboundTestUrl": "https://www.google.com/generate_204"}})
        elif path.endswith("/panel/xray/update"):
            txt = (form.get("xraySetting") or [""])[0]
            if txt:
                FakePanel.template = json.loads(txt)
            self._j({"success": True})
        elif path.endswith("/panel/xray/testOutbound"):
            self._j({"success": True, "msg": "", "obj": {"success": True, "delay": 123, "statusCode": 204}})
        else:
            self._j({"success": True})

    def do_GET(self):
        if self.path.endswith("/panel/api/server/status"):
            self._j({"success": True, "obj": {"xray": {"state": "running", "version": "26.2.6"}}})
        else:
            self._j({"success": True, "obj": {}})


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.base = f"http://127.0.0.1:{UI_PORT}"

    def req(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method)
        r.add_header("X-Requested-With", "xfui")
        if data is not None:
            r.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            r.add_header(k, v)
        try:
            with self.opener.open(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode() or "{}")
            except Exception:
                return e.code, {}


def wait_port(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=1)
            s.close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    RT.stop_xray()
    RT.prepare()
    cfg_path = os.path.join(RT.SB, "config.ini")
    with open(cfg_path, "a", encoding="utf-8") as f:
        f.write(f"""
[ui]
host = 127.0.0.1
port = {UI_PORT}
username = admin
password = test-secret
session_hours = 8
""")

    FakePanel.template = json.loads(json.dumps(RT.TEMPLATE))
    FakePanel.template["routing"]["rules"].append(
        {"type": "field", "inboundTag": ["in-1"], "outboundTag": "out-backup"})
    panel = ThreadingHTTPServer(("127.0.0.1", PANEL_PORT), FakePanel)
    threading.Thread(target=panel.serve_forever, daemon=True).start()

    env = dict(os.environ, XF_SANDBOX=RT.SB, XF_XRAY=RT.XRAY,
               XF_PROBE_PORT=str(RT.PROBE_PORT), XF_PROBE_PRIMARY_PORT=str(RT.PROBE_PRIMARY_PORT))
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "ui", "server.py"),
                             "--config", cfg_path],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        check("رابط کاربری بالا آمد", wait_port(UI_PORT), proc.poll())
        c = Client()

        code, _ = c.req("GET", "/api/status")
        check("دسترسی بدون ورود رد می‌شود", code == 401, code)

        code, _ = c.req("POST", "/api/login", {"username": "admin", "password": "bad"})
        check("رمز اشتباه رد می‌شود", code == 401, code)

        code, _ = c.req("POST", "/api/login", {"username": "admin", "password": "test-secret"})
        check("ورود درست", code == 200, code)

        code, st = c.req("GET", "/api/status")
        check("وضعیت خوانده شد", code == 200 and "pairs" in st, code)
        check("وضعیت اتصال در وضعیت هست", "connection" in st)

        code, cfg = c.req("GET", "/api/config")
        secs = [s["name"] for s in (cfg.get("sections") or [])]
        check("همه‌ی بخش‌های تنظیمات", all(x in secs for x in
              ["panel", "check", "failover", "logging", "state", "ui"]), secs)

        # تغییر یک مقدار و بررسی نوشته‌شدن در فایل
        values = {}
        for s in cfg["sections"]:
            values[s["name"]] = {f["key"]: f["value"] for f in s["fields"]}
        values["check"]["interval"] = "300"
        values["check"]["auto_failback"] = "false"
        code, r = c.req("POST", "/api/config", {"values": values})
        check("ذخیره‌ی تنظیمات", code == 200 and r.get("ok"), (code, r))
        txt = open(cfg_path, encoding="utf-8").read()
        check("مقدار تازه در فایل نوشته شد", "interval = 300" in txt and "auto_failback = false" in txt)

        # مقدار نامعتبر
        bad = json.loads(json.dumps(values))
        bad["check"]["interval"] = "0"
        code, r = c.req("POST", "/api/config", {"values": bad})
        check("مقدار نامعتبر رد می‌شود", code == 422, (code, r))

        # اتصال به پنل شبیه‌سازی‌شده
        code, r = c.req("POST", "/api/connect", {
            "url": f"http://127.0.0.1:{PANEL_PORT}", "base_path": "/",
            "username": "admin", "password": "panel-pass"})
        check("اتصال به پنل", code == 200 and r.get("ok"), (code, r))
        check("تگ‌های اوت‌باند برگشت", "out-primary" in (r.get("outbounds") or []), r.get("outbounds"))

        code, ob = c.req("GET", "/api/outbounds")
        check("فهرست اوت‌باندها", code == 200 and "out-backup" in (ob.get("tags") or []), ob)
        check("اوت‌باندها از خود پنل خوانده می‌شوند", ob.get("source") == "panel", ob.get("source"))
        check("همه‌ی قانون‌های مسیریابی برگشت", len(ob.get("rules") or []) >= 2, len(ob.get("rules") or []))

        code, r = c.req("POST", "/api/outbounds/parse",
                        {"link": "vless://11111111-1111-1111-1111-111111111111@1.2.3.4:8443"
                                 "?security=reality&type=tcp&pbk=KEY&sid=ab&sni=example.com#from-link"})
        check("تحلیل لینک vless", code == 200 and r.get("spec", {}).get("tag") == "from-link"
              and r.get("spec", {}).get("server") == "1.2.3.4"
              and r.get("outbound", {}).get("settings", {}).get("port") == 8443, (code, r))
        code, r = c.req("POST", "/api/outbounds/parse", {"link": "http://example.com"})
        check("لینک نامعتبر رد می‌شود", code == 422, code)

        spec = {"tag": "out-new", "protocol": "vless", "server": "9.9.9.9", "port": "443",
                "uuid": "11111111-1111-1111-1111-111111111111",
                "security": "none", "network": "tcp"}
        code, r = c.req("POST", "/api/outbounds/test", {"outbound": spec})
        check("آزمون اوت‌باند از داخل پنل", code == 200 and r.get("ok") and r.get("delay") == 123, (code, r))

        code, r = c.req("POST", "/api/outbounds/add", {"outbound": spec, "dry_run": True})
        check("پیش‌نمایش افزودن بدون تغییر", code == 200 and r.get("dry_run"), (code, r))

        code, r = c.req("POST", "/api/outbounds/add", {"outbound": spec})
        check("افزودن اوت‌باند به پنل", code == 200 and r.get("ok"), (code, r))
        code, ob2 = c.req("GET", "/api/outbounds")
        check("اوت‌باند تازه در پنل دیده می‌شود", "out-new" in (ob2.get("tags") or []), ob2.get("tags"))

        code, r = c.req("POST", "/api/outbounds/add", {"outbound": spec})
        check("تگ تکراری رد می‌شود", code == 409, (code, r))

        code, r = c.req("POST", "/api/outbounds/add", {"outbound": {"tag": "x", "protocol": "vless",
                        "server": "", "port": "443", "uuid": "u"}})
        check("مشخصات ناقص رد می‌شود", code == 422, (code, r))

        code, r = c.req("POST", "/api/outbounds",
                        {"primary": "out-primary", "backup": "out-backup", "mode": "remap"})
        check("ذخیره‌ی انتخاب اوت‌باند", code == 200 and r.get("ok"), (code, r))
        check("ذخیره پیام روشن برمی‌گرداند", bool(r.get("message")), r)
        rules = [x.get("outboundTag") for x in FakePanel.template["routing"]["rules"]]
        check("انتخاب اصلی روی پنل هم ست شد", "out-primary" in rules, rules)

        code, r = c.req("POST", "/api/action", {"action": "probe"})
        check("اقدام آزمایش مسیر", code == 200 and "output" in r, (code, r))

        code, r = c.req("GET", "/api/log?lines=50")
        check("خواندن گزارش", code == 200 and isinstance(r.get("lines"), list), code)

        # بدون هدر محافظ
        r2 = urllib.request.Request(f"http://127.0.0.1:{UI_PORT}/api/action",
                                    data=b'{"action":"probe"}', method="POST")
        r2.add_header("Content-Type", "application/json")
        try:
            c.opener.open(r2, timeout=10)
            check("درخواست بدون هدر رد می‌شود", False)
        except urllib.error.HTTPError as e:
            check("درخواست بدون هدر رد می‌شود", e.code == 403, e.code)

        code, _ = c.req("POST", "/api/logout", {})
        code2, _ = c.req("GET", "/api/status")
        check("خروج از حساب", code2 == 401, code2)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        panel.shutdown()
        out = ""
        try:
            out = proc.stdout.read()
        except Exception:
            pass
        if FAILS and out:
            print("--- خروجی سرور ---")
            print(out[-2000:])

    print()
    if FAILS:
        print(f"{len(FAILS)} آزمون شکست خورد: " + "، ".join(FAILS))
        return 1
    print("همه‌ی آزمون‌های رابط کاربری گذشتند ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
