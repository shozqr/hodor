/* Hodor - arayüz (bağımlılıksız, düz JavaScript) */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
// Bütün skorlar ortak ölçekte gösterilir: benzerlik yüzdesi (büyük = daha benzer)
const pct = (v) => (v == null ? "-" : "%" + Math.round(Math.max(0, Math.min(1, v)) * 100));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fmtTime = (iso) => iso ? new Date(iso).toLocaleString("tr-TR", { dateStyle: "short", timeStyle: "medium" }) : "-";

let gestures = [];          // hareket listesi (seçim kutuları için)
let activeTab = "users";
let lastEventId = null;

// ------------------------------------------------------------------ yardımcılar
async function api(method, url, body, { form } = {}) {
  const opts = { method, headers: {} };
  if (form) opts.body = form;
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  const res = await fetch(url, opts);
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) ? data.detail.map((d) => `${d.loc?.slice(-1)[0]}: ${d.msg}`).join(", ")
      : `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return data;
}

function toast(msg, type = "info", ms = 4000) {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), ms);
}

async function withBusy(btn, fn) {
  const old = btn.innerHTML;
  btn.disabled = true;
  try { return await fn(); }
  catch (e) { toast(e.message, "err", 6000); }
  finally { btn.disabled = false; btn.innerHTML = old; }
}

async function countdown(n, text) {
  const el = $("#countdown");
  el.hidden = false; el.classList.remove("small");
  for (let i = n; i > 0; i--) { el.textContent = i; await sleep(1000); }
  el.classList.add("small"); el.textContent = text;
}
function hideCountdown() { $("#countdown").hidden = true; }

function showImage(src) {
  const m = document.createElement("div");
  m.className = "modal";
  m.innerHTML = `<img src="${esc(src)}">`;
  m.onclick = () => m.remove();
  document.body.append(m);
}

// ------------------------------------------------------------------ sekmeler
$$(".tabs button").forEach((b) => b.addEventListener("click", () => {
  activeTab = b.dataset.tab;
  $$(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${activeTab}`));
  ({ users: loadUsers, gestures: loadGestures, logs: loadLogs, settings: loadSettings, serial: pollSerial })[activeTab]?.();
}));

// ------------------------------------------------------------------ canlı durum
const EVENT_TOAST = {
  granted: ["ok", "✅ Erişim verildi"], denied: ["err", "⛔ Reddedildi"], unknown_face: ["warn", "❓ Tanınmayan yüz"],
  button: ["info", "🔘 Çıkış butonu"], manual: ["info", "🔓 Arayüzden açıldı"], system: ["info", "ℹ️ Sistem"],
};

function setPill(id, cls, text) {
  const el = $(id);
  el.className = `pill ${cls}`;
  el.textContent = text;
}

async function pollStatus() {
  try {
    const s = await api("GET", "/api/status");
    const box = $("#state-box");
    box.className = `state s-${s.state}`;
    $("#state-msg").textContent = s.message || "";
    $("#state-progress").style.width = `${Math.round((s.progress || 0) * 100)}%`;

    const f = s.face;
    $("#st-face").textContent = f ? (f.known ? `${f.name} (${pct(f.score)})`
      : `Tanınmıyor (en yakın: ${f.best_match || "-"} ${pct(f.score)})`) + (f.count > 1 ? ` · ${f.count} yüz` : "") : "-";
    const g = s.gesture;
    $("#st-gesture").textContent = !g ? "-" : g.matched.length ? g.matched.join(" / ")
      : `Tanımsız${g.nearest ? ` (en yakın kayıt: ${g.nearest} ${pct(g.similarity)}`
          + (g.pattern_ok === false ? ` · şekil uymuyor: imza ${g.signature}, el ${g.shape}` : "") + ")" : ""} · ${g.shape}`;
    $("#st-expected").textContent = s.expected_gesture || (s.confirmed_user ? "atanmamış" : "-");
    $("#st-fps").textContent = `${s.proc_fps ?? 0} kare/sn (kamera ${s.camera?.fps ?? 0})`;
    $("#counts").textContent = `${s.counts?.users ?? 0} kişi · ${s.counts?.gestures ?? 0} hareket`;

    const cam = s.camera || {};
    setPill("#pill-camera", cam.state === "running" ? "ok" : "bad",
      cam.state === "running" ? `Kamera ${cam.width}×${cam.height}` : "Kamera yok");
    const ser = s.serial || {};
    const serText = { connected: `STM32 ${ser.port}`, disabled: "STM32 kapalı", connecting: "STM32 bağlanıyor" }[ser.state] || "STM32 yok";
    setPill("#pill-serial", ser.state === "connected" ? "ok" : ser.state === "disabled" ? "warn" : "bad", serText);
    $("#pill-serial").title = ser.error || ser.firmware || "";
    setPill("#pill-mongo", s.mongo ? "ok" : "bad", "MongoDB");
    setPill("#pill-door", s.door_open ? "open" : s.door_open === false ? "ok" : "", s.door_open ? "Kapı AÇIK" : s.door_open === false ? "Kapı kapalı" : "Kapı ?");

    const ev = s.last_event;
    if (ev && ev.id !== lastEventId) {
      if (lastEventId !== null) {
        const [type, title] = EVENT_TOAST[ev.event] || ["info", ev.event];
        toast(`${title}${ev.user_name ? ": " + ev.user_name : ""}${ev.message ? " — " + ev.message : ""}`, type, 5000);
        if (activeTab === "logs") loadLogs();
      }
      lastEventId = ev.id;
    } else if (!ev && lastEventId === null) lastEventId = "";
  } catch (e) {
    $("#state-msg").textContent = "Sunucuya ulaşılamıyor…";
    setPill("#pill-mongo", "bad", "MongoDB");
  }
}
setInterval(pollStatus, 400);
pollStatus();

// Akış koparsa (sunucu yeniden başladıysa) yeniden bağlan
$("#stream").addEventListener("error", () => setTimeout(() => { $("#stream").src = "/api/stream?t=" + Date.now(); }, 2000));

$("#btn-open").addEventListener("click", (e) => withBusy(e.currentTarget, async () => {
  const r = await api("POST", "/api/door/open", {});
  toast(`STM32: ${r.response}`, "ok");
}));
$("#btn-close").addEventListener("click", (e) => withBusy(e.currentTarget, async () => {
  const r = await api("POST", "/api/door/close");
  toast(`STM32: ${r.response}`, "ok");
}));

// ------------------------------------------------------------------ kişiler
const gLabel = (g) => (g.emoji ? `${g.emoji} ` : "") + g.name;

function gestureOptions(selected, placeholder = "— hareket atanmamış —") {
  const opt = (g) => `<option value="${g.id}" ${g.id === selected ? "selected" : ""}>${esc(gLabel(g))}</option>`;
  const builtin = gestures.filter((g) => g.type === "builtin");
  const custom = gestures.filter((g) => g.type !== "builtin");
  return `<option value="">${placeholder}</option>`
    + (builtin.length ? `<optgroup label="Hazır hareketler">${builtin.map(opt).join("")}</optgroup>` : "")
    + (custom.length ? `<optgroup label="Kaydettiğim hareketler">${custom.map(opt).join("")}</optgroup>` : "");
}

async function loadGestureList() {
  gestures = await api("GET", "/api/gestures");
  $("#user-gesture").innerHTML = gestureOptions(null, "— hareket seç (sonra da atanabilir) —");
}

async function loadUsers() {
  await loadGestureList();
  const users = await api("GET", "/api/users");
  const list = $("#user-list");
  if (!users.length) { list.innerHTML = `<div class="empty">Henüz kişi yok. Yukarıdan ekleyin.</div>`; return; }
  list.innerHTML = users.map((u) => `
    <div class="item ${u.active ? "" : "inactive"}" data-id="${u.id}">
      ${u.thumb ? `<img class="thumb" src="${u.thumb}">` : `<div class="thumb">👤</div>`}
      <div class="item-main">
        <div class="item-title">${esc(u.name)}
          <span class="badge ${u.face_count ? "green" : "red"}">${u.face_count} yüz</span>
          ${u.gesture_name ? `<span class="badge green">${u.gesture_emoji || "✋"} ${esc(u.gesture_name)}</span>` : `<span class="badge yellow">hareket yok</span>`}
          ${u.active ? "" : `<span class="badge red">pasif</span>`}
        </div>
        <div class="item-sub">Hareket: <select data-act="gesture">${gestureOptions(u.gesture_id)}</select></div>
        <div class="item-actions">
          <button class="btn small primary" data-act="capture">📷 Yüz ekle (5)</button>
          <label class="btn small">🖼 Fotoğraf yükle<input type="file" accept="image/*" data-act="upload" hidden></label>
          <button class="btn small" data-act="faces">Yüzleri göster</button>
          <button class="btn small" data-act="toggle">${u.active ? "⏸ Pasifleştir" : "▶ Etkinleştir"}</button>
          <button class="btn small" data-act="rename">✏️ Ad</button>
          <button class="btn small danger" data-act="delete">Sil</button>
        </div>
        <div class="faces" hidden></div>
      </div>
    </div>`).join("");
}

$("#user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.submitter;
  await withBusy(btn, async () => {
    const u = await api("POST", "/api/users", { name: $("#user-name").value, gesture_id: $("#user-gesture").value || null });
    $("#user-name").value = "";
    toast(`${u.name} eklendi. Şimdi "Yüz ekle" ile yüz örneği çekin.`, "ok");
    await loadUsers();
  });
});

async function showFaces(item) {
  const box = $(".faces", item);
  const u = await api("GET", `/api/users/${item.dataset.id}`);
  box.innerHTML = u.faces.length ? u.faces.map((f) => `
    <div class="face"><img src="${f.image}" title="${esc(f.source)} · ${fmtTime(f.created_at)}">
      <button data-act="delface" data-index="${f.index}" title="Sil">×</button></div>`).join("")
    : `<span class="hint">Yüz örneği yok</span>`;
  box.hidden = false;
}

$("#user-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-act]");
  const item = e.target.closest(".item");
  if (!btn || !item || btn.tagName === "SELECT" || btn.tagName === "INPUT") return;
  const id = item.dataset.id;
  const name = $(".item-title", item).firstChild.textContent.trim();
  const act = btn.dataset.act;

  if (act === "capture") {
    await withBusy(btn, async () => {
      btn.textContent = "Kameraya bakın…";
      await countdown(2, "Kameraya bakın…");
      try {
        const r = await api("POST", `/api/users/${id}/faces/capture`, { count: 5 });
        toast(`${name}: ${r.added} yüz örneği eklendi (toplam ${r.face_count})`, "ok");
        if (r.warning) toast(r.warning, "warn", 8000);
      } finally { hideCountdown(); }
      await loadUsers();
    });
  } else if (act === "faces") {
    const box = $(".faces", item);
    if (!box.hidden) { box.hidden = true; return; }
    await showFaces(item);
  } else if (act === "delface") {
    await api("DELETE", `/api/users/${id}/faces/${btn.dataset.index}`);
    await showFaces(item);
  } else if (act === "toggle") {
    const active = item.classList.contains("inactive"); // pasifse etkinleştir
    await withBusy(btn, () => api("PATCH", `/api/users/${id}`, { active }));
    await loadUsers();
  } else if (act === "rename") {
    const n = prompt("Yeni ad:", name);
    if (n && n.trim() && n.trim() !== name) {
      await withBusy(btn, () => api("PATCH", `/api/users/${id}`, { name: n.trim() }));
      await loadUsers();
    }
  } else if (act === "delete") {
    if (!confirm(`${name} ve tüm yüz örnekleri silinsin mi?`)) return;
    await withBusy(btn, () => api("DELETE", `/api/users/${id}`));
    toast(`${name} silindi`, "ok");
    await loadUsers();
  }
});

$("#user-list").addEventListener("change", async (e) => {
  const item = e.target.closest(".item");
  const act = e.target.dataset.act;
  if (!item) return;
  const id = item.dataset.id;
  try {
    if (act === "gesture") {
      const v = e.target.value;
      await api("PATCH", `/api/users/${id}`, v ? { gesture_id: v } : { clear_gesture: true });
      toast("Hareket ataması güncellendi", "ok");
      await loadUsers();
    } else if (act === "upload" && e.target.files[0]) {
      const fd = new FormData();
      fd.append("file", e.target.files[0]);
      const r = await api("POST", `/api/users/${id}/faces/upload`, undefined, { form: fd });
      toast(`Fotoğraftan yüz eklendi (toplam ${r.face_count})`, "ok");
      if (r.warning) toast(r.warning, "warn", 8000);
      await loadUsers();
    }
  } catch (err) { toast(err.message, "err", 6000); }
});

// ------------------------------------------------------------------ hareketler
const fingerIcons = (p) => p ? [...p].map((b) => (b === "1" ? "▮" : "▯")).join("") : "";

async function loadGestures() {
  gestures = await api("GET", "/api/gestures");
  const list = $("#gesture-list");
  const usedBy = (g) => `<div class="item-sub">Kullanan: ${g.used_by.length ? g.used_by.map(esc).join(", ") : "—"}</div>`;
  const builtin = gestures.filter((g) => g.type === "builtin").map((g) => `
    <div class="item" data-id="${g.id}">
      <div class="thumb emoji">${g.emoji || "✋"}</div>
      <div class="item-main">
        <div class="item-title">${esc(g.name)} <span class="badge green">hazır</span></div>
        <div class="item-sub">${esc(g.description || "")}</div>
        ${usedBy(g)}
        <div class="item-actions"><button class="btn small" data-act="rename">✏️ Ad</button></div>
      </div>
    </div>`).join("");
  const custom = gestures.filter((g) => g.type !== "builtin");
  list.innerHTML = `<h3 class="list-head">Hazır hareketler <small>kayıt gerekmez, Kişiler sekmesinden atanır</small></h3>`
    + `<div class="grid2">${builtin}</div>`
    + `<h3 class="list-head">Kaydettiğim hareketler</h3>`
    + (custom.length ? "" : `<div class="empty">Listede olmayan bir hareket için yukarıdan kendi hareketinizi kaydedin.</div>`)
    + custom.map((g) => `
    <div class="item" data-id="${g.id}">
      ${g.preview ? `<img class="thumb" src="${g.preview}">` : `<div class="thumb">✋</div>`}
      <div class="item-main">
        <div class="item-title">${esc(g.name)}
          <span class="badge">${g.sample_count} örnek</span>
          ${g.hand ? `<span class="badge">${g.hand === "Right" ? "sağ el" : g.hand === "Left" ? "sol el" : esc(g.hand)}</span>` : ""}
        </div>
        <div class="item-sub"><span class="fingers" title="Başparmak→Serçe">${fingerIcons(g.pattern)}</span> ${esc(g.pattern_text)}</div>
        ${g.signature ? `<div class="item-sub" title="Canlı elin şekli bu imzaya uymazsa hareket tanınmaz (* = serbest)">Tanıma imzası <code>${esc(g.signature)}</code>: ${esc(g.signature_text)}</div>` : ""}
        ${g.description ? `<div class="item-sub">${esc(g.description)}</div>` : ""}
        ${usedBy(g)}
        <div class="item-actions">
          <button class="btn small" data-act="append">⏺ Örnek ekle</button>
          <button class="btn small" data-act="rename">✏️ Ad</button>
          <button class="btn small danger" data-act="delete">Sil</button>
        </div>
      </div>
    </div>`).join("");
}

async function recordFlow(btn, url, body, label) {
  await withBusy(btn, async () => {
    btn.textContent = "Hazırlanın…";
    await countdown(3, "✋ Hareketi sabit tutun…");
    try { return await api("POST", url, body); }
    finally { hideCountdown(); }
  }).then((r) => {
    if (!r) return;
    toast(label(r), "ok");
    if (r.warning) toast(r.warning, "warn", 12000);
  });
  await loadGestures();
}

$("#gesture-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#gesture-name").value.trim();
  await recordFlow(e.submitter, "/api/gestures/record",
    { name, description: $("#gesture-desc").value, count: +$("#gesture-count").value },
    (r) => `"${r.name}" kaydedildi (${r.sample_count} örnek, ${r.pattern_text})`);
  if (gestures.some((g) => g.name === name)) { $("#gesture-name").value = ""; $("#gesture-desc").value = ""; }
});

$("#gesture-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-act]");
  const item = e.target.closest(".item");
  if (!btn || !item) return;
  const id = item.dataset.id;
  const g = gestures.find((x) => x.id === id);
  if (btn.dataset.act === "append") {
    await recordFlow(btn, `/api/gestures/${id}/record`, { count: 15 },
      (r) => `${g.name}: ${r.added} örnek eklendi (toplam ${r.sample_count})`);
  } else if (btn.dataset.act === "rename") {
    const n = prompt("Yeni ad:", g.name);
    if (n && n.trim() && n.trim() !== g.name) {
      await withBusy(btn, () => api("PATCH", `/api/gestures/${id}`, { name: n.trim() }));
      await loadGestures();
    }
  } else if (btn.dataset.act === "delete") {
    const extra = g.used_by.length ? `\nBu hareket ${g.used_by.join(", ")} için atanmış; ataması kaldırılacak.` : "";
    if (!confirm(`"${g.name}" silinsin mi?${extra}`)) return;
    await withBusy(btn, () => api("DELETE", `/api/gestures/${id}`));
    await loadGestures();
  }
});

// ------------------------------------------------------------------ kayıtlar
const STAT_KEYS = [["granted", "Erişim verildi"], ["denied", "Reddedildi"], ["unknown_face", "Tanınmayan yüz"],
  ["button", "Çıkış butonu"], ["manual", "Arayüzden"]];

async function loadLogs() {
  const filter = $("#log-filter").value;
  const [logs, stats] = await Promise.all([
    api("GET", `/api/logs?limit=100${filter ? "&event=" + filter : ""}`),
    api("GET", "/api/logs/stats?days=7"),
  ]);
  if ($("#log-filter").options.length === 1) {
    $("#log-filter").innerHTML += Object.entries(logs.events).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  }
  $("#stats").innerHTML = STAT_KEYS.map(([k, label]) =>
    `<div class="stat"><b>${stats.by_event[k] || 0}</b><span>${label} (7 gün)</span></div>`).join("");

  // günlük çubuk grafik
  const days = [];
  for (let i = 6; i >= 0; i--) {
    const d = new Date(Date.now() - i * 864e5);
    days.push(d.toLocaleDateString("sv-SE")); // YYYY-MM-DD
  }
  const byDay = Object.fromEntries(stats.by_day.map((r) => [r.day, r]));
  const totals = days.map((d) => byDay[d] || {});
  const max = Math.max(1, ...totals.map((r) => (r.granted || 0) + (r.denied || 0) + (r.unknown_face || 0) + (r.button || 0) + (r.manual || 0)));
  $("#chart").innerHTML = days.map((d, i) => {
    const r = totals[i];
    const h = (n) => `${((n || 0) / max) * 100}%`;
    return `<div class="day" title="${d}: ${r.granted || 0} giriş, ${(r.denied || 0) + (r.unknown_face || 0)} red/tanınmayan">
      <i class="g" style="height:${h(r.granted)}"></i><i class="r" style="height:${h((r.denied || 0) + (r.unknown_face || 0))}"></i>
      <i class="o" style="height:${h((r.button || 0) + (r.manual || 0))}"></i><small>${d.slice(8)}.${d.slice(5, 7)}</small></div>`;
  }).join("");

  $("#log-body").innerHTML = logs.items.map((l) => `
    <tr>
      <td>${fmtTime(l.ts)}</td>
      <td><span class="ev ev-${l.event}">${esc(l.event_text)}</span></td>
      <td>${esc(l.user_name || "-")}</td>
      <td>${esc(l.gesture_name || "-")}${l.expected_gesture ? ` <small class="hint">(beklenen: ${esc(l.expected_gesture)})</small>` : ""}</td>
      <td>${l.face_score != null ? "yüz " + pct(l.face_score) : ""}${l.gesture_dist != null ? "<br>hareket " + pct(1 - l.gesture_dist) : ""}${l.gesture_score != null ? "<br>hareket " + pct(l.gesture_score) : ""}${l.hand_pattern ? "<br>el şekli " + esc(l.hand_pattern) : ""}</td>
      <td>${esc(l.message || "")}${l.mcu && l.mcu !== "ok" ? ` <span class="badge red">STM32: ${esc(l.mcu)}</span>` : ""}</td>
      <td>${l.has_snapshot ? `<img loading="lazy" src="/api/logs/${l.id}/snapshot" data-full="/api/logs/${l.id}/snapshot">` : ""}</td>
    </tr>`).join("") || `<tr><td colspan="7" class="hint">Kayıt yok</td></tr>`;
  $("#log-total").textContent = `Toplam ${logs.total} kayıt (son 100 gösteriliyor) · MongoDB koleksiyonu: access_logs`;
}

$("#log-filter").addEventListener("change", loadLogs);
$("#log-refresh").addEventListener("click", loadLogs);
$("#log-body").addEventListener("click", (e) => { if (e.target.dataset.full) showImage(e.target.dataset.full); });
$("#log-clear").addEventListener("click", async (e) => {
  if (!confirm("Tüm erişim kayıtları silinsin mi?")) return;
  await withBusy(e.currentTarget, async () => {
    const r = await api("DELETE", "/api/logs");
    toast(`${r.deleted} kayıt silindi`, "ok");
  });
  loadLogs();
});
setInterval(() => { if (activeTab === "logs" && !document.hidden) loadLogs().catch(() => {}); }, 5000);

// ------------------------------------------------------------------ ayarlar
let settings = null;
const SPECIAL_CAMS = [["auto", "Otomatik (ilk kamera)"]];
const SPECIAL_PORTS = [["auto", "Otomatik (ST-LINK'i bul)"], ["sim", "Benzetim (kart olmadan dene)"], ["none", "Kapalı"]];

function fillSelect(sel, options, current, customWrap, customInput) {
  const values = options.map((o) => o[0]);
  sel.innerHTML = options.map(([v, label, disabled]) =>
    `<option value="${esc(v)}" ${disabled ? "disabled" : ""}>${esc(label)}</option>`).join("")
    + `<option value="__custom">Özel…</option>`;
  if (values.includes(current)) { sel.value = current; customWrap.hidden = true; }
  else { sel.value = "__custom"; customWrap.hidden = false; customInput.value = current; }
}

// Ayarlarda eşikler benzerlik yüzdesi olarak gösterilir; sunucuya ham değer gider.
// gesture_threshold bir mesafedir: benzerlik = 1 − mesafe.
const PCT_FIELDS = {
  face_threshold: { show: (v) => v * 100, save: (p) => p / 100 },
  gesture_builtin_score: { show: (v) => v * 100, save: (p) => p / 100 },
  gesture_threshold: { show: (v) => (1 - v) * 100, save: (p) => 1 - p / 100 },
};

async function loadSettings() {
  const [s, dev] = await Promise.all([api("GET", "/api/settings"), api("GET", "/api/devices")]);
  settings = s;
  const v = s.values;
  const form = $("#settings-form");

  const cams = [...SPECIAL_CAMS, ...dev.cameras.map((c) => [c.source,
    `${c.source} — ${c.name}${c.capture === false ? " (görüntü yok)" : ""}${c.error ? " (" + c.error + ")" : ""}`, c.capture === false])];
  fillSelect($("#cam-select"), cams, v.camera_source, $("#cam-custom-wrap"), $("#cam-custom"));

  const ports = [...SPECIAL_PORTS, ...dev.serial_ports.map((p) => [p.device,
    `${p.device} — ${p.product || p.description || "?"}${p.is_stlink ? " ⭐ ST-LINK" : ""}`])];
  fillSelect($("#serial-select"), ports, v.serial_port, $("#serial-custom-wrap"), $("#serial-custom"));

  for (const [k, val] of Object.entries(v)) {
    const el = form.elements[k];
    if (!el) continue;
    if (el.type === "checkbox") el.checked = !!val;
    else el.value = PCT_FIELDS[k] ? Math.round(PCT_FIELDS[k].show(val)) : val;
  }
  // .env'den farklı alanları işaretle
  $$("label", form).forEach((l) => l.classList.remove("ovr"));
  const mark = (el) => el?.closest("label")?.classList.add("ovr");
  for (const k of s.overridden) {
    if (k === "camera_source") mark($("#cam-select"));
    else if (k === "serial_port") mark($("#serial-select"));
    else mark(form.elements[k]);
  }
  for (const [k, def] of Object.entries(s.env_defaults)) {
    const el = form.elements[k] || (k === "camera_source" ? $("#cam-select") : k === "serial_port" ? $("#serial-select") : null);
    if (el) el.title = `.env değeri: ${def}` + (PCT_FIELDS[k] ? ` (${pct(PCT_FIELDS[k].show(def) / 100)})` : "");
  }
}

$("#cam-select").addEventListener("change", (e) => { $("#cam-custom-wrap").hidden = e.target.value !== "__custom"; });
$("#serial-select").addEventListener("change", (e) => { $("#serial-custom-wrap").hidden = e.target.value !== "__custom"; });

$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const body = {};
  for (const k of Object.keys(settings.values)) {
    const el = form.elements[k];
    if (!el) continue;
    body[k] = el.type === "checkbox" ? el.checked : el.type === "number" || k === "serial_baud" ? Number(el.value) : el.value;
    if (PCT_FIELDS[k]) body[k] = Number(PCT_FIELDS[k].save(Number(el.value)).toFixed(3));
  }
  const cam = $("#cam-select").value;
  body.camera_source = cam === "__custom" ? $("#cam-custom").value.trim() : cam;
  const port = $("#serial-select").value;
  body.serial_port = port === "__custom" ? $("#serial-custom").value.trim() : port;
  await withBusy(e.submitter, async () => {
    await api("PUT", "/api/settings", body);
    toast("Ayarlar kaydedildi ve uygulandı", "ok");
    await loadSettings();
  });
});

$("#dev-refresh").addEventListener("click", (e) => withBusy(e.currentTarget, loadSettings));
$("#settings-reset").addEventListener("click", async (e) => {
  if (!confirm("Arayüzden yapılan tüm ayar değişiklikleri silinip .env değerlerine dönülsün mü?")) return;
  await withBusy(e.currentTarget, async () => {
    await api("DELETE", "/api/settings");
    toast(".env varsayılanları yüklendi", "ok");
    await loadSettings();
  });
});

// ------------------------------------------------------------------ seri konsol
let serialSeq = 0;
async function pollSerial() {
  if (activeTab !== "serial" || document.hidden) return;
  try {
    const r = await api("GET", `/api/serial/traffic?after=${serialSeq}`);
    const st = r.status;
    $("#serial-info").textContent = `Durum: ${st.state}${st.port ? " · " + st.port : ""} · ${st.baud} baud`
      + `${st.firmware ? " · Firmware: " + st.firmware : ""}${st.error ? " · " + st.error : ""}`;
    if (r.items.length) {
      const con = $("#serial-console");
      const atBottom = con.scrollHeight - con.scrollTop - con.clientHeight < 30;
      con.insertAdjacentHTML("beforeend", r.items.map((t) => {
        const arrow = t.dir === "tx" ? "→" : t.dir === "rx" ? "←" : "•";
        const cls = t.dir + (t.dir === "rx" && t.line.startsWith("EVT") ? " evt" : "");
        const time = new Date(t.ts).toLocaleTimeString("tr-TR");
        return `<div class="${cls}"><time>${time}</time>${arrow} ${esc(t.line)}</div>`;
      }).join(""));
      serialSeq = r.items[r.items.length - 1].seq;
      while (con.children.length > 400) con.firstChild.remove();
      if (atBottom) con.scrollTop = con.scrollHeight;
    }
  } catch { /* sunucu yok */ }
}
setInterval(pollSerial, 600);

async function sendSerial(line) {
  try { await api("POST", "/api/serial/command", { line }); }
  catch (e) { toast(e.message, "err"); }
  pollSerial();
}
$("#serial-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const line = $("#serial-line").value.trim();
  if (line) { sendSerial(line); $("#serial-line").value = ""; }
});
$$(".quick [data-cmd]").forEach((b) => b.addEventListener("click", () => sendSerial(b.dataset.cmd)));

// ------------------------------------------------------------------ başlat
loadUsers().catch((e) => toast(e.message, "err"));
