#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════
#   نگهبان اوت‌باند پنل ۳x-ui  —  نصب‌کننده
#   توسعه و پشتیبانی:  تلگرام @ali_sudo_of   |   اینستاگرام @ali_sudo
#   اجرا:  bash install.sh            (پرسش‌های تأیید)
#          bash install.sh --yes      (بدون پرسش)
#          bash install.sh --port 8090 --no-service
# ═══════════════════════════════════════════════════════════════
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XUI_FAILOVER_DEST:-/etc/xui-failover}"
UNIT_ENGINE="/etc/systemd/system/xui-failover.service"
UNIT_UI="/etc/systemd/system/xui-failover-ui.service"

TELEGRAM="ali_sudo_of"
INSTAGRAM="ali_sudo"
VERSION="1.0"

ORIG_ARGS=("$@")
ASSUME_YES=0
DO_SERVICE=1
UI_PORT=""
for arg in "$@"; do
  case "$arg" in
    --yes|-y) ASSUME_YES=1 ;;
    --no-service) DO_SERVICE=0 ;;
    --port) : ;;
    *) ;;
  esac
done
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) UI_PORT="${2:-}"; shift 2 ;;
    *) shift ;;
  esac
done

# ── رنگ‌ها ───────────────────────────────────────────────────────
if [[ -t 1 ]]; then
  B=$'\e[1m'; DIM=$'\e[2m'; R=$'\e[0m'
  GRN=$'\e[32m'; YEL=$'\e[33m'; RED=$'\e[31m'; CYA=$'\e[36m'; MAG=$'\e[35m'
else
  B=""; DIM=""; R=""; GRN=""; YEL=""; RED=""; CYA=""; MAG=""
fi

step_no=0
TOTAL_STEPS=9

hr() { printf '%s\n' "──────────────────────────────────────────────────────────"; }
title() { printf '\n%s%s%s\n' "$B$CYA" "$1" "$R"; hr; }
ok()   { printf '  %s✔%s %s\n' "$GRN" "$R" "$1"; }
warn() { printf '  %s!%s %s\n' "$YEL" "$R" "$1"; }
bad()  { printf '  %s✘%s %s\n' "$RED" "$R" "$1"; }
info() { printf '  %s•%s %s\n' "$DIM" "$R" "$1"; }
step() { step_no=$((step_no+1)); printf '\n%s[%d/%d]%s %s%s%s\n' "$CYA" "$step_no" "$TOTAL_STEPS" "$R" "$B" "$1" "$R"; }

ask() { # ask "سؤال" [پیش‌فرض y/n]
  local q="$1" def="${2:-y}" ans
  if [[ $ASSUME_YES -eq 1 ]]; then echo "$def"; return 0; fi
  if [[ ! -t 0 ]]; then echo "$def"; return 0; fi
  if [[ "$def" == "y" ]]; then printf '  %s? %s [Y/n] ' "$MAG$B" "$q$R"; else printf '  %s? %s [y/N] ' "$MAG$B" "$q$R"; fi
  read -r ans || ans=""
  ans="${ans:-$def}"
  [[ "$ans" =~ ^[yY]([eE][sS])?$ ]]
}

die() { bad "$1"; printf '\n%sنصب متوقف شد.%s\n' "$RED$B" "$R"; exit 1; }


# ── حالت یک‌خطی: اگر کنار اسکریپت فایل‌های مخزن نیست، خودش مخزن را می‌آورد ──
if [[ ! -f "$SRC/xui_failover.py" || ! -f "$SRC/ui/server.py" || ! -f "$SRC/config.ini.example" ]]; then
  if [[ "${XF_BOOTSTRAPPED:-0}" == "1" ]]; then
    echo "فایل‌های مخزن پیدا نشد و دانلود خودکار هم شکست خورد." >&2
    exit 1
  fi
  REPO="${XF_REPO:-aliisudo/xui-failover}"
  BRANCH="${XF_BRANCH:-main}"
  TMP="$(mktemp -d /tmp/xui-failover-install.XXXXXX)"
  TGZ="$TMP/repo.tar.gz"
  echo "در حال گرفتن مخزن $REPO ($BRANCH) ..."
  ok_dl=0
  if [[ -n "${XF_TARBALL_URL:-}" ]]; then
    if command -v curl >/dev/null; then curl -fsSL --retry 2 -o "$TGZ" "$XF_TARBALL_URL" && ok_dl=1; fi
  elif [[ -n "${GITHUB_TOKEN:-}" ]]; then
    if command -v curl >/dev/null; then
      curl -fsSL --retry 2 -H "Authorization: Bearer $GITHUB_TOKEN"         -o "$TGZ" "https://api.github.com/repos/$REPO/tarball/$BRANCH" && ok_dl=1
    fi
  else
    if command -v curl >/dev/null; then
      curl -fsSL --retry 2 -o "$TGZ" "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" && ok_dl=1
    elif command -v wget >/dev/null; then
      wget -qO "$TGZ" "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" && ok_dl=1
    fi
  fi
  if [[ $ok_dl -ne 1 ]]; then
    echo "دانلود مخزن نشد. اگر مخزن خصوصی است، یا آن را عمومی کنید یا با توکن اجرا کنید:" >&2
    echo "  GITHUB_TOKEN=... bash install.sh" >&2
    exit 1
  fi
  tar -xzf "$TGZ" -C "$TMP" || { echo "باز کردن آرشیو نشد"; exit 1; }
  DIR=""
  for d in "$TMP"/*/; do
    [[ -f "${d}install.sh" ]] && { DIR="${d%/}"; break; }
  done
  [[ -z "$DIR" && -f "$TMP/install.sh" ]] && DIR="$TMP"
  [[ -n "$DIR" && -f "$DIR/install.sh" ]] || { echo "ساختار مخزن نامعتبر است"; exit 1; }
  echo "مخزن دریافت شد؛ ادامه‌ی نصب..."
  XF_BOOTSTRAPPED=1 bash "$DIR/install.sh" "${ORIG_ARGS[@]}"
  exit $?
fi

# ── سربرگ ───────────────────────────────────────────────────────
clear 2>/dev/null || true
cat <<EOF
${B}${CYA}
  ┌────────────────────────────────────────────────────────┐
  │        نگهبان اوت‌باند پنل ۳x-ui   ·   نسخه ${VERSION}           │
  │        سوییچ خودکار به اوت‌باند زاپاس                   │
  └────────────────────────────────────────────────────────┘${R}

  ${DIM}تلگرام:${R} ${B}@${TELEGRAM}${R}     ${DIM}اینستاگرام:${R} ${B}@${INSTAGRAM}${R}
EOF

[[ $EUID -eq 0 ]] || die "این نصب‌کننده باید با کاربر ریشه (root) اجرا شود."
XRAY_BIN="/usr/local/x-ui/bin/xray-linux-amd64"
DB_PATH="/etc/x-ui/x-ui.db"
PY_BIN="$(command -v python3 || true)"
PY_VER=""; [[ -n "$PY_BIN" ]] && PY_VER="$("$PY_BIN" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"

# ── ۱) پیش‌نیازها ───────────────────────────────────────────────
step "بررسی پیش‌نیازهای سیستم"
ok "کاربر ریشه"
ok "سیستم‌عامل: $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME" || echo "ناشناخته") · $(uname -m)"
[[ -n "$PY_BIN" ]] || die "پایتون ۳ نصب نیست."
"$PY_BIN" - <<'PY' || die "نسخه‌ی پایتون باید ۳.۹ یا بالاتر باشد."
import sys; assert sys.version_info >= (3, 9)
PY
ok "پایتون $PY_VER"

AVAIL_KB=$(df -Pk "$SRC" | awk 'NR==2{print $4}')
if [[ "${AVAIL_KB:-0}" -lt 51200 ]]; then warn "فضای دیسک کم است (${AVAIL_KB}KB آزاد)"; else ok "فضای دیسک: $((AVAIL_KB/1024)) مگابایت آزاد"; fi

if [[ -f "$DB_PATH" && -x "$XRAY_BIN" ]]; then
  ok "پنل ۳x-ui پیدا شد (حالت محلی در دسترس است)"
  HAVE_XUI=1
else
  warn "پنل ۳x-ui روی این سرور نیست → حالت «از راه پنل» (API) استفاده می‌شود"
  HAVE_XUI=0
fi
if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]] && systemctl show-environment >/dev/null 2>&1; then
  ok "systemd در دسترس است (سرویس دائمی)"
  HAVE_SYSTEMD=1
else
  warn "systemd در دسترس نیست → نگهبان به‌صورت فرآیند مستقیم اجرا می‌شود"
  HAVE_SYSTEMD=0
fi

# ── ۲) نصب قبلی ─────────────────────────────────────────────────
step "بررسی نصب قبلی"
FRESH=1
if [[ -f "$DEST/config.ini" ]]; then
  FRESH=0
  warn "نصب قبلی پیدا شد: $DEST/config.ini"
  if ask "تنظیمات موجود نگه داشته شود و فقط فایل‌ها به‌روزرسانی شوند؟" y; then
    KEEP_CONFIG=1; ok "تنظیمات فعلی حفظ می‌شود (نسخه‌ی پشتیبان هم گرفته می‌شود)"
  else
    KEEP_CONFIG=0; ok "تنظیمات تازه ساخته می‌شود"
  fi
else
  KEEP_CONFIG=0
  ok "نصب تازه"
fi

# ── ۳) پورت رابط ────────────────────────────────────────────────
step "انتخاب درگاه رابط کاربری"
if [[ -z "$UI_PORT" ]]; then
  if [[ $ASSUME_YES -eq 1 || ! -t 0 ]]; then UI_PORT=8088; else
    printf '  درگاه رابط کاربری [8088]: '; read -r UI_PORT || true; UI_PORT="${UI_PORT:-8088}"
  fi
fi
if ! [[ "$UI_PORT" =~ ^[0-9]+$ ]] || (( UI_PORT < 1 || UI_PORT > 65535 )); then die "درگاه نامعتبر: $UI_PORT"; fi
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${UI_PORT}\$"; then
  warn "درگاه $UI_PORT مشغول است"; ask "درگاه دیگری بدهید؟ (خیر = توقف)" n || die "درگاه آزاد پیدا نشد"
  printf '  درگاه تازه: '; read -r UI_PORT; ss -ltn | awk '{print $4}' | grep -qE "[:.]${UI_PORT}\$" && die "همچنان مشغول است"
fi
ok "درگاه رابط: $UI_PORT"

# ── ۴) اتصال به پنل ─────────────────────────────────────────────
step "مشخصات پنل"
PANEL_URL="http://127.0.0.1:3081"
PANEL_USER="admin"
PANEL_PASS=""
if [[ $FRESH -eq 1 || $KEEP_CONFIG -eq 0 ]] && [[ -t 0 && $ASSUME_YES -eq 0 ]]; then
  printf '  آدرس پنل [%s]: ' "$PANEL_URL"; read -r v || true; PANEL_URL="${v:-$PANEL_URL}"
  printf '  نام کاربری پنل [admin]: '; read -r v || true; PANEL_USER="${v:-admin}"
  printf '  رمز پنل (خالی = بعداً از رابط وارد می‌کنید): '; read -rs v || true; echo; PANEL_PASS="$v"
fi
info "آدرس: $PANEL_URL · کاربر: $PANEL_USER $([[ -n "$PANEL_PASS" ]] && echo "· رمز: ثبت شد")"

# ── ۵) رونویسی فایل‌ها ──────────────────────────────────────────
step "نصب فایل‌ها در $DEST"
mkdir -p "$DEST" "$DEST/backup" "$DEST/ui/static"
chmod 700 "$DEST"
install -m 750 "$SRC/xui_failover.py" "$DEST/xui_failover.py"
install -m 755 "$SRC/ui/server.py" "$DEST/ui/server.py"
install -m 644 "$SRC/ui/static/index.html" "$DEST/ui/static/index.html"
install -m 644 "$SRC/ui/static/style.css" "$DEST/ui/static/style.css"
install -m 644 "$SRC/ui/static/app.js" "$DEST/ui/static/app.js"
install -m 644 "$SRC/README.md" "$DEST/README.md"
install -m 750 "$SRC/update.sh" "$DEST/update.sh" 2>/dev/null || true
install -m 600 "$SRC/config.ini.example" "$DEST/config.ini.example"
ok "هسته، رابط و راهنما کپی شدند"

# ── ۶) ساخت/به‌روزرسانی تنظیمات ─────────────────────────────────
step "ساخت فایل تنظیمات"
export XF_DEST="$DEST" XF_UI_PORT="$UI_PORT" XF_PANEL_URL="$PANEL_URL" \
       XF_PANEL_USER="$PANEL_USER" XF_PANEL_PASS="$PANEL_PASS" \
       XF_KEEP="$KEEP_CONFIG" XF_HAVE_XUI="$HAVE_XUI"
"$PY_BIN" - <<'PY'
import os, secrets, sys
sys.path.insert(0, os.environ["XF_DEST"])
import xui_failover as X

dest = os.environ["XF_DEST"]
path = os.path.join(dest, "config.ini")
keep = os.environ.get("XF_KEEP") == "1"

if keep and os.path.exists(path):
    cfg = X.Cfg(path)
    vals = X.load_values(cfg)
    extra = X.load_extra(cfg)
    # فقط درگاه/آدرس پنل را به‌روز کن، بقیه بماند
    vals["ui"]["port"] = os.environ["XF_UI_PORT"]
    if os.environ.get("XF_PANEL_URL"):
        vals["panel"]["url"] = os.environ["XF_PANEL_URL"]
    if os.environ.get("XF_PANEL_USER"):
        vals["panel"]["username"] = os.environ["XF_PANEL_USER"]
    if os.environ.get("XF_PANEL_PASS"):
        vals["panel"]["password"] = os.environ["XF_PANEL_PASS"]
    vals["panel"]["mode"] = "panel"  # حالت محلی بازنشسته شد
    if not vals["ui"].get("password"):
        vals["ui"]["password"] = secrets.token_urlsafe(9)
else:
    vals = X.schema_defaults()
    vals["ui"]["host"] = "0.0.0.0"
    vals["ui"]["port"] = os.environ["XF_UI_PORT"]
    vals["ui"]["password"] = secrets.token_urlsafe(9)
    vals["panel"]["url"] = os.environ["XF_PANEL_URL"]
    vals["panel"]["username"] = os.environ["XF_PANEL_USER"]
    vals["panel"]["password"] = os.environ["XF_PANEL_PASS"]
    vals["panel"]["mode"] = "panel"

X.atomic_write(path, X.render_config_text(vals, {}), 0o600)
print("ساخته شد:", path)
PY
ok "تنظیمات: $DEST/config.ini (دسترسی ۶۰۰)"
sed -i 's/^host = .*/host = 0.0.0.0/' "$DEST/config.ini" 2>/dev/null || true

# ── ۷) سرویس‌ها ────────────────────────────────────────────────
step "نصب سرویس‌ها"
if [[ $DO_SERVICE -eq 1 && $HAVE_SYSTEMD -eq 1 ]]; then
  sed "s|/etc/xui-failover|$DEST|g" "$SRC/systemd/xui-failover.service" > "$UNIT_ENGINE"
  sed "s|/etc/xui-failover|$DEST|g" "$SRC/systemd/xui-failover-ui.service" > "$UNIT_UI"
  chmod 644 "$UNIT_ENGINE" "$UNIT_UI"
  systemctl daemon-reload
  systemctl enable xui-failover.service xui-failover-ui.service >/dev/null 2>&1 || true
  # نسخه‌های دستی قبلی را ببند تا فقط یک نسخه بماند
  for f in "$DEST/ui.pid" "$DEST/engine.pid"; do
    if [[ -f "$f" ]]; then
      p="$(cat "$f" 2>/dev/null || true)"
      [[ -n "$p" ]] && kill "$p" 2>/dev/null || true
      rm -f "$f"
    fi
  done
  ok "سرویس نگهبان و رابط نصب و فعال شدند (systemd)"
else
  warn "سرویس systemd نصب نشد؛ اجرا به‌صورت فرآیند مستقیم"
fi

# ── ۸) بررسی سلامت نصب ─────────────────────────────────────────
step "بررسی نهایی نصب"
CFG="$DEST/config.ini"
mkdir -p /var/lib/xui-failover 2>/dev/null && chmod 700 /var/lib/xui-failover 2>/dev/null || true
CHECK_OUT="$("$PY_BIN" "$DEST/xui_failover.py" --config "$CFG" --check 2>&1 || true)"
GOOD=$(echo "$CHECK_OUT" | grep -c "✔" || true)
BADLINES=$(echo "$CHECK_OUT" | grep "✘" | sed -E 's/^[0-9-]+ [0-9:]+ (INFO|WARNING|ERROR) //' | sed -E 's/^✘ //')
ok "$GOOD مورد سالم"
if [[ -n "$BADLINES" ]]; then
  warn "مورد نیازمند رسیدگی:"
  echo "$BADLINES" | while IFS= read -r l; do info "$l"; done
else
  ok "همه‌ی بررسی‌ها سبز است"
fi

# ── ۹) روشن کردن و آزمون واقعی ────────────────────────────────
step "روشن کردن و آزمون رابط"
UI_LOG="/var/log/xui-failover-ui.log"
touch "$UI_LOG" 2>/dev/null || UI_LOG="$DEST/ui.log"
CFG="$DEST/config.ini"
STARTED=0
if [[ $HAVE_SYSTEMD -eq 1 && $DO_SERVICE -eq 1 ]]; then
  systemctl start xui-failover.service xui-failover-ui.service >/dev/null 2>&1 || true
  STARTED=1
else
  mkdir -p "$DEST" 2>/dev/null
  nohup "$PY_BIN" "$DEST/ui/server.py" --config "$CFG" >>"$UI_LOG" 2>&1 &
  echo $! > "$DEST/ui.pid"
  nohup "$PY_BIN" "$DEST/xui_failover.py" --config "$CFG" --loop >>"$DEST/engine.out" 2>&1 &
  echo $! > "$DEST/engine.pid"
  STARTED=1
  info "اجرای مستقیم (بدون systemd): ui.pid و engine.pid ساخته شد"
fi

UP=0
for i in $(seq 1 20); do
  code=$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:${UI_PORT}/" 2>/dev/null || true)
  if [[ "$code" == "200" ]]; then UP=1; break; fi
  sleep 1
done

if [[ $UP -eq 1 ]]; then
  ok "رابط کاربری پاسخ می‌دهد (HTTP 200) روی درگاه $UI_PORT"
else
  bad "رابط کاربری بالا نیامد"
  info "۲۰ خط آخر گزارش:"
  tail -20 "$UI_LOG" 2>/dev/null | sed 's/^/     /'
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${UI_PORT}\$"; then
    info "درگاه $UI_PORT مشغول است (سرویس دیگری آن را گرفته)"
  fi
  info "اجرای دستی برای دیدن خطا:"
  info "  $PY_BIN $DEST/ui/server.py --config $CFG"
  if [[ $HAVE_SYSTEMD -eq 1 ]]; then
    info "وضعیت سرویس:"
    systemctl status xui-failover-ui.service --no-pager -n 10 2>&1 | sed 's/^/     /' | head -12
  fi
fi

# ── خلاصه ─────────────────────────────────────────────────────
UI_PASS=$(sed -n '/^\[ui\]/,/^\[/p' "$CFG" | awk -F'= ' '/^password/{print $2; exit}')
UI_USER=$(sed -n '/^\[ui\]/,/^\[/p' "$CFG" | awk -F'= ' '/^username/{print $2; exit}')
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[[ -z "$IP" ]] && IP="127.0.0.1"

printf '\n%s\n' "${B}${GRN}"
cat <<'EOF'
  ╔══════════════════════════════════════════════════════════╗
  ║                    نصب با موفقیت انجام شد                ║
  ╚══════════════════════════════════════════════════════════╝
EOF
printf '%s' "$R"
cat <<EOF
  ${B}حالت:${R}        ${B}$(sed -n '/^\[panel\]/,/^\[/p' "$CFG" | awk -F'= ' '/^mode/{print $2; exit}')${R}
  ${B}لینک ورود:${R}   ${CYA}${B}http://${IP}:${UI_PORT}/${R}
  ${B}نام کاربری:${R}   ${B}${UI_USER:-admin}${R}
  ${B}رمز:${R}         ${B}${UI_PASS:-—}${R}

  ${DIM}پشتیبانی:${R} تلگرام ${B}@${TELEGRAM}${R}   ·   اینستاگرام ${B}@${INSTAGRAM}${R}

  ${B}فایل‌ها:${R}
    ${DEST}/config.ini             ${DIM}(قابل ویرایش)${R}
    ${DEST}/xui_failover.py        ${DIM}هسته${R}
    ${DEST}/ui/                    ${R}${DIM}رابط کاربری${R}
    /var/lib/xui-failover/        ${DIM}وضعیت و نسخه‌های پشتیبان${R}
EOF
FW_HINT=""
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -qi "Status: active"; then
  FW_HINT="ufw allow ${UI_PORT}/tcp"
elif command -v firewall-cmd >/dev/null && firewall-cmd --state 2>/dev/null | grep -q running; then
  FW_HINT="firewall-cmd --permanent --add-port=${UI_PORT}/tcp && firewall-cmd --reload"
fi
if [[ -n "$FW_HINT" ]]; then
  printf '  %sفایروال فعال است%s — برای دسترسی از بیرون:  %s%s%s\n\n' "$YEL" "$R" "$B" "$FW_HINT" "$R"
fi

if [[ $HAVE_SYSTEMD -eq 1 && $DO_SERVICE -eq 1 ]]; then
cat <<EOF

  ${B}دستورها:${R}
    systemctl status xui-failover xui-failover-ui
    tail -30 /var/log/xui-failover-ui.log
EOF
else
cat <<EOF

  ${B}اجرای دستی:${R}
    ${PY_BIN} ${DEST}/ui/server.py --config ${CFG}     ${DIM}# رابط${R}
    ${PY_BIN} ${DEST}/xui_failover.py --config ${CFG} --loop   ${DIM}# نگهبان${R}
EOF
fi
printf '\n'
