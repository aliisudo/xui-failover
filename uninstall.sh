#!/bin/bash
# حذف نگهبان اوت‌باند
#   bash uninstall.sh          → سرویس/فرآیند و قانون‌های آزمایش حذف می‌شوند، تنظیمات می‌ماند
#   bash uninstall.sh --purge  → همه‌چیز حذف می‌شود (نسخه‌های پشتیبان دیتابیس می‌مانند)
set -euo pipefail

DEST="${XUI_FAILOVER_DEST:-/etc/xui-failover}"
UNIT="/etc/systemd/system/xui-failover.service"
UNIT_UI="/etc/systemd/system/xui-failover-ui.service"

[[ $EUID -eq 0 ]] || { echo "این اسکریپت باید با کاربر ریشه اجرا شود." >&2; exit 1; }

# ۱) سرویس systemd
if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]] && systemctl show-environment >/dev/null 2>&1; then
  systemctl stop xui-failover.service xui-failover-ui.service 2>/dev/null || true
  systemctl disable xui-failover.service xui-failover-ui.service 2>/dev/null || true
fi
rm -f "$UNIT" "$UNIT_UI"
command -v systemctl >/dev/null && systemctl daemon-reload 2>/dev/null || true

# ۲) فرآیندهای حالت مستقیم
for f in ui.pid engine.pid; do
  if [[ -f "$DEST/$f" ]]; then
    pid="$(cat "$DEST/$f" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      echo "فرآیند $f (شماره $pid) متوقف شد."
    fi
    rm -f "$DEST/$f"
  fi
done

# ۳) قانون‌ها و اینباندهای آزمایش (در حالت محلی)
if [[ -f "$DEST/xui_failover.py" && -f "$DEST/config.ini" ]]; then
  echo "حذف اینباندها و قانون‌های آزمایش..."
  python3 "$DEST/xui_failover.py" --config "$DEST/config.ini" --teardown || true
fi

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$DEST"
  echo "پوشه‌ی $DEST حذف شد."
  echo "نسخه‌های پشتیبان در /var/lib/xui-failover/backup باقی مانده‌اند (در صورت نیاز خودتان حذف کنید)."
else
  echo "سرویس و فرآیندها متوقف شدند؛ فایل تنظیمات و نسخه‌های پشتیبان باقی ماند."
fi
