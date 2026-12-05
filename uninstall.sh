#!/bin/bash
# حذف نگهبان اوت‌باند
# اجرا: bash uninstall.sh          → سرویس و قانون‌های آزمایش حذف می‌شوند، تنظیمات می‌ماند
#       bash uninstall.sh --purge  → همه‌چیز حذف می‌شود (نسخه‌های پشتیبان دیتابیس می‌مانند)
set -euo pipefail

DEST="/etc/xui-failover"
UNIT="/etc/systemd/system/xui-failover.service"
UNIT_UI="/etc/systemd/system/xui-failover-ui.service"

if [[ $EUID -ne 0 ]]; then
  echo "این اسکریپت باید با کاربر ریشه اجرا شود." >&2
  exit 1
fi

if command -v systemctl >/dev/null; then
  systemctl stop xui-failover.service xui-failover-ui.service 2>/dev/null || true
  systemctl disable xui-failover.service xui-failover-ui.service 2>/dev/null || true
fi
rm -f "$UNIT" "$UNIT_UI"
command -v systemctl >/dev/null && systemctl daemon-reload || true

if [[ -f "$DEST/xui_failover.py" && -f "$DEST/config.ini" ]]; then
  echo "حذف اینباندها و قانون‌های آزمایش..."
  python3 "$DEST/xui_failover.py" --config "$DEST/config.ini" --teardown || true
fi

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$DEST"
  echo "پوشه‌ی /etc/xui-failover حذف شد."
  echo "نسخه‌های پشتیبان در /var/lib/xui-failover/backup باقی مانده‌اند (در صورت نیاز خودتان حذف کنید)."
else
  echo "سرویس و قانون‌ها حذف شدند؛ فایل تنظیمات و نسخه‌های پشتیبان باقی ماند."
fi
