#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════
#   نگهبان اوت‌باند — به‌روزرسانی بدون نصب مجدد
#   کدها را از مخزن می‌گیرد؛ config.ini و وضعیت دست‌نخورده می‌مانند.
#   اجرا:  bash update.sh          (پرسش ندارد)
#          bash update.sh --yes
# ═══════════════════════════════════════════════════════════════
set -euo pipefail

DEST="${XUI_FAILOVER_DEST:-/etc/xui-failover}"
REPO="${XF_REPO:-aliisudo/xui-failover}"
BRANCH="${XF_BRANCH:-main}"

if [[ -t 1 ]]; then
  B=$'\e[1m'; DIM=$'\e[2m'; R=$'\e[0m'; GRN=$'\e[32m'; RED=$'\e[31m'; CYA=$'\e[36m'
else B=""; DIM=""; R=""; GRN=""; RED=""; CYA=""; fi
ok()   { printf '  %s✔%s %s\n' "$GRN" "$R" "$1"; }
bad()  { printf '  %s✘%s %s\n' "$RED" "$R" "$1"; }
info() { printf '  %s•%s %s\n' "$DIM" "$R" "$1"; }
die()  { bad "$1"; exit 1; }

[[ $EUID -eq 0 ]] || die "باید با کاربر ریشه اجرا شود"
[[ -f "$DEST/config.ini" ]] || die "نصب پیدا نشد در $DEST (اول install.sh را اجرا کنید)"
PY_BIN="$(command -v python3 || true)"
[[ -n "$PY_BIN" ]] || die "پایتون ۳ نصب نیست"

printf '\n%sبه‌روزرسانی نگهبان اوت‌باند%s  ·  %s\n\n' "$B$CYA" "$R" "$DEST"

# ── دریافت نسخه‌ی تازه ──
TMP="$(mktemp -d /tmp/xf-update.XXXXXX)"
TGZ="$TMP/repo.tar.gz"
if [[ -n "${XF_TARBALL_URL:-}" ]]; then
  curl -fsSL --retry 2 -o "$TGZ" "$XF_TARBALL_URL" || die "دریافت آرشیو ناموفق بود"
else
  curl -fsSL --retry 2 -o "$TGZ" "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" \
    || die "دریافت نسخه‌ی تازه ناموفق بود (اینترنت سرور را چک کنید)"
fi
tar -xzf "$TGZ" -C "$TMP" || die "باز کردن آرشیو ناموفق بود"
SRC=""
for d in "$TMP"/*/; do [[ -f "${d}install.sh" ]] && { SRC="${d%/}"; break; }; done
[[ -n "$SRC" ]] || die "ساختار آرشیو نامعتبر است"
V_NEW="$(grep -m1 '^VERSION=' "$SRC/install.sh" 2>/dev/null | cut -d'"' -f2 || echo "?")"

# ── پشتیبان ──
STAMP="$(date +%Y%m%d-%H%M%S)"
BAK="$DEST/backup/update-$STAMP"
mkdir -p "$BAK/ui/static"
cp -a "$DEST/xui_failover.py" "$BAK/" 2>/dev/null || true
cp -a "$DEST/ui/server.py" "$BAK/ui/" 2>/dev/null || true
cp -a "$DEST/ui/static/." "$BAK/ui/static/" 2>/dev/null || true
ok "پشتیبان: $BAK"

# ── کپی فایل‌های تازه ──
install -m 750 "$SRC/xui_failover.py" "$DEST/xui_failover.py"
install -m 755 "$SRC/ui/server.py" "$DEST/ui/server.py"
install -m 644 "$SRC/ui/static/index.html" "$DEST/ui/static/index.html"
install -m 644 "$SRC/ui/static/style.css" "$DEST/ui/static/style.css"
install -m 644 "$SRC/ui/static/app.js" "$DEST/ui/static/app.js"
install -m 644 "$SRC/README.md" "$DEST/README.md" 2>/dev/null || true
install -m 600 "$SRC/config.ini.example" "$DEST/config.ini.example"
ok "کدها به‌روز شد (نسخه‌ی مخزن ${V_NEW}) — config.ini دست‌نخورده ماند"

# ── مهاجرت: حالت محلی بازنشسته شد ──
if grep -qE '^mode[[:space:]]*=[[:space:]]*local' "$DEST/config.ini" 2>/dev/null; then
  sed -i 's/^mode[[:space:]]*=[[:space:]]*local/mode = panel/' "$DEST/config.ini"
  ok "حالت محلی به «پنل» تبدیل شد"
fi

# ── درگاه رابط ──
UI_PORT="$("$PY_BIN" -c 'import configparser,sys
c = configparser.RawConfigParser()
c.read(sys.argv[1])
print(c.get("ui", "port", fallback="8088"))' "$DEST/config.ini" 2>/dev/null || echo 8088)"
[[ -n "$UI_PORT" ]] || UI_PORT=8088

# ── راه‌اندازی دوباره ──
# نسخه‌های دستی قبلی را ببند تا فقط یک نسخه بماند
for f in ui.pid engine.pid; do
  if [[ -f "$DEST/$f" ]]; then
    _p="$(cat "$DEST/$f" 2>/dev/null || true)"
    if [[ -n "$_p" ]] && kill -0 "$_p" 2>/dev/null; then kill "$_p" 2>/dev/null || true; fi
    rm -f "$DEST/$f"
  fi
done

if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]] && systemctl show-environment >/dev/null 2>&1; then
  sed "s|/etc/xui-failover|$DEST|g" "$SRC/systemd/xui-failover.service" > /etc/systemd/system/xui-failover.service
  sed "s|/etc/xui-failover|$DEST|g" "$SRC/systemd/xui-failover-ui.service" > /etc/systemd/system/xui-failover-ui.service
  chmod 644 /etc/systemd/system/xui-failover.service /etc/systemd/system/xui-failover-ui.service
  systemctl daemon-reload
  systemctl restart xui-failover.service xui-failover-ui.service 2>/dev/null || true
  ok "سرویس‌ها ری‌استارت شدند (systemd)"
else
  for f in ui.pid engine.pid; do
    if [[ -f "$DEST/$f" ]]; then
      oldpid="$(cat "$DEST/$f" 2>/dev/null || true)"
      if [[ -n "$oldpid" ]] && kill -0 "$oldpid" 2>/dev/null; then
        kill "$oldpid" 2>/dev/null || true
      fi
      rm -f "$DEST/$f"
    fi
  done
  sleep 1
  nohup "$PY_BIN" "$DEST/ui/server.py" --config "$DEST/config.ini" >>"$DEST/ui.log" 2>&1 &
  echo $! > "$DEST/ui.pid"
  nohup "$PY_BIN" "$DEST/xui_failover.py" --config "$DEST/config.ini" --loop >>"$DEST/engine.out" 2>&1 &
  echo $! > "$DEST/engine.pid"
  ok "رابط و نگهبان دوباره اجرا شدند (فرآیند مستقیم)"
fi

# ── آزمون ──
UP=0
for _ in $(seq 1 20); do
  code=$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:${UI_PORT}/" 2>/dev/null || true)
  [[ "$code" == "200" ]] && { UP=1; break; }
  sleep 1
done
if [[ $UP -eq 1 ]]; then
  ok "رابط کاربری پاسخ می‌دهد (HTTP 200) روی درگاه $UI_PORT"
else
  bad "رابط بالا نیامد — ۲۰ خط آخر لاگ:"
  tail -20 "$DEST/ui.log" 2>/dev/null | sed 's/^/     /' || true
  tail -20 /var/log/xui-failover-ui.log 2>/dev/null | sed 's/^/     /' || true
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"; [[ -z "$IP" ]] && IP="127.0.0.1"
rm -rf "$TMP"
printf '\n%s  به‌روزرسانی انجام شد · http://%s:%s/%s\n\n' "$B" "$IP" "$UI_PORT" "$R"
