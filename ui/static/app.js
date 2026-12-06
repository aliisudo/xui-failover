"use strict";

/* نگهبان اوت‌باند — رابط کاربری (بدون کتابخانه‌ی بیرونی) */

const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

const TITLES = {
  home: "خانه",
  connect: "اتصال",
  outbounds: "اوت‌باند",
  settings: "تنظیمات",
  logs: "گزارش",
  help: "راهنما",
};

const state = { tab: "home", status: null, config: null, timer: null, logTimer: null };

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

async function api(method, path, body) {
  const opt = { method, headers: { "X-Requested-With": "xfui" } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (r.status === 401) { showLogin(); throw new Error("ورود لازم است"); }
  if (!r.ok) throw new Error(data.error || "خطای سرور");
  return data;
}

window.addEventListener("unhandledrejection", (e) => {
  const m = (e.reason && e.reason.message) || "خطای غیرمنتظره";
  toast(m, "bad");
});

function toast(msg, kind) {
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.textContent = msg;
  $("#toast").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function confirmBox(text) {
  return new Promise((resolve) => {
    const back = document.createElement("div");
    back.className = "modal-back";
    back.innerHTML =
      '<div class="modal"><h3>تأیید</h3><p>' + esc(text) + "</p>" +
      '<div class="actions"><button class="btn ghost" id="m-no">لغو</button>' +
      '<button class="btn primary" id="m-yes">انجام بده</button></div></div>';
    document.body.appendChild(back);
    const done = (v) => { back.remove(); resolve(v); };
    $("#m-yes", back).onclick = () => done(true);
    $("#m-no", back).onclick = () => done(false);
    back.addEventListener("click", (e) => { if (e.target === back) done(false); });
  });
}

/* ───────── ورود ───────── */
function showLogin() {
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#lg-pass").focus();
}

function showApp() {
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#lg-err").textContent = "";
  $("#lg-btn").disabled = true;
  try {
    await api("POST", "/api/login", {
      username: $("#lg-user").value.trim(),
      password: $("#lg-pass").value,
    });
    showApp();
    await loadAll();
  } catch (err) {
    $("#lg-err").textContent = err.message;
  } finally {
    $("#lg-btn").disabled = false;
  }
});

/* ───────── ناوبری ───────── */
function setTab(tab) {
  state.tab = tab;
  $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".page").forEach((p) => p.classList.add("hidden"));
  const page = $("#page-" + tab);
  if (page) page.classList.remove("hidden");
  $("#page-title").textContent = TITLES[tab] || tab;
  if (tab === "settings" && !state.config) loadConfig();
  if (tab === "outbounds") { loadOutbounds(); syncAddForm(); }
  if (tab === "logs") loadLogs();
  if (tab === "home") loadStatus();
  window.scrollTo(0, 0);
}

$$("#nav button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));

$("#shortcuts").addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab]");
  if (b) setTab(b.dataset.tab);
});

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
  const map = { "1": "connect", "2": "outbounds", "3": "settings", "4": "logs", "5": "help", "0": "home" };
  if (map[e.key]) { e.preventDefault(); setTab(map[e.key]); }
});

/* ───────── وضعیت ───────── */
async function loadStatus() {
  try {
    const st = await api("GET", "/api/status");
    state.status = st;
    renderStatus(st);
  } catch (e) {
    if (e.message !== "ورود لازم است") toast(e.message, "bad");
  }
}

function minutes(sec) {
  if (sec <= 0) return "الان";
  const m = Math.floor(sec / 60);
  if (m < 1) return "کمتر از یک دقیقه";
  if (m < 60) return m + " دقیقه";
  return Math.floor(m / 60) + " ساعت و " + (m % 60) + " دقیقه";
}

function renderStatus(st) {
  const conn = st.connection || {};
  const svc = st.service || {};
  const p0 = (st.pairs || [])[0];
  const hist = (st.history || []).filter((h) => h.path === "primary" || h.path === "primary-check");
  const last = hist.length ? hist[hist.length - 1] : null;

  const dot = $("#h-dot");
  const title = $("#h-state");
  const sub = $("#h-sub");
  if (!conn.ok) {
    dot.className = "dot " + (conn.configured ? "bad" : "warn");
    title.textContent = conn.configured ? "پنل متصل نیست" : "پنل تنظیم نشده";
    sub.textContent = conn.configured ? (conn.message || "") : "از بخش «اتصال» آدرس و رمز پنل را وارد کنید.";
  } else if (st.active === "backup") {
    dot.className = "dot warn";
    title.textContent = "روی اوت‌باند زاپاس";
    sub.textContent = "اوت‌باند اصلی در دسترس نیست؛ ترافیک از زاپاس می‌گذرد.";
  } else if (st.template) {
    dot.className = "dot ok";
    title.textContent = "اوت‌باند اصلی فعال است";
    const when = last ? String(last.t).slice(11, 16) : "";
    const via = p0 ? (p0.primary_addr || p0.primary) : "";
    const remote = st.mode === "panel";
    const cur = last ? (last.ms > 0 ? when + " · " + last.ms + " میلی‌ثانیه" : "سالم · " + when) : "در انتظار اولین آزمایش";
    sub.textContent = remote
      ? "آزمون از داخل خود پنل روی " + (via || "اوت‌باند اصلی") + " · " + cur
      : ((via ? "آزمایش از راه " + via + " → " + (st.test_host || "") + ":" + (st.test_port || "") + " · " : "") + cur);
  } else {
    dot.className = "dot warn";
    title.textContent = "ساختار آزمایش نصب نشده";
    sub.textContent = "از منوی «بیشتر» گزینه‌ی «نصب ساختار آزمایش» را بزنید.";
  }

  $("#bar-status").className = "status";
  $("#bar-status").innerHTML = '<i class="dot ' + (conn.ok ? "ok" : (conn.configured ? "bad" : "warn")) +
    '"></i><span>' + (conn.ok ? "پنل متصل" : "پنل قطع") + "</span>";
  $("#bar-sub").textContent = p0
    ? ("اصلی " + (p0.primary_addr || p0.primary) + " · زاپاس " + (p0.backup_addr || p0.backup))
    : "";

  const iv = st.interval || 600;
  let next = "—";
  if (st.last_check) {
    const t = new Date(st.last_check.replace(" ", "T"));
    if (!isNaN(t)) next = minutes(Math.round((t.getTime() + iv * 1000 - Date.now()) / 1000));
  }
  $("#m-next").textContent = (iv < 60 ? (iv === 1 ? "هر ثانیه" : "هر " + iv + " ثانیه") : next);
  $("#m-switch").textContent = st.last_switch || "—";
  $("#m-fail").textContent = (st.fail || 0) + " بار";

  drawChart(hist);
  if (st.template && st.pair_rules === 0) {
    const b0 = $("#dash-banner");
    if (b0) {
      let html = "";
      if (!conn.ok) {
        html += '<div class="banner' + (conn.configured ? " bad" : "") + '">' +
          (conn.configured ? "ارتباط با پنل برقرار نیست: " + esc(conn.message || "")
            : "مشخصات پنل تنظیم نشده است.") + "</div>";
      }
      if (st.template && st.pair_rules === 0) {
        html += '<div class="banner">هیچ قانون مسیریابی به اوت‌باند اصلی یا زاپاس وصل نیست؛ ' +
          "سوییچ اثری روی ترافیک ندارد. در «اوت‌باند» قانون‌ها را ببینید.</div>";
      }
      b0.innerHTML = html;
    }
  }
  const remoteMode = st.mode === "panel";
  $$('[data-action="setup"], [data-action="teardown"]').forEach((b) => b.classList.toggle("hidden", remoteMode));

  const toggle = $("#svc-toggle");
  const cap = $("#svc-cap");
  if (!svc.available) {
    toggle.checked = false;
    toggle.disabled = true;
    cap.textContent = "در این محیط سرویس‌د در دسترس نیست.";
  } else {
    toggle.disabled = false;
    toggle.checked = !!svc.active;
    const modeNote = svc.mode === "process" ? " (اجرای مستقیم، بدون systemd)" : "";
    const every = iv < 60 ? (iv === 1 ? "هر ثانیه" : "هر " + iv + " ثانیه") : "هر " + minutes(iv);
    cap.textContent = (svc.active
      ? "روشن است و " + every + " مسیر را آزمایش می‌کند."
      : "خاموش است؛ سوییچ خودکار انجام نمی‌شود.") + modeNote;
    const d = $("#svc-detail");
    if (d) {
      d.textContent = (!svc.active && svc.detail) ? svc.detail : "";
      d.classList.toggle("hidden", !(!svc.active && svc.detail));
    }
  }
}

function drawChart(hist) {
  const svg = $("#chart");
  const W = 600, H = 140, pad = 16;
  if (!hist || hist.length < 4) {
    svg.innerHTML = '<text x="300" y="72" text-anchor="middle">داده‌ی کافی نیست؛ با چند آزمایش پر می‌شود</text>';
    $("#chart-cap").textContent = hist ? hist.length + " آزمایش" : "";
    return;
  }
  const pts = hist.slice(-40);
  const okPts = pts.filter((p) => p.ok);
  const maxMs = Math.max(60, ...okPts.map((p) => p.ms || 0));
  const stepX = (W - pad * 2) / (pts.length - 1);
  const y = (ms) => {
    const v = Math.min(Math.max(ms || 0, 0), maxMs);
    return H - pad - (v / maxMs) * (H - pad * 2 - 8);
  };
  const line = pts.map((p, i) =>
    (i === 0 ? "M" : "L") + (pad + i * stepX).toFixed(1) + " " + y(p.ms).toFixed(1)).join(" ");
  const area = line + " L" + (pad + (pts.length - 1) * stepX).toFixed(1) + " " + (H - pad) +
    " L" + pad + " " + (H - pad) + " Z";
  let g = '<defs><linearGradient id="grad" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0%" stop-color="#34c6a9" stop-opacity=".9"/>' +
    '<stop offset="100%" stop-color="#34c6a9" stop-opacity="0"/></linearGradient></defs>';
  g += '<line class="axis" x1="' + pad + '" y1="' + (H - pad) + '" x2="' + (W - pad) + '" y2="' + (H - pad) + '"/>';
  g += '<path class="fill" d="' + area + '"/>';
  g += '<path class="line" d="' + line + '"/>';
  pts.forEach((p, i) => {
    g += '<circle class="pt' + (p.ok ? "" : " bad") + '" cx="' + (pad + i * stepX).toFixed(1) +
      '" cy="' + y(p.ms).toFixed(1) + '" r="2.4"/>';
  });
  svg.innerHTML = g;
  const bad = pts.filter((p) => !p.ok).length;
  $("#chart-cap").textContent = pts.length + " آزمایش · بیشترین " + maxMs + " میلی‌ثانیه" + (bad ? " · " + bad + " ناموفق" : "");
}

/* ───────── منوی بیشتر ───────── */
$("#more-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  const menu = $("#more-menu");
  menu.classList.toggle("hidden");
  $("#more-btn").setAttribute("aria-expanded", String(!menu.classList.contains("hidden")));
});
document.addEventListener("click", (e) => {
  const menu = $("#more-menu");
  if (!menu.classList.contains("hidden") && !e.target.closest("#more-menu") && e.target !== $("#more-btn")) {
    menu.classList.add("hidden");
  }
});

/* ───────── اقدام‌ها ───────── */
$$("[data-reset]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    $("#more-menu").classList.add("hidden");
    const ok = await confirmBox("شمارنده‌ها و تاریخچه‌ی بررسی‌ها بازنشانی شود؟");
    if (!ok) return;
    try { await api("POST", "/api/state/reset", {}); toast("بازنشانی شد", "ok"); await loadStatus(); }
    catch (e) { toast(e.message, "bad"); }
  });
});

$$("[data-action]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const action = btn.dataset.action;
    $("#more-menu").classList.add("hidden");
    if (btn.dataset.confirm) {
      const ok = await confirmBox("این اقدام روی پنل و مسیر کاربران اثر می‌گذارد.");
      if (!ok) return;
    }
    btn.disabled = true;
    $("#action-out").textContent = "در حال اجرا…";
    try {
      const r = await api("POST", "/api/action", { action });
      $("#action-out").textContent = (r.output || "کد خروج: " + r.code).trim();
      toast(r.ok ? "انجام شد" : "با خطا تمام شد", r.ok ? "ok" : "bad");
      await loadStatus();
    } catch (e) {
      $("#action-out").textContent = e.message;
      toast(e.message, "bad");
    } finally {
      btn.disabled = false;
    }
  });
});

/* ───────── سرویس ───────── */
$("#svc-toggle").addEventListener("change", async (e) => {
  const on = e.target.checked;
  e.target.disabled = true;
  try {
    const r = await api("POST", "/api/service", { action: on ? "start" : "stop", service: "xui-failover" });
    if (r && r.ok === false) {
      e.target.checked = !on;
      toast("اعمال نشد: " + ((r.output || "").split("\n").slice(-1)[0] || "خطای سرویس"), "bad");
      const d = $("#svc-detail");
      if (d && r.output) { d.textContent = r.output.slice(-900); d.classList.remove("hidden"); }
    } else {
      toast(on ? "نگهبان روشن شد" : "نگهبان خاموش شد", "ok");
    }
  } catch (err) {
    e.target.checked = !on;
    toast(err.message, "bad");
  } finally {
    e.target.disabled = false;
    await loadStatus();
  }
});

/* ───────── اتصال ───────── */
async function fillConnectForm() {
  try {
    const c = await api("GET", "/api/connection");
    $("#c-url").value = c.url || "";
    $("#c-base").value = c.base_path || "auto";
    $("#c-user").value = c.username || "admin";
    $("#c-pass").value = "";
    renderConnResult(c);
  } catch (e) { /* بی‌صدا */ }
}

function renderConnResult(c) {
  const box = $("#conn-result");
  if (!c) { box.innerHTML = ""; return; }
  const ok = !!c.ok;
  const info = c.info || {};
  let html = '<div class="r-line"><i class="dot ' + (ok ? "ok" : "bad") + '"></i><span>' +
    (ok ? "متصل" : "قطع") + '</span><span class="mono" style="color:var(--faint)">' +
    esc(c.url || "") + "</span></div>" +
    '<div class="r-detail">' + esc(c.message || "") + "</div>";
  const rows = [];
  if (info.xray_version) rows.push(["نسخه‌ی ایکس‌ری", info.xray_version]);
  if (info.xray_state) rows.push(["وضعیت ایکس‌ری", info.xray_state]);
  rows.push(["دیتابیس پنل", c.db_ok ? "پیدا شد" : "پیدا نشد"]);
  html += '<div class="r-rows">' + rows.map((r) =>
    '<div class="r-row"><span>' + esc(r[0]) + '</span><span class="mono">' + esc(r[1]) + "</span></div>").join("") + "</div>";
  box.innerHTML = html;
}

async function connect(save) {
  const btn = save ? $("#conn-save") : $("#conn-test");
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/connect", {
      url: $("#c-url").value.trim(),
      base_path: $("#c-base").value.trim() || "auto",
      username: $("#c-user").value.trim(),
      password: $("#c-pass").value,
      two_factor: $("#c-2fa").value,
      save: save,
    });
    renderConnResult(r.connection || { ok: r.ok, message: r.message, url: $("#c-url").value, info: r.info });
    toast(r.ok ? (save ? "ذخیره و متصل شد" : "اتصال برقرار است") : "اتصال برقرار نشد", r.ok ? "ok" : "bad");
    if (save) await loadStatus();
  } catch (e) {
    toast(e.message, "bad");
  } finally {
    btn.disabled = false;
  }
}

$("#conn-save").addEventListener("click", () => connect(true));
$("#conn-test").addEventListener("click", () => connect(false));

/* ───────── اوت‌باندها ───────── */
let obTags = [];
async function loadOutbounds() {
  try {
    const ob = await api("GET", "/api/outbounds");
    const count = (ob.outbounds || []).length;
    $("#ob-caption").textContent = count + " اوت‌باند · منبع: " + (ob.source_label || "—");
    $("#ob-rules-cap").textContent = (ob.rules_count || 0) + " قانون" +
      (ob.affected ? " · " + ob.affected + " مورد با سوییچ عوض می‌شود" : "");

    const pairTags = ob.pair_tags || [];
    const addrOf = (o) => (o.address ? o.address + ":" + o.port : (o.tag || "—"));
    $("#ob-list").innerHTML = count
      ? ob.outbounds.map((o) => {
          const badges = [];
          if (o.is_primary) badges.push('<span class="badge ok">اصلی</span>');
          if (o.is_backup) badges.push('<span class="badge warn">زاپاس</span>');
          return '<div class="item"><div class="item-main"><span class="mono ip">' + esc(addrOf(o)) +
            '</span><span class="badge">' + esc(o.protocol) + '</span>' + badges.join("") +
            '</div><span class="row" style="gap:8px"><span class="k mono">' + esc(o.tag || "بی‌تگ") +
            '</span>' + (o.tag ? '<span class="ping-res" data-res="' + esc(o.tag) +
            '">—</span><button class="btn small ghost" data-ping="' + esc(o.tag) + '">پینگ</button>' +
            '<button class="btn small ghost del" data-del="' + esc(o.tag) + '" title="حذف">✕</button>' : "") +
            "</span></div>";
        }).join("")
      : '<div class="item"><span class="k">اوت‌باندی پیدا نشد</span></div>';

    const tags = ob.tags || [];
    obTags = tags;
    const byTag = {};
    (ob.outbounds || []).forEach((o) => { if (o.tag) byTag[o.tag] = o; });
    const label = (t) => (byTag[t] && byTag[t].address ? addrOf(byTag[t]) : t);
    const fill = (sel, value) => {
      let opts = tags.length
        ? tags.map((t) => '<option value="' + esc(t) + '">' + esc(label(t)) + "</option>").join("")
        : '<option value="">—</option>';
      if (value && tags.indexOf(value) < 0) {
        opts = '<option value="' + esc(value) + '">' + esc(value) + " (در پنل نیست)</option>" + opts;
      }
      sel.innerHTML = opts;
      if (value) sel.value = value;
    };
    fill($("#ob-primary"), ob.primary);
    fill($("#ob-backup"), ob.backup);

    const stEl = $("#ob-panel-state");
    if (stEl) {
      const pa = ob.panel_active;
      const cur = pa === "primary" ? ("اصلی — " + (ob.primary || ""))
        : pa === "backup" ? ("زاپاس — " + (ob.backup || ""))
        : "هیچ‌کدام (هیچ قانونی وصل نیست)";
      stEl.textContent = "پنل الان روی: " + cur;
    }

    $("#ob-rules").innerHTML = (ob.rules || []).length
      ? ob.rules.map((r) => {
          const tgtOb = byTag[r.outbound];
          const tgt = (tgtOb && tgtOb.address) ? addrOf(tgtOb) : (r.outbound || r.balancer || "—");
          const hot = pairTags.indexOf(r.outbound) >= 0;
          const conds = [];
          if (r.outbound && tgtOb && tgtOb.address) conds.push("تگ: " + r.outbound);
          if (r.inbound) conds.push("اینباند: " + r.inbound);
          if (r.domain) conds.push("دامنه: " + r.domain);
          if (r.ip) conds.push("آی‌پی: " + r.ip);
          if (r.user) conds.push("کاربر: " + r.user);
          if (r.port) conds.push("درگاه: " + r.port);
          if (r.protocol) conds.push("پروتکل: " + r.protocol);
          if (r.network) conds.push("شبکه: " + r.network);
          return '<details class="item rule"><summary><span class="item-main"><span class="idx">' +
            (r.i + 1) + '</span><span class="mono' + (hot ? " hot" : "") + '">' + esc(tgt) + "</span></span>" +
            '<span class="k">' + esc(conds.join(" · ") || "همه") + "</span></summary>" +
            '<pre class="raw">' + esc(r.raw || "") + "</pre></details>";
        }).join("")
      : '<div class="item"><span class="k">قانونی نیست</span></div>';
  } catch (e) {
    toast(e.message, "bad");
  }
}

$("#ob-reload").addEventListener("click", loadOutbounds);

async function pushSwitch(to) {
  const name = to === "backup" ? "زاپاس" : "اصلی";
  const okp = await confirmBox("قانون‌های پنل به اوت‌باند " + name +
    " تغییر می‌کنند و ایکس‌ری پنل یک بار راه‌اندازی مجدد می‌شود.");
  if (!okp) return;
  try {
    const r = await api("POST", "/api/outbounds/push", { to });
    toast(r.changed + " قانون روی پنل به " + name + " تغییر کرد", "ok");
    await loadOutbounds();
  } catch (e) {
    toast(e.message, "bad");
  }
}
$("#ob-push-backup").addEventListener("click", () => pushSwitch("backup"));
$("#ob-push-primary").addEventListener("click", () => pushSwitch("primary"));

function pingRes(tag) {
  return Array.from(document.querySelectorAll("#ob-list [data-res]"))
    .find((el) => el.dataset.res === tag) || null;
}

function setPing(el, cls, text) {
  if (!el) return;
  el.className = "ping-res " + cls;
  el.textContent = text;
}

function withTimeout(promise, ms) {
  return Promise.race([
    promise,
    new Promise((_, rej) => setTimeout(() => rej(new Error("بی‌پاسخ")), ms)),
  ]);
}

async function pingOne(tag) {
  const el = pingRes(tag);
  const btn = document.querySelector('#ob-list [data-ping="' + tag + '"]');
  setPing(el, "busy", "…");
  if (btn) btn.disabled = true;
  try {
    const r = await withTimeout(api("POST", "/api/outbounds/ping", { tag }), 20000);
    setPing(el, r.ok ? "ok" : "bad",
      r.ok ? (r.delay > 0 ? Math.round(r.delay) + "ms" : "سالم") : "قطع");
  } catch (e) {
    setPing(el, "bad", e.message === "بی‌پاسخ" ? "بی‌پاسخ" : "خطا");
  } finally {
    if (btn) btn.disabled = false;
  }
}

$("#ob-list").addEventListener("click", async (e) => {
  const ping = e.target.closest("[data-ping]");
  if (ping) { pingOne(ping.dataset.ping); return; }
  const del = e.target.closest("[data-del]");
  if (del) {
    const tag = del.dataset.del;
    const ok = await confirmBox("اوت‌باند «" + tag + "» از قالب پنل حذف شود؟ این کار برگشت‌پذیر نیست و ایکس‌ری ری‌استارت می‌شود.");
    if (!ok) return;
    try {
      const r = await api("POST", "/api/outbounds/delete", { tag });
      toast("حذف شد" + (r.removed_rules ? " (" + r.removed_rules + " قانون هم حذف شد)" : ""), "ok");
      await loadOutbounds();
      await loadStatus();
    } catch (err) { toast(err.message, "bad"); }
  }
});

$("#ob-ping-all").addEventListener("click", async () => {
  const btn = $("#ob-ping-all");
  const tags = Array.from(document.querySelectorAll("#ob-list [data-ping]"))
    .map((b) => b.dataset.ping);
  if (!tags.length) return;
  btn.disabled = true;
  const original = btn.textContent;
  for (let i = 0; i < tags.length; i++) {
    btn.textContent = (i + 1) + " از " + tags.length;
    await pingOne(tags[i]);
  }
  btn.textContent = original;
  btn.disabled = false;
});

$("#ob-save").addEventListener("click", async () => {
  try {
    const r = await api("POST", "/api/outbounds", {
      primary: $("#ob-primary").value,
      backup: $("#ob-backup").value,
    });
    toast(r.message || "ذخیره شد", r.changed ? "ok" : "ok");
    await loadStatus();
    await loadOutbounds();
  } catch (e) { toast(e.message, "bad"); }
});

/* فرم افزودن اوت‌باند */
function syncAddForm() {
  const proto = $("#a-proto").value;
  $$("#ob-add-card [data-proto]").forEach((el) => {
    el.classList.toggle("hidden", el.dataset.proto.split(",").indexOf(proto) < 0);
  });
  $("#a-id-label").textContent = proto === "vmess" ? "شناسه‌ی کاربر (UUID)" : "شناسه‌ی کاربر (UUID)";
  const sec = $("#a-security").value;
  $$("#ob-add-card [data-sec]").forEach((el) => {
    el.classList.toggle("hidden", el.dataset.sec !== sec);
  });
  const net = $("#a-net").value;
  $$("#ob-add-card [data-net]").forEach((el) => {
    el.classList.toggle("hidden", el.dataset.net !== net);
  });
}

$("#ob-add-toggle").addEventListener("click", () => {
  const card = $("#ob-add-card");
  card.classList.toggle("hidden");
  if (!card.classList.contains("hidden")) {
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    $("#a-tag").focus();
  }
});

["#a-proto", "#a-security", "#a-net"].forEach((sel) =>
  $(sel).addEventListener("change", syncAddForm));

function specFromForm() {
  return {
    tag: $("#a-tag").value.trim(),
    protocol: $("#a-proto").value,
    server: $("#a-server").value.trim(),
    port: $("#a-port").value.trim(),
    uuid: $("#a-uuid").value.trim(),
    flow: $("#a-flow").value,
    method: $("#a-method").value,
    password: $("#a-pass").value,
    username: $("#a-user").value.trim(),
    security: $("#a-security").value,
    server_name: $("#a-sni").value.trim(),
    public_key: $("#a-pbk").value.trim(),
    short_id: $("#a-sid").value.trim(),
    allow_insecure: $("#a-insecure").value === "1",
    network: $("#a-net").value,
    path: $("#a-path").value,
    host: $("#a-host").value.trim(),
    service_name: $("#a-svc").value.trim(),
  };
}

async function parseLink(silent) {
  const link = $("#a-link").value.trim();
  if (!link) return;
  try {
    const r = await api("POST", "/api/outbounds/parse", { link });
    const sp = r.spec || {};
    let tag = sp.tag || "";
    if (tag && obTags.indexOf(tag) >= 0) tag += "-backup";
    if (r.outbound) r.outbound.tag = tag;
    $("#a-tag").value = tag;
    const ta = $("#a-link");
    ta.setSelectionRange(0, 0);
    ta.scrollTop = 0;
    $("#a-proto").value = sp.protocol || "vless";
    $("#a-server").value = sp.server || "";
    $("#a-port").value = sp.port || "";
    $("#a-uuid").value = sp.uuid || "";
    $("#a-flow").value = sp.flow || "";
    $("#a-method").value = sp.method || "aes-256-gcm";
    $("#a-pass").value = sp.password || "";
    $("#a-user").value = sp.username || "";
    $("#a-security").value = sp.security || "none";
    $("#a-sni").value = sp.server_name || "";
    $("#a-pbk").value = sp.public_key || "";
    $("#a-sid").value = sp.short_id || "";
    $("#a-insecure").value = sp.allow_insecure ? "1" : "";
    $("#a-net").value = sp.network || "tcp";
    $("#a-path").value = sp.path || "/";
    $("#a-host").value = sp.host || "";
    $("#a-svc").value = sp.service_name || "";
    syncAddForm();
    $("#a-result").innerHTML = '<pre class="raw">' + esc(JSON.stringify(r.outbound, null, 2)) + "</pre>";
    if (!silent) toast("لینک خوانده شد", "ok");
  } catch (e) {
    if (!silent) toast(e.message, "bad");
  }
}

let linkTimer = null;
$("#a-link").addEventListener("input", () => {
  clearTimeout(linkTimer);
  const v = $("#a-link").value.trim();
  if (v.length < 12 || !/^(vless|vmess|trojan|ss|shadowsocks):\/\//i.test(v)) return;
  linkTimer = setTimeout(() => parseLink(true), 700);
});
$("#a-parse").addEventListener("click", () => parseLink(false));

$("#a-test").addEventListener("click", async () => {
  const btn = $("#a-test");
  btn.disabled = true;
  $("#a-result").innerHTML = '<span class="caption">در حال آزمایش از داخل پنل…</span>';
  try {
    const r = await api("POST", "/api/outbounds/test", { outbound: specFromForm() });
    $("#a-result").innerHTML = '<div class="r-line"><i class="dot ' + (r.ok ? "ok" : "bad") +
      '"></i><span>' + (r.ok ? "پاسخ گرفت" : "پاسخ نگرفت") + "</span>" +
      (r.ok && r.delay ? '<span class="k">' + Math.round(r.delay) + " میلی‌ثانیه</span>" : "") +
      '</div><div class="r-detail">' + esc(r.message || "") + "</div>";
  } catch (e) {
    $("#a-result").innerHTML = '<div class="r-detail">' + esc(e.message) + "</div>";
  } finally { btn.disabled = false; }
});

$("#a-save").addEventListener("click", async () => {
  const btn = $("#a-save");
  const spec = specFromForm();
  if (!spec.tag || !spec.server) { toast("تگ و سرور لازم است", "bad"); return; }
  const ok = await confirmBox("اوت‌باند به قالب پنل اضافه می‌شود و ایکس‌ری یک بار راه‌اندازی مجدد می‌شود.");
  if (!ok) return;
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/outbounds/add", { outbound: spec });
    toast("اوت‌باند اضافه شد", "ok");
    $("#a-result").innerHTML = "";
    ["#a-tag", "#a-server", "#a-port", "#a-uuid", "#a-pass", "#a-user"].forEach((sel) => { $(sel).value = ""; });
    $("#ob-add-card").classList.add("hidden");
    await loadOutbounds();
    await loadStatus();
  } catch (e) {
    toast(e.message, "bad");
    $("#a-result").innerHTML = '<div class="r-detail">' + esc(e.message) + "</div>";
  } finally { btn.disabled = false; }
});

/* ───────── تنظیمات ───────── */
async function loadConfig() {
  try {
    state.config = await api("GET", "/api/config");
    renderSettings();
  } catch (e) { toast(e.message, "bad"); }
}

function shortDesc(label, desc) {
  if (!desc) return "";
  if (desc.startsWith(label)) {
    let rest = desc.slice(label.length).trim();
    rest = rest.replace(/^[»«"']/, "").trim();
    if (rest.length <= 2) return "";
    return rest;
  }
  return desc;
}

function renderSettings() {
  const cfg = state.config;
  const adv = localStorage.getItem("xfui-adv") === "1";
  $("#show-advanced").checked = adv;
  const box = $("#settings-sections");
  box.innerHTML = (cfg.sections || []).map((sec, i) => {
    const rows = sec.fields.map((f) => {
      const hide = f.advanced && !adv ? " hidden" : "";
      const attrs = 'data-sec="' + esc(sec.name) + '" data-key="' + esc(f.key) + '"';
      let ctl;
      if (f.type === "bool") {
        ctl = '<input type="checkbox" class="mini" ' + attrs + (String(f.value) === "true" ? " checked" : "") + ">";
      } else if (f.choices && f.choices.length) {
        ctl = "<select " + attrs + ">" + f.choices.map((c) =>
          '<option value="' + esc(c) + '"' + (c === f.value ? " selected" : "") + ">" + esc(c) + "</option>").join("") + "</select>";
      } else if (f.type === "secret") {
        ctl = '<input type="password" ' + attrs + ' value="' + esc(f.value) + '" autocomplete="new-password">';
      } else if (f.type === "int" || f.type === "float") {
        ctl = '<input type="number" step="' + (f.type === "int" ? "1" : "0.1") + '" ' + attrs + ' value="' + esc(f.value) + '">';
      } else {
        ctl = '<input type="text" ' + attrs + ' value="' + esc(f.value) + '">';
      }
      return '<div class="srow' + hide + '"><div class="slabel"><b>' + esc(f.label) +
        "</b><small>" + esc(shortDesc(f.label, f.desc)) + '</small></div><div class="scontrol">' + ctl + "</div></div>";
    }).join("");
    return '<details class="section"' + (i < 2 ? " open" : "") + "><summary>" + esc(sec.title) +
      '<span class="tag mono">' + esc(sec.name) + "</span></summary><div class=\"rows\">" + rows + "</div></details>";
  }).join("") +
    '<p class="caption" style="margin-top:14px"><a href="#" id="help-link">راهنمای استفاده</a></p>';
  const hl = $("#help-link");
  if (hl) hl.addEventListener("click", (e) => { e.preventDefault(); setTab("help"); });
}

$("#show-advanced").addEventListener("change", (e) => {
  localStorage.setItem("xfui-adv", e.target.checked ? "1" : "0");
  renderSettings();
});

function collectConfig() {
  const values = {};
  $$("#settings-sections [data-sec]").forEach((el) => {
    const sec = el.dataset.sec, key = el.dataset.key;
    values[sec] = values[sec] || {};
    values[sec][key] = el.type === "checkbox" ? (el.checked ? "true" : "false") : el.value;
  });
  return values;
}

$("#cfg-save").addEventListener("click", async () => {
  const btn = $("#cfg-save");
  btn.disabled = true;
  try {
    const r = await api("POST", "/api/config", { values: collectConfig(), rev: state.config ? state.config.rev : undefined });
    toast("ذخیره شد", "ok");
    (r.warnings || []).concat(r.restart || []).forEach((w) => toast(w, "bad"));
    await loadConfig();
    await loadStatus();
  } catch (e) {
    toast(e.message, "bad");
  } finally { btn.disabled = false; }
});

$("#cfg-reset").addEventListener("click", () => {
  if (!state.config) return;
  state.config.sections.forEach((sec) => sec.fields.forEach((f) => {
    const el = $('#settings-sections [data-sec="' + sec.name + '"][data-key="' + f.key + '"]');
    if (!el) return;
    if (el.type === "checkbox") el.checked = String(f.default) === "true";
    else el.value = f.default;
  }));
  toast("مقدارهای پیش‌فرض بازگردانده شد؛ برای اعمال ذخیره کنید");
});

/* ───────── گزارش ───────── */
async function loadLogs() {
  const level = $("#log-level").value;
  try {
    const r = await api("GET", "/api/log?lines=400" + (level ? "&level=" + encodeURIComponent(level) : ""));
    const box = $("#logbox");
    box.innerHTML = (r.lines || []).map((ln) => {
      const cls = / (ERROR|CRITICAL) /.test(ln) ? "lv-error" : / WARNING /.test(ln) ? "lv-warning" : "lv-info";
      return '<span class="' + cls + '">' + esc(ln) + "</span>";
    }).join("\n") || "گزارشی نیست.";
    box.scrollTop = box.scrollHeight;
  } catch (e) { toast(e.message, "bad"); }
}

$("#log-level").addEventListener("change", loadLogs);
$("#log-refresh").addEventListener("click", loadLogs);
$("#log-clear").addEventListener("click", async () => {
  const ok = await confirmBox("همه‌ی خطوط گزارش پاک شود؟");
  if (!ok) return;
  try { await api("POST", "/api/logs/clear", {}); toast("گزارش پاک شد", "ok"); loadLogs(); }
  catch (e) { toast(e.message, "bad"); }
});
$("#log-auto").addEventListener("change", (e) => {
  if (state.logTimer) clearInterval(state.logTimer);
  state.logTimer = e.target.checked ? setInterval(() => { if (state.tab === "logs") loadLogs(); }, 5000) : null;
});
state.logTimer = setInterval(() => { if (state.tab === "logs") loadLogs(); }, 5000);

/* ───────── بارگذاری ───────── */
async function loadAll() {
  await loadStatus();
  fillConnectForm();
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(() => { if (state.tab === "home") loadStatus(); }, 15000);
}

$("#btn-refresh").addEventListener("click", () => {
  if (state.tab === "home") loadStatus();
  else if (state.tab === "logs") loadLogs();
  else if (state.tab === "settings") loadConfig();
  else if (state.tab === "outbounds") loadOutbounds();
  else if (state.tab === "connect") fillConnectForm();
});

/* ───────── شروع ───────── */
(async function boot() {
  try {
    await api("GET", "/api/me");
    showApp();
    await loadAll();
  } catch (e) {
    showLogin();
  }
})();
