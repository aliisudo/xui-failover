#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""آزمون‌های واحد برای بخش‌های حساس کد (بدون تماس با پنل واقعی)."""

import json
import os
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import xui_failover as X  # noqa: E402

FAILS = []


def check(name, cond, extra=""):
    print(("✔ " if cond else "✘ ") + name + ((" — " + str(extra)) if (extra and not cond) else ""))
    if not cond:
        FAILS.append(name)


def mkcfg(tmpdir, text):
    p = os.path.join(tmpdir, "c.ini")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return X.Cfg(p)


BASE = """
[panel]
db_path = /tmp/x.db
[check]
probe_inbound = probe-a
probe_primary_inbound = probe-b
[failover]
primary = out-1
backup = out-1-backup
{extra}
"""


def main():
    tmp = os.path.join(ROOT, ".unit-tmp")
    os.makedirs(tmp, exist_ok=True)

    # ۱) خواندن جفت‌ها
    c = mkcfg(tmp, BASE.format(extra=""))
    check("جفت پیش‌فرض primary/backup", c.pairs() == [("out-1", "out-1-backup")], c.pairs())

    c2 = mkcfg(tmp, BASE.format(extra="map = out-a:out-a2, out-b:out-b2"))
    check("چند جفت از map", c2.pairs() == [("out-a", "out-a2"), ("out-b", "out-b2")], c2.pairs())

    try:
        c3 = mkcfg(tmp, BASE.format(extra="map = bad"))
        c3.pairs()
        check("map بد خطا می‌دهد", False)
    except ValueError:
        check("map بد خطا می‌دهد", True)

    # ۲) remap هم‌زمان (زنجیره‌ای)
    cfg = mkcfg(tmp, BASE.format(extra="map = a:b, b:c"))
    tpl = {"routing": {"rules": [
        {"type": "field", "inboundTag": ["probe-a"], "outboundTag": "a"},
        {"type": "field", "inboundTag": ["probe-b"], "outboundTag": "a"},
        {"type": "field", "inboundTag": ["user-x"], "outboundTag": "a"},
        {"type": "field", "inboundTag": ["user-y"], "outboundTag": "b"},
        {"type": "field", "outboundTag": "blocked", "ip": ["geoip:private"]},
    ]}, "outbounds": [{"tag": "a"}, {"tag": "b"}, {"tag": "c"}]}
    n = X.remap(tpl, cfg.pairs(), cfg)
    rules = tpl["routing"]["rules"]
    check("remap همه‌ی قانون‌های a و b", n == 3, n)
    check("قانون آزمایش اصلی دست‌نخورده", rules[1]["outboundTag"] == "a", rules[1])
    check("قانون کاربر a → b", rules[2]["outboundTag"] == "b")
    check("قانون کاربر b → c", rules[3]["outboundTag"] == "c")
    check("قانون آزمایش فعال a → b", rules[0]["outboundTag"] == "b")
    check("قانون مسدود دست‌نخورده", rules[4]["outboundTag"] == "blocked")

    # ۳) شناسایی حالت
    check("حالت زاپاس تشخیص داده می‌شود", X.detect_active(tpl, cfg) == "backup")
    tpl2 = {"routing": {"rules": [{"inboundTag": ["probe-a"], "outboundTag": "a"}]}}
    check("حالت اصلی تشخیص داده می‌شود", X.detect_active(tpl2, cfg) == "primary")

    # ۴) جای‌گذاری قانون‌ها در بالای فهرست و بدون تکرار
    tpl3 = {"routing": {"rules": [{"type": "field", "outboundTag": "blocked"}]}}
    ch = X.ensure_probe_rules(tpl3, cfg)
    check("قانون‌ها اضافه شدند", ch and X.rules_ready(tpl3, cfg))
    before = json.dumps(tpl3)
    X.ensure_probe_rules(tpl3, cfg)
    check("اجرای دوباره تغییری نمی‌دهد", json.dumps(tpl3) == before)

    tpl4 = {"routing": {"rules": [
        {"type": "field", "outboundTag": "blocked"},
        {"inboundTag": ["probe-b"], "outboundTag": "a"},
        {"inboundTag": ["probe-a"], "outboundTag": "b"},
    ]}}
    X.ensure_probe_rules(tpl4, cfg)
    check("قانون جابه‌جا شده به بالای فهرست می‌رود", X.rules_ready(tpl4, cfg))

    # ۵) عوض‌کردن بدنه و بازگرداندن
    tpl5 = {"outbounds": [
        {"tag": "a", "protocol": "vless", "settings": {"vnext": [{"address": "1.1.1.1", "port": 443}]}},
        {"tag": "b", "protocol": "trojan", "settings": {"servers": [{"address": "2.2.2.2", "port": 8443}]}},
    ]}
    saved = X.body_swap(tpl5, ("a", "b"))
    check("بدنه عوض شد", saved and tpl5["outbounds"][0]["protocol"] == "trojan")
    check("تگ اصلی حفظ شد", tpl5["outbounds"][0]["tag"] == "a")
    check("بازگرداندن بدنه", X.restore_body(tpl5, "a", saved) and tpl5["outbounds"][0]["protocol"] == "vless")

    # ۶) استخراج نشانی سرور
    ep = X.outbound_endpoint({"settings": {"vnext": [{"address": "a.example.com", "port": 443}]}})
    check("نشانی vless", ep == ("a.example.com", 443), ep)
    ep = X.outbound_endpoint({"settings": {"servers": [{"address": "t.example.com", "port": 8443}]}})
    check("نشانی trojan", ep == ("t.example.com", 8443), ep)

    # ۷) خشک‌کردن (dry-run) و حذف (teardown) روی بسته‌ی آزمایشی
    import run_test as RT
    RT.stop_xray()
    RT.prepare()
    try:
        c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
        t0 = c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0]
        c.close()

        env = dict(os.environ, XF_SANDBOX=RT.SB, XF_XRAY=RT.XRAY,
                   XF_PROBE_PORT=str(RT.PROBE_PORT), XF_PROBE_PRIMARY_PORT=str(RT.PROBE_PRIMARY_PORT))
        subprocess.run([sys.executable, os.path.join(ROOT, "xui_failover.py"),
                        "--config", os.path.join(RT.SB, "config.ini"), "--setup"],
                       env=env, check=True, capture_output=True, timeout=180)
        c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
        t1 = c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0]
        c.close()

        pid0 = open(os.path.join(RT.SB, "xray.pid")).read().strip()
        r = subprocess.run([sys.executable, os.path.join(ROOT, "xui_failover.py"),
                            "--config", os.path.join(RT.SB, "config.ini"), "--dry-run", "--force", "backup"],
                           env=env, capture_output=True, text=True, timeout=120)
        c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
        t2 = c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0]
        c.close()
        pid1 = open(os.path.join(RT.SB, "xray.pid")).read().strip()
        check("حالت آزمایشی دیتابیس را تغییر نمی‌دهد", t1 == t2)
        check("حالت آزمایشی سرویس را راه‌اندازی مجدد نمی‌کند", pid0 == pid1)

        subprocess.run([sys.executable, os.path.join(ROOT, "xui_failover.py"),
                        "--config", os.path.join(RT.SB, "config.ini"), "--teardown"],
                       env=env, check=True, capture_output=True, timeout=180)
        c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
        rows = c.execute("select count(*) from inbounds where tag like 'failover-probe%'").fetchone()[0]
        tpl = json.loads(c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0])
        c.close()
        check("حذف اینباندهای آزمایش", rows == 0, rows)
        check("حذف قانون‌های آزمایش",
              not any("failover-probe" in (r.get("inboundTag") or []) for r in tpl["routing"]["rules"]))

        c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
        c.execute("delete from settings where key='xrayTemplateConfig'")
        c.commit()
        c.close()
        r = subprocess.run([sys.executable, os.path.join(ROOT, "xui_failover.py"),
                            "--config", os.path.join(RT.SB, "config.ini"), "--once"],
                           env=env, capture_output=True, text=True, timeout=120)
        check("نبود قالب با کد ۲ گزارش می‌شود", r.returncode == 2, r.returncode)
    finally:
        RT.stop_xray()


    # ۹) تحلیل لینک‌های اشتراک
    import base64 as _b64
    sp = X.parse_share_link("vless://11111111-1111-1111-1111-111111111111@a.example:443"
                            "?security=reality&pbk=PK&sid=ab&sni=s.example&type=grpc"
                            "&serviceName=svc#tag1")
    check("لینک vless/reality", sp["protocol"] == "vless" and sp["security"] == "reality"
          and sp["public_key"] == "PK" and sp["service_name"] == "svc" and sp["tag"] == "tag1", sp)

    sp = X.parse_share_link("trojan://pass123@t.example:8443?security=tls&sni=t.example&type=ws&path=%2Fws#t2")
    check("لینک trojan", sp["protocol"] == "trojan" and sp["password"] == "pass123"
          and sp["network"] == "ws" and sp["path"] == "/ws", sp)

    ss_ui = _b64.urlsafe_b64encode(b"aes-256-gcm:secret").decode().rstrip("=")
    sp = X.parse_share_link(f"ss://{ss_ui}@s.example:8388#ss1")
    check("لینک shadowsocks", sp["protocol"] == "shadowsocks" and sp["method"] == "aes-256-gcm"
          and sp["password"] == "secret" and sp["server"] == "s.example", sp)

    vm = {"v": "2", "ps": "vm1", "add": "v.example", "port": "443", "id": "u1",
          "net": "ws", "path": "/p", "tls": "tls", "sni": "v.example"}
    vm_ui = _b64.urlsafe_b64encode(json.dumps(vm).encode()).decode().rstrip("=")
    sp = X.parse_share_link("vmess://" + vm_ui)
    check("لینک vmess", sp["protocol"] == "vmess" and sp["server"] == "v.example"
          and sp["tag"] == "vm1" and sp["security"] == "tls", sp)

    try:
        X.parse_share_link("http://example.com/x")
        check("لینک ناشناخته خطا می‌دهد", False)
    except ValueError:
        check("لینک ناشناخته خطا می‌دهد", True)
    print()
    if FAILS:
        print(f"{len(FAILS)} آزمون شکست خورد: " + "، ".join(FAILS))
        return 1
    print("همه‌ی آزمون‌های واحد گذشتند ✔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
