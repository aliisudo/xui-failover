#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""آزمون کامل حالت دور: نگهبان باید با ای‌پی‌آی، اوت‌باند را تست و قانون‌ها را روی پنل عوض کند."""

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import xui_failover as X  # noqa: E402

PANEL_PORT = 18190
FAILS = []


def check(name, cond, extra=""):
    print(("✔ " if cond else "✘ ") + name + ((" — " + str(extra)) if (extra and not cond) else ""))
    if not cond:
        FAILS.append(name)


class FakePanel(BaseHTTPRequestHandler):
    template = None
    up = True
    calls = {"update": 0, "test": 0, "restart": 0}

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
        form = parse_qs(self.rfile.read(n).decode() if n else "")
        path = self.path.rstrip("/")
        if path.endswith("/login"):
            self._j({"success": True, "msg": "ok"}, cookie="3x-ui=f; Path=/")
        elif path.endswith("/panel/xray"):
            self._j({"success": True, "obj": {"xraySetting": FakePanel.template,
                                              "inboundTags": [], "outboundTestUrl": ""}})
        elif path.endswith("/panel/xray/update"):
            txt = (form.get("xraySetting") or [""])[0]
            if txt:
                FakePanel.template = json.loads(txt)
            FakePanel.calls["update"] += 1
            self._j({"success": True, "msg": ""})
        elif path.endswith("/panel/xray/testOutbound"):
            FakePanel.calls["test"] += 1
            if FakePanel.up:
                self._j({"success": True, "msg": "",
                         "obj": {"success": True, "delay": 42, "statusCode": 204}})
            else:
                self._j({"success": True, "msg": "",
                         "obj": {"success": False, "delay": 0,
                                 "error": "Request failed: context deadline exceeded"}})
        elif path.endswith("/restartXrayService"):
            FakePanel.calls["restart"] += 1
            self._j({"success": True, "msg": ""})
        else:
            self._j({"success": True, "msg": ""})

    def do_GET(self):
        self._j({"success": True, "obj": {}})


TEMPLATE = {
    "log": {"loglevel": "warning"},
    "inbounds": [],
    "outbounds": [
        {"tag": "out-a", "protocol": "vless",
         "settings": {"address": "1.1.1.1", "port": 443, "id": "u", "encryption": "none"}},
        {"tag": "out-b", "protocol": "vless",
         "settings": {"address": "2.2.2.2", "port": 443, "id": "u", "encryption": "none"}},
        {"tag": "out-third", "protocol": "vless",
         "settings": {"address": "3.3.3.3", "port": 443, "id": "u", "encryption": "none"}},
        {"tag": "direct", "protocol": "freedom", "settings": {}},
    ],
    "routing": {"rules": [
        {"type": "field", "inboundTag": ["in-1"], "outboundTag": "out-a"},
        {"type": "field", "inboundTag": ["in-3"], "outboundTag": "out-third"},
        {"type": "field", "inboundTag": ["in-9"], "outboundTag": "direct"},
    ]},
}


def main():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="xf-remote-")
    FakePanel.template = json.loads(json.dumps(TEMPLATE))
    srv = ThreadingHTTPServer(("127.0.0.1", PANEL_PORT), FakePanel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg_path = os.path.join(tmp, "config.ini")
    X.atomic_write(cfg_path, f"""
[panel]
mode = panel
url = http://127.0.0.1:{PANEL_PORT}
base_path = /
username = admin
password = x
save_mode = api
timeout = 5
xray_bin = /usr/local/x-ui/bin/xray-linux-amd64

[check]
interval = 1
fail_after_seconds = 2
recover_threshold = 1
auto_failback = true

[failover]
primary = out-a
backup = out-b
switch_mode = remap

[state]
dir = {tmp}/state

[logging]
file = {tmp}/log.txt
level = info
""", 0o600)

    eng = X.RemoteEngine(X.Cfg(cfg_path))
    print("شروع: active =", eng.active())

    # ۱) قطع کردن اوت‌باند اصلی
    FakePanel.up = False
    t0 = time.time()
    switched = False
    while time.time() - t0 < 12:
        eng.run_once()
        if eng.active() == "backup":
            switched = True
            break
        time.sleep(0.5)
    dt = time.time() - t0
    check("سوییچ به زاپاس پس از قطعی", switched, f"{dt:.1f}s")
    rules = [r.get("outboundTag") for r in FakePanel.template["routing"]["rules"]]
    check("قانون اصلی در پنل به زاپاس تغییر کرد", rules[0] == "out-b", rules)
    check("قانون کانفیگ تازه هم به زاپاس رفت", rules[1] == "out-b", rules)
    check("قانون direct دست‌نخورده ماند", rules[2] == "direct", rules)
    check("قانون در زمان درست سوییچ شد (۲ ثانیه ±)", 1.5 <= dt <= 6, f"{dt:.1f}s")

    # ۲) برگرداندن اوت‌باند اصلی
    FakePanel.up = True
    t0 = time.time()
    back = False
    while time.time() - t0 < 12:
        eng.run_once()
        if eng.active() == "primary":
            back = True
            break
        time.sleep(0.5)
    dt2 = time.time() - t0
    check("برگشت به اصلی پس از سالم شدن", back, f"{dt2:.1f}s")
    rules = [r.get("outboundTag") for r in FakePanel.template["routing"]["rules"]]
    check("قانون به اصلی برگشت", rules[0] == "out-a", rules)
    check("کانفیگ تازه هم به اصلی برگشت", rules[1] == "out-a", rules)
    check("پنل ری‌استارت شد", FakePanel.calls["restart"] >= 2, FakePanel.calls)

    # ۳) پایداری: قطعی کوتاه نباید سوییچ کند
    FakePanel.up = False
    eng.state.update({"fail": 0, "fail_since": None, "fail_since_ts": 0})
    for _ in range(2):
        eng.run_once()
        time.sleep(0.3)
    FakePanel.up = True
    eng.run_once()
    check("قطعی کوتاه سوییچ نکرد", eng.active() == "primary", eng.active())

    srv.shutdown()
    print()
    if FAILS:
        print(f"{len(FAILS)} آزمون شکست خورد: " + "، ".join(FAILS))
        return 1
    print("همه‌ی آزمون‌های حالت دور گذشتند ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
