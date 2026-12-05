#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
آزمون کامل و بدون خطر روی یک نسخه‌ی کپی از دیتابیس و یک ایکس‌ری آزمایشی.
هیچ‌چیز روی پنل واقعی تغییر نمی‌کند.

اجرا:  python3 tests/run_test.py
"""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SB = os.path.join(ROOT, ".sandbox")
PY = sys.executable
XRAY = "/usr/local/x-ui/bin/xray-linux-amd64"
PROBE_PORT = 21808
PROBE_PRIMARY_PORT = 21809


def log(msg):
    print(f"[آزمون] {msg}", flush=True)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def free_ports_available():
    for p in (PROBE_PORT, PROBE_PRIMARY_PORT):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
        except OSError:
            return False
        finally:
            s.close()
    return True


TEMPLATE = {
    "log": {"loglevel": "warning"},
    "dns": None,
    "routing": {
        "domainStrategy": "AsIs",
        "rules": [
            {"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
            {"type": "field", "outboundTag": "blocked", "ip": ["geoip:private"]},
        ],
    },
    "inbounds": [],
    "outbounds": [
        {"tag": "out-primary", "protocol": "freedom",
         "settings": {"domainStrategy": "AsIs"}},
        {"tag": "out-backup", "protocol": "freedom",
         "settings": {"domainStrategy": "AsIs"}},
        {"tag": "blocked", "protocol": "blackhole", "settings": {}},
    ],
    "policy": {"levels": {"0": {"statsUserDownlink": True, "statsUserUplink": True}}},
    "stats": {},
    "api": {"tag": "api", "services": ["HandlerService", "LoggerService", "StatsService"]},
}


def prepare():
    shutil.rmtree(SB, ignore_errors=True)
    os.makedirs(SB, exist_ok=True)
    db = os.path.join(SB, "x-ui.db")
    con = sqlite3.connect("/etc/x-ui/x-ui.db")
    con.backup(sqlite3.connect(db))
    con.close()
    c = sqlite3.connect(db)
    c.execute("DELETE FROM client_traffics")
    c.execute("DELETE FROM inbounds")
    c.execute("INSERT INTO settings (key, value) VALUES ('xrayTemplateConfig', ?)",
              (json.dumps(TEMPLATE, ensure_ascii=False, indent=2),))
    c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('webBasePath', '/')")
    c.commit()
    c.close()

    # جایگزین شبیه‌سازی‌شده‌ی «راه‌اندازی مجدد پنل»: قالب و اینباندها را به
    # config.json تبدیل می‌کند و یک ایکس‌ری آزمایشی بالا می‌آورد.
    restart = r'''
import json, os, signal, socket, sqlite3, subprocess, sys, time
SB = os.environ["XF_SANDBOX"]
db = os.path.join(SB, "x-ui.db")
con = sqlite3.connect(db)
tpl = json.loads(con.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0])
inbounds = []
for r in con.execute("select listen,port,protocol,settings,stream_settings,tag,sniffing from inbounds"):
    inbounds.append({"listen": r[0], "port": r[1], "protocol": r[2],
                     "settings": json.loads(r[3]), "streamSettings": json.loads(r[4]),
                     "tag": r[5], "sniffing": json.loads(r[6])})
con.close()
tpl["inbounds"] = inbounds
with open(os.path.join(SB, "config.json"), "w") as f:
    json.dump(tpl, f)
pidf = os.path.join(SB, "xray.pid")
if os.path.exists(pidf):
    try:
        os.kill(int(open(pidf).read()), signal.SIGTERM)
        time.sleep(0.4)
    except Exception:
        pass
p = subprocess.Popen([os.environ["XF_XRAY"], "-config", os.path.join(SB, "config.json")],
                     stdout=open(os.path.join(SB, "xray.log"), "w"), stderr=subprocess.STDOUT)
open(pidf, "w").write(str(p.pid))
for _ in range(60):
    time.sleep(0.2)
    try:
        s = socket.create_connection(("127.0.0.1", int(os.environ["XF_PROBE_PORT"])), timeout=1)
        s.close()
        break
    except OSError:
        pass
'''
    write(os.path.join(SB, "restart.py"), restart)

    cfg = f"""
[panel]
url = http://127.0.0.1:1
base_path = /
username = admin
password =
timeout = 3
save_mode = db
db_path = {SB}/x-ui.db
xray_config = {SB}/config.json
xray_bin = {XRAY}
restart_cmd = {PY} {SB}/restart.py
restart_wait = 15

[check]
interval = 600
timeout = 6
retries = 1
retry_gap = 1
fail_threshold = 1
fail_retry_delay = 1
recover_threshold = 1
auto_failback = true
test_host = www.gstatic.com
test_port = 443
http_verify = true
probe_inbound = failover-probe
probe_primary_inbound = failover-probe-primary
probe_port = {PROBE_PORT}
probe_primary_port = {PROBE_PRIMARY_PORT}
detect = socks

[failover]
primary = out-primary
backup = out-backup
map =
switch_mode = remap
alarm_on_both_down = true

[logging]
file = {SB}/failover.log
level = info

[state]
dir = {SB}/state
"""
    write(os.path.join(SB, "config.ini"), cfg, 0o600)


def run(*args, expect=0):
    env = dict(os.environ, XF_SANDBOX=SB, XF_XRAY=XRAY,
               XF_PROBE_PORT=str(PROBE_PORT), XF_PROBE_PRIMARY_PORT=str(PROBE_PRIMARY_PORT))
    r = subprocess.run([PY, os.path.join(ROOT, "xui_failover.py"),
                        "--config", os.path.join(SB, "config.ini"), *args],
                       capture_output=True, text=True, env=env, timeout=180)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != expect:
        print(out)
        raise SystemExit(f"فرمان {args} کد {r.returncode} داد، انتظار {expect}")
    return out


def db_template():
    c = sqlite3.connect(os.path.join(SB, "x-ui.db"))
    v = c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0]
    c.close()
    return json.loads(v)


def set_primary_broken(broken=True):
    c = sqlite3.connect(os.path.join(SB, "x-ui.db"))
    tpl = json.loads(c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0])
    for ob in tpl["outbounds"]:
        if ob["tag"] == "out-primary":
            if broken:
                ob.clear()
                ob.update({"tag": "out-primary", "protocol": "blackhole", "settings": {}})
            else:
                ob.clear()
                ob.update({"tag": "out-primary", "protocol": "freedom",
                           "settings": {"domainStrategy": "AsIs"}})
    c.execute("update settings set value=? where key='xrayTemplateConfig'",
              (json.dumps(tpl, ensure_ascii=False),))
    c.commit()
    c.close()


def probe_target(tag):
    tpl = db_template()
    for r in tpl["routing"]["rules"]:
        if "failover-probe" in (r.get("inboundTag") or []):
            return r.get("outboundTag")
    return None


def restart_sandbox_xray():
    env = dict(os.environ, XF_SANDBOX=SB, XF_XRAY=XRAY,
               XF_PROBE_PORT=str(PROBE_PORT), XF_PROBE_PRIMARY_PORT=str(PROBE_PRIMARY_PORT))
    subprocess.run([PY, os.path.join(SB, "restart.py")], env=env, timeout=60, check=False)
    time.sleep(0.5)


def stop_xray():
    pidf = os.path.join(SB, "xray.pid")
    if os.path.exists(pidf):
        try:
            os.kill(int(open(pidf).read()), 15)
        except Exception:
            pass


def main():
    if not free_ports_available():
        raise SystemExit(f"درگاه‌های {PROBE_PORT}/{PROBE_PRIMARY_PORT} آزاد نیستند")
    prepare()
    try:
        log("۱) نصب اولیه (--setup)")
        out = run("--setup")
        assert probe_target("x") == "out-primary", "قانون آزمایش باید به اصلی اشاره کند"
        assert os.path.exists(os.path.join(SB, "config.json"))

        log("۲) بررسی سالم (--once)")
        out = run("--once")
        assert "سالم" in out or "۲۰۴" in out or "204" in out, out[-500:]
        assert probe_target("x") == "out-primary"

        log("۳) قطع اوت‌باند اصلی")
        set_primary_broken(True)
        restart_sandbox_xray()
        run("--once")
        tpl = db_template()
        assert probe_target("x") == "out-backup", "باید به زاپاس سوییچ می‌کرد"
        log("   → سوییچ به زاپاس انجام شد")

        log("۴) سالم شدن اصلی و برگشت خودکار")
        set_primary_broken(False)
        restart_sandbox_xray()
        run("--once")
        assert probe_target("x") == "out-primary", "باید به اصلی برمی‌گشت"
        log("   → برگشت به اصلی انجام شد")

        log("۵) وضعیت (--status)")
        out = run("--status")
        assert "primary" in out

        log("۶) قطع هر دو مسیر (هشدار)")
        set_primary_broken(True)
        restart_sandbox_xray()
        run("--force", "backup")
        c = sqlite3.connect(os.path.join(SB, "x-ui.db"))
        tpl = json.loads(c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0])
        for ob in tpl["outbounds"]:
            if ob["tag"] == "out-backup":
                ob.clear()
                ob.update({"tag": "out-backup", "protocol": "blackhole", "settings": {}})
        c.execute("update settings set value=? where key='xrayTemplateConfig'",
                  (json.dumps(tpl, ensure_ascii=False),))
        c.commit()
        c.close()
        restart_sandbox_xray()
        out = run("--once")
        assert "هشدار" in out or "بحرانی" in out, out[-800:]

        log("همه‌ی آزمون‌ها با موفقیت گذشتند ✔")
        return 0
    finally:
        stop_xray()


if __name__ == "__main__":
    sys.exit(main())
