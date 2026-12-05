#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""آزمون حالت «body» (عوض‌کردن بدنه‌ی اوت‌باند با حفظ تگ و قانون‌ها)."""

import json
import os
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import run_test as RT  # noqa: E402

PY = sys.executable


def env():
    return dict(os.environ, XF_SANDBOX=RT.SB, XF_XRAY=RT.XRAY,
                XF_PROBE_PORT=str(RT.PROBE_PORT), XF_PROBE_PRIMARY_PORT=str(RT.PROBE_PRIMARY_PORT))


def run(*args, expect=0):
    r = subprocess.run([PY, os.path.join(ROOT, "xui_failover.py"),
                        "--config", os.path.join(RT.SB, "config.ini"), *args],
                       capture_output=True, text=True, env=env(), timeout=240)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != expect:
        print(out)
        raise SystemExit(f"{args} → کد {r.returncode} (انتظار {expect})")
    return out


def db_get():
    c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
    t = json.loads(c.execute("select value from settings where key='xrayTemplateConfig'").fetchone()[0])
    c.close()
    return t


def db_set(t):
    c = sqlite3.connect(os.path.join(RT.SB, "x-ui.db"))
    c.execute("update settings set value=? where key='xrayTemplateConfig'", (json.dumps(t, ensure_ascii=False),))
    c.commit()
    c.close()


def main():
    RT.stop_xray()
    RT.prepare()
    cfg_path = os.path.join(RT.SB, "config.ini")
    txt = open(cfg_path, encoding="utf-8").read().replace("switch_mode = remap", "switch_mode = body")
    open(cfg_path, "w", encoding="utf-8").write(txt)

    try:
        run("--setup")
        run("--once")
        assert db_get()["outbounds"][0]["protocol"] == "freedom", "قبل از سوییچ باید اصلی باشد"

        print("[آزمون] قطع اصلی → سوییچ به زاپاس (حالت body)")
        t = db_get()
        for ob in t["outbounds"]:
            if ob["tag"] == "out-primary":
                ob.clear()
                ob.update({"tag": "out-primary", "protocol": "vless",
                           "settings": {"vnext": [{"address": "10.255.255.1", "port": 443,
                                                   "users": [{"id": "x", "encryption": "none"}]}]}})
        db_set(t)
        RT.restart_sandbox_xray()
        run("--once")
        t = db_get()
        tags = [ob["tag"] for ob in t["outbounds"]]
        assert "out-primary__failover_orig" in tags, tags
        assert t["outbounds"][0]["protocol"] == "freedom", t["outbounds"][0]
        out = run("--status")
        assert "backup" in out

        print("[آزمون] سالم شدن اصلی (کپی) → برگشت")
        t = db_get()
        for ob in t["outbounds"]:
            if ob["tag"] == "out-primary__failover_orig":
                ob.clear()
                ob.update({"tag": "out-primary__failover_orig", "protocol": "freedom",
                           "settings": {"domainStrategy": "AsIs"}})
        db_set(t)
        RT.restart_sandbox_xray()
        run("--once")
        t = db_get()
        tags = [ob["tag"] for ob in t["outbounds"]]
        assert "out-primary__failover_orig" not in tags, tags
        assert t["outbounds"][0]["protocol"] == "vless", t["outbounds"][0]
        run("--teardown")
        print("آزمون حالت body گذشت ✔")
        return 0
    finally:
        RT.stop_xray()


if __name__ == "__main__":
    sys.exit(main())
