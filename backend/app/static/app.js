"use strict";

const $ = (s) => document.querySelector(s);
const KINDS = { flood: "💧 Flood", intrusion: "🚨 Intrusion" };
const LED_LABEL = { on: "On", off: "Off", blink: "Blink" };
const STATUS = {
  queued: ["queued", ""], sent: ["sent", "warn"],
  delivered: ["delivered", "ok"], failed: ["failed", "bad"],
};

const fmtTime = (iso) => new Date(iso).toLocaleString("en-GB", {
  day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const fmt = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));

function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = text;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), 5000);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401) { location.href = "/login"; throw new Error("unauthenticated"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data?.detail?.message || data?.detail || res.statusText);
    err.data = data?.detail;
    throw err;
  }
  return data;
}

/* ---------------------------------------------------------------- status */
let lastStatus = null;
function renderStatus(s) {
  lastStatus = s;
  $("#status-dot").className = `dot ${s.online ? "ok" : "bad"}`;
  $("#status-text").textContent = s.online
    ? "online"
    : s.last_seen ? `offline · last seen ${fmtTime(s.last_seen)}` : "offline";
  $("#fw").textContent = s.firmware ? `⚙️ fw ${s.firmware}` : "";
  $("#fw").hidden = !s.firmware;
  renderLed(s.led);
  if (s.telemetry && s.telemetry.ts) renderTiles(s.telemetry, false);
}

function renderLed(mode) {
  const chip = $("#led-state");
  chip.textContent = LED_LABEL[mode] || "unknown";
  chip.className = `pill ${mode === "on" ? "ok" : mode === "blink" ? "warn" : ""}`;
  $("#bulb").dataset.mode = mode || "";
  document.querySelectorAll("#led button").forEach((b) =>
    b.setAttribute("aria-pressed", b.dataset.mode === mode));
}

/* ----------------------------------------------------------------- tiles */
function renderTiles(t, animate = true) {
  const set = (id, v) => {
    const el = $(id);
    el.textContent = v;
    if (animate) {
      const tile = el.closest(".tile");
      tile.classList.remove("flash-update"); void tile.offsetWidth; tile.classList.add("flash-update");
    }
  };
  set("#t-temp", fmt(t.temperature));
  set("#t-hum", fmt(t.humidity));
  set("#t-water", fmt(t.water_level, 0));
  $("#t-rssi").textContent = fmt(t.rssi, 0);
  if (t.ts) $("#last-update").textContent = fmtTime(t.ts);
  drawGauges(t);
  renderComfort(t.temperature, t.humidity);
}

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const WATER_FLOOD = 200;  // same threshold as the UNO firmware

function drawGauges(t) {
  // thermometer tube: inner column from y=120 (empty) up to y=14 (full), 0..40 °C
  const tf = t.temperature == null ? 0 : clamp01(t.temperature / 40);
  const h = tf * 106;
  $("#thermo-fill").setAttribute("y", 120 - h);
  $("#thermo-fill").setAttribute("height", h);
  // drop: water surface from y=116 (empty) to y=8 (full)
  const hf = t.humidity == null ? 0 : clamp01(t.humidity / 100);
  $("#drop-fill").setAttribute("y", 116 - hf * 108);
  // water sensor bar
  const bar = $("#water-bar");
  const w = t.water_level == null ? 0 : clamp01(t.water_level / 1023);
  bar.style.width = `${w * 100}%`;
  bar.toggleAttribute("data-zero", w === 0);
  $("#water-state").textContent = t.water_level == null ? "No data"
    : t.water_level > WATER_FLOOD ? "💦 Water detected!" : "✅ Dry";
}

function renderComfort(temp, hum) {
  let word = "–", text = "Waiting for sensor data.", face = "🤔";
  if (temp != null && hum != null) {
    if (temp > 27) [word, text, face] = ["Too hot", "It's warm in here, air out the room.", "🥵"];
    else if (temp < 18) [word, text, face] = ["Chilly", "The room is rather cold.", "🥶"];
    else if (hum > 65) [word, text, face] = ["Humid", "Humidity is high.", "😓"];
    else if (hum < 30) [word, text, face] = ["Dry", "The air is rather dry.", "😐"];
    else [word, text, face] = ["Comfortable", "Temperature and humidity are just right.", "😊"];
  }
  $("#comfort-word").textContent = word;
  $("#comfort-text").textContent = text;
  $("#comfort-face").textContent = face;
}

function renderStats(rows) {
  const span = (key) => {
    const v = rows.map((r) => r[key]).filter((x) => x != null);
    return v.length ? `min ${fmt(Math.min(...v))} · max ${fmt(Math.max(...v))}` : "min – · max –";
  };
  $("#temp-stats").textContent = span("temperature");
  $("#hum-stats").textContent = span("humidity");
  $("#samples").textContent = `${rows.length} readings`;
  $("#range-label").textContent = rangeHours === 168 ? "last 7 days" : `last ${rangeHours}h`;
}

/* ----------------------------------------------------------------- chart */
let chart, rangeHours = 6;
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

function initChart() {
  if (!window.Chart) return;
  Chart.defaults.color = css("--muted");
  Chart.defaults.borderColor = "rgba(43,42,58,.12)";
  Chart.defaults.font.family = "Nunito, system-ui, sans-serif";
  Chart.defaults.font.size = 13;
  const ink = css("--ink");
  chart = new Chart($("#chart"), {
    type: "line",
    data: { datasets: [
      { label: "Temperature °C", data: [], yAxisID: "y", tension: .4, borderWidth: 3,
        borderColor: ink, backgroundColor: "rgba(239,138,94,.45)", fill: "start",
        pointRadius: 3.5, pointBackgroundColor: css("--peach-deep"), pointBorderColor: ink, pointBorderWidth: 2 },
      { label: "Humidity %", data: [], yAxisID: "y1", tension: .4, borderWidth: 3, borderDash: [8, 6],
        borderColor: css("--blue-deep"), backgroundColor: css("--blue-deep"), pointRadius: 0 },
    ] },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { type: "linear", ticks: { maxTicksLimit: 8, callback: (v) => new Date(v).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) } },
        y: { position: "left", title: { display: true, text: "°C" } },
        y1: { position: "right", title: { display: true, text: "%" }, grid: { drawOnChartArea: false } },
      },
      plugins: {
        legend: { position: "bottom", labels: { usePointStyle: true, boxHeight: 8, font: { weight: 700 } } },
        tooltip: { callbacks: { title: (items) => fmtTime(items[0].parsed.x) } },
      },
    },
  });
}

async function loadHistory() {
  if (!chart) return;
  const rows = await api(`/api/telemetry?hours=${rangeHours}`);
  chart.data.datasets[0].data = rows.map((r) => ({ x: Date.parse(r.ts), y: r.temperature }));
  chart.data.datasets[1].data = rows.map((r) => ({ x: Date.parse(r.ts), y: r.humidity }));
  // many points: drop the dots, keep the line readable
  chart.data.datasets[0].pointRadius = rows.length > 60 ? 0 : 3.5;
  chart.update();
  renderStats(rows);
}

function pushPoint(t) {
  if (!chart) return;
  const x = Date.parse(t.ts), cutoff = Date.now() - rangeHours * 3600e3;
  for (const [i, key] of [[0, "temperature"], [1, "humidity"]]) {
    const ds = chart.data.datasets[i].data;
    ds.push({ x, y: t[key] });
    while (ds.length && ds[0].x < cutoff) ds.shift();
  }
  chart.update("none");
}

/* ----------------------------------------------------------------- lists */
const alerts = new Map();
function renderAlerts() {
  const ul = $("#alerts");
  ul.replaceChildren();
  const items = [...alerts.values()].sort((a, b) => b.id - a.id).slice(0, 50);
  if (!items.length) ul.innerHTML = '<li class="empty">No alerts 🎉</li>';
  for (const a of items) {
    const li = document.createElement("li");
    if (!a.acknowledged_at) li.className = "unacked";
    const label = document.createElement("span");
    label.className = "grow";
    label.textContent = KINDS[a.kind] || a.kind;
    if (a.value != null) label.textContent += ` (level ${a.value})`;
    if (a.emailed) label.title = "Email sent";
    const time = document.createElement("time");
    time.textContent = fmtTime(a.ts);
    li.append(label, time);
    if (!a.acknowledged_at) {
      const btn = document.createElement("button");
      btn.className = "btn small";
      btn.textContent = "Acknowledge";
      btn.onclick = () => api(`/api/alerts/${a.id}/ack`, { method: "POST" }).catch((e) => toast(e.message, "bad"));
      li.append(btn);
    }
    ul.append(li);
  }
  const open = items.filter((a) => !a.acknowledged_at).length;
  $("#alert-count").textContent = `${open} unacknowledged`;
  $("#alert-count").className = "pill bad";
  $("#alert-count").hidden = !open;
}

const commands = new Map();
function renderCommands() {
  const ul = $("#commands");
  ul.replaceChildren();
  const items = [...commands.values()].sort((a, b) => b.id - a.id).slice(0, 50);
  if (!items.length) ul.innerHTML = '<li class="empty">No messages sent yet</li>';
  for (const c of items) {
    const li = document.createElement("li");
    const text = document.createElement("span");
    text.className = "grow";
    text.textContent = c.kind === "led" ? `LED → ${LED_LABEL[JSON.parse(c.payload).mode]}` : c.payload;
    const [label, cls] = STATUS[c.status] || [c.status, ""];
    const chip = document.createElement("span");
    chip.className = `pill ${cls}`;
    chip.textContent = label;
    if (c.error) chip.title = c.error;
    const time = document.createElement("time");
    time.textContent = fmtTime(c.created_at);
    li.append(text, chip, time);
    ul.append(li);
  }
}

/* --------------------------------------------------------------- actions */
document.querySelectorAll("#led button").forEach((btn) => btn.addEventListener("click", async () => {
  const all = document.querySelectorAll("#led button");
  all.forEach((b) => (b.disabled = true));
  try {
    await api("/api/led", { method: "POST", body: { mode: btn.dataset.mode } });
  } catch (e) {
    toast(`LED: ${e.message}`, "bad");
  } finally {
    all.forEach((b) => (b.disabled = false));
  }
}));

$("#msg-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = $("#msg-text");
  const text = input.value.trim();
  if (!text) return;
  try {
    await api("/api/messages", { method: "POST", body: { text } });
    input.value = "";
  } catch (e) {
    toast(`Message: ${e.message}`, "bad");
  }
});

document.querySelectorAll("#range button").forEach((btn) => btn.addEventListener("click", () => {
  document.querySelectorAll("#range button").forEach((b) => b.setAttribute("aria-pressed", b === btn));
  rangeHours = Number(btn.dataset.h);
  loadHistory();
}));

document.querySelectorAll("[data-sim]").forEach((btn) => btn.addEventListener("click", () =>
  api(`/api/simulator/${btn.dataset.sim}`, { method: "POST" })));

/* ------------------------------------------------------------- live feed */
let retry = 1000;
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws`);
  let ping;
  ws.onopen = () => {
    retry = 1000;
    ping = setInterval(() => ws.readyState === 1 && ws.send("ping"), 25000);
    // Catch up on anything missed while disconnected.
    loadHistory(); loadLists();
  };
  ws.onmessage = (ev) => {
    const { event, data } = JSON.parse(ev.data);
    if (event === "status") renderStatus(data);
    else if (event === "telemetry") { renderTiles(data); pushPoint(data); }
    else if (event === "alert") {
      const isNew = !alerts.has(data.id);
      alerts.set(data.id, data); renderAlerts();
      if (isNew) {
        toast(`${KINDS[data.kind] || data.kind} detected!`, "bad");
        if (window.Notification?.permission === "granted") new Notification("Smart Monitor", { body: KINDS[data.kind] });
      }
    } else if (event === "command") {
      commands.set(data.id, data); renderCommands();
      if (data.kind === "message" && data.status === "delivered") toast("Message delivered ✓", "ok");
    }
  };
  ws.onclose = (ev) => {
    clearInterval(ping);
    if (ev.code === 4401) { location.href = "/login"; return; }
    $("#status-dot").className = "dot";
    $("#status-text").textContent = "reconnecting…";
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 30000);
  };
}

async function loadLists() {
  const [a, c] = await Promise.all([api("/api/alerts"), api("/api/commands")]);
  alerts.clear(); a.forEach((x) => alerts.set(x.id, x)); renderAlerts();
  commands.clear(); c.forEach((x) => commands.set(x.id, x)); renderCommands();
}

initChart();
connect();
if ("Notification" in window && Notification.permission === "default") {
  document.addEventListener("click", () => Notification.requestPermission(), { once: true });
}
