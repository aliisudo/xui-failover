#!/bin/bash
# نصب نگهبان اوت‌باند پنل ایکس‌یو‌آی + رابط کاربری
# اجرا: bash install.sh
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="/etc/xui-failover"
UNIT_ENGINE="/etc/systemd/system/xui-failover.service"
UNIT_UI="/etc/systemd/system/xui-failover-ui.service"

if [[ $EUID -ne 0 ]]; then
  echo "این اسکریپت باید با کاربر ریشه اجرا شود." >&2
  exit 1
fi

command -v python3 >/dev/null || { echo "پایتون ۳ نصب نیست." >&2; exit 1; }
python3 - <<'PY' >/dev/null || { echo "نسخه‌ی پایتون باید ۳.۹ یا بالاتر باشد." >&2; exit 1; }
import sys; assert sys.version_info >= (3, 9)
PY

mkdir -p "$DEST" "$DEST/backup" "$DEST/ui/static"
chmod 700 "$DEST"

install -m 750 "$SRC/xui_failover.py" "$DEST/xui_failover.py"
install -m 755 "$SRC/ui/server.py" "$DEST/ui/server.py"
install -m 644 "$SRC/ui/static/index.html" "$DEST/ui/static/index.html"
install -m 644 "$SRC/ui/static/style.css" "$DEST/ui/static/style.css"
install -m 644 "$SRC/ui/static/app.js" "$DEST/ui/static/app.js"
install -m 644 "$SRC/README.md" "$DEST/README.md"

if [[ -f "$DEST/config.ini" ]]; then
  echo "فایل تنظیمات موجود دست‌نخورده ماند: $DEST/config.ini"
  install -m 600 "$SRC/config.ini.example" "$DEST/config.ini.example"
else
  install -m 600 "$SRC/config.ini.example" "$DEST/config.ini"
  chmod 600 "$DEST/config.ini"
  echo "فایل تنظیمات ساخته شد: $DEST/config.ini"
fi

# اگر رمز رابط کاربری خالی است، یک رمز یک‌باره بساز
UI_PASS="$(python3 - "$DEST/config.ini" <<'PY'
import re, secrets, sys
p = sys.argv[1]
t = open(p, encoding="utf-8").read()
i = t.find("[ui]")
if i < 0:
    sys.exit(0)
j = t.find("\n[", i + 1)
j = len(t) if j < 0 else j
block = t[i:j]
m = re.search(r"(?m)^password[ \t]*=[ \t]*(.*)$", block)
if m and not m.group(1).strip():
    pwd = secrets.token_urlsafe(9)
    block = block[:m.start(1)] + pwd + block[m.end(1):]
    t = t[:i] + block + t[j:]
    with open(p, "w", encoding="utf-8") as f:
        f.write(t)
    print(pwd)
PY
)"

read_cfg() {
  python3 - "$DEST/config.ini" "$1" <<'PY'
import re, sys
t = open(sys.argv[1], encoding="utf-8").read()
i = t.find("[ui]")
sec = t[i:] if i >= 0 else ""
m = re.search(r"(?m)^" + re.escape(sys.argv[2]) + r"[ \t]*=[ \t]*(\S+)", sec)
print(m.group(1) if m else "")
PY
}

UI_HOST="$(read_cfg host)"; UI_HOST="${UI_HOST:-127.0.0.1}"
UI_PORT="$(read_cfg port)"; UI_PORT="${UI_PORT:-8088}"

if [[ -d /etc/systemd/system ]] && command -v systemctl >/dev/null; then
  install -m 644 "$SRC/systemd/xui-failover.service" "$UNIT_ENGINE"
  install -m 644 "$SRC/systemd/xui-failover-ui.service" "$UNIT_UI"
  systemctl daemon-reload
  systemctl enable xui-failover.service xui-failover-ui.service
  echo "سرویس‌ها نصب و فعال شدند."
else
  echo "سیستم‌د پیدا نشد. برای اجرای پیوسته از crontab استفاده کنید:"
  echo "  */10 * * * * /usr/bin/python3 $DEST/xui_failover.py --config $DEST/config.ini --once"
  echo "  و رابط:  /usr/bin/python3 $DEST/ui/server.py --config $DEST/config.ini"
fi

echo
echo "=================================================="
echo "  آدرس رابط کاربری:  http://${UI_HOST}:${UI_PORT}/"
echo "  نام کاربری: admin"
if [[ -n "$UI_PASS" ]]; then
  echo "  رمز یک‌باره:  $UI_PASS"
  echo "  (این رمز را از داخل رابط عوض کنید)"
else
  echo "  رمز: همان رمزی که در [ui] تنظیم کرده‌اید"
fi
if [[ "$UI_HOST" == "127.0.0.1" ]]; then
  echo
  echo "  برای دسترسی از رایانه‌ی خودتان:"
  echo "    ssh -L ${UI_PORT}:127.0.0.1:${UI_PORT} root@<server>"
  echo "    سپس در مرورگر: http://127.0.0.1:${UI_PORT}/"
fi
echo "=================================================="
echo
echo "قدم‌های بعدی:"
echo "  1) ساختار را نصب کنید:  python3 $DEST/xui_failover.py --config $DEST/config.ini --setup"
echo "  2) سرویس‌ها را روشن کنید:  systemctl restart xui-failover xui-failover-ui"
