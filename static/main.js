// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Hauptansicht: lädt Zusammenfassung und Verlauf für den gewählten Zeitraum.
import { $, el, api, fmt, locale, language, t, userText } from "./util.js";
import { PeriodBar } from "./period.js";
import { SeriesChart } from "./charts.js";
import { Settings } from "./settings.js";
import { FlowView } from "./flow.js";
import { AlarmView } from "./alarms.js";
import { HelpView } from "./help.js";
import { loadPrefs, savePrefs } from "./prefs.js";
import { requireLogin } from "./auth.js";

const ENERGY_NAMES = {
  house: "Hausverbrauch",
  grid_import: "Netzbezug",
  grid_export: "Einspeisung",
  pv: "PV-Ertrag",
  bat_discharge: "Batterie entladen",
  bat_charge: "Batterie laden",
};

const LIVE_REFRESH_MS = 10_000;
const SERIES_REFRESH_MS = 60_000;

const state = { summary: null, uiLoaded: false, saveTimer: null, lastSeries: 0 };

const user = await requireLogin(); // ohne Anmeldung geht es hier nicht weiter

const period = new PeriodBar(() => void loadAll());
window.addEventListener("energie-system", (ev) => {
  period.holidayState = ev.detail.holiday_state ?? "";
});
api("/api/system")
  .then((cfg) => {
    period.holidayState = cfg.holiday_state ?? "";
  })
  .catch(() => {}); // Kalender zeigt dann nur bundesweite Feiertage
new HelpView();
const settings = new Settings(
  () => loadAll(),
  () => ({ query: query().toString(), label: period.label() }),
  user,
);
const flow = new FlowView(
  $("flow"),
  () => chart.visible,
  () => state.summary && renderSide(state.summary),
);
const chart = new SeriesChart({
  canvas: $("chart"),
  chips: $("chips"),
  table: $("chart-table"),
  toggleTable: $("toggle-table"),
  note: $("chart-note"),
  onVisibleChange: (visible) => {
    if (flow.data) flow.render(flow.data); // Ringfarben folgen den Farben im Verlauf
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(() => void api("/api/ui", { visible }).catch(showError), 400);
  },
});

function showError(err) {
  $("status").textContent = `Fehler: ${err.message}`;
}

function query() {
  const params = new URLSearchParams({ period: period.period, anchor: period.anchor });
  if (period.end) params.set("end", period.end);
  return params;
}

function energyKeys(data) {
  const kwh = data.energy?.kwh || {};
  return Object.keys(ENERGY_NAMES).filter((k) => k in kwh && (k !== "house" || kwh.house != null));
}

function catalog(data) {
  return [
    ...energyKeys(data).map((k) => ({ key: k, name: t(ENERGY_NAMES[k]), cat: "energy" })),
    ...data.groups.map((g) => ({ key: g.key, name: g.name, cat: "group" })),
    ...data.channels.filter((c) => c.kind === "main").map((c) => ({ key: c.key, name: t(c.name), cat: "main" })),
    ...data.channels.filter((c) => c.kind === "circuit").map((c) => ({ key: c.key, name: c.name, cat: "circuit" })),
  ];
}

// ---------------------------------------------------------------- Anzeige

function tile(label, value, sub) {
  const box = el("div", null, { class: "tile" });
  box.append(el("span", label, { class: "tile-label" }), el("strong", value, { class: "tile-value" }));
  if (sub) box.append(el("span", sub, { class: "tile-sub" }));
  return box;
}

// Hochrechnung bis Monats- oder Jahresende (nur für den laufenden Monat/das laufende Jahr)
function forecastTile(data) {
  const f = data.forecast;
  if (!f) return [];
  const sub = `ca. ${fmt.kwh(f.kwh)} · bei dem Tagesschnitt der ersten ${Math.round(f.days)} Tage`;
  return [tile(`Kosten bis ${f.until} (Hochrechnung)`, fmt.eur(f.cost), sub)];
}

function priceSub(data) {
  const e = data.energy;
  if (e?.mixed_price != null && e.price_mode === "mixed") {
    return t("Mischpreis {}/kWh", fmt.eur(e.mixed_price));
  }
  return data.price_changed ? t("Preiswechsel im Zeitraum berücksichtigt") : t("Preis {}/kWh", fmt.eur(data.price_now));
}

function energyTiles(data) {
  const e = data.energy;
  const tot = data.totals;
  const k = e.kwh;
  const outside = k.outside_vue == null ? "" : t("· außerhalb der Vue {}", fmt.kwh(k.outside_vue)).replace(/^/, " ");
  const since = e.since ? t("· erfasst ab {}", fmt.dateTime(e.since)).replace(/^/, " ") : "";
  const tiles = [
    tile("Hausverbrauch", fmt.kwh(k.house), `Vue ${fmt.kwh(tot.mains_kwh)}${outside}${since}`),
    tile("Kosten", fmt.eur(e.net_cost), t("Bezug {} − Einspeisung {}", fmt.eur(e.import_cost), fmt.eur(e.export_revenue))),
    ...forecastTile(data),
  ];
  if (data.is_now) {
    const exporting = (e.live.grid_export ?? 0) > (e.live.grid_import ?? 0);
    const gridText = exporting ? t("Einspeisung {}", fmt.w(e.live.grid_export)) : t("Bezug {}", fmt.w(e.live.grid_import));
    tiles.push(tile("Live", fmt.w(e.live.house), gridText));
  }
  const share = tot.mains_kwh > 0 ? tot.circuits_kwh / tot.mains_kwh : null;
  tiles.push(tile("In Kreisen erfasst", fmt.kwh(tot.circuits_kwh), t("{} der Vue · {}", fmt.pct(share), priceSub(data))));
  return tiles;
}

// Kachel: Überschrift oben links, darunter mittig die Kennzahl und rechts daneben Details oder Grafik
function splitTile(label, value, sub, side) {
  const box = el("div", null, { class: "tile tile-split" });
  const main = el("div", null, { class: "tile-main" });
  main.append(el("strong", value, { class: "tile-value" }));
  if (sub) main.append(el("span", sub, { class: "tile-sub" }));
  const aside = el("div", null, { class: "tile-side" });
  aside.append(...side);
  const body = el("div", null, { class: "tile-body" });
  body.append(main, aside);
  box.append(el("span", label, { class: "tile-label" }), body);
  return box;
}

// Kleine Zeile „Bezeichnung / Wert“ für die rechte Spalte
function sideFigure(label, value) {
  const box = el("div", null, { class: "side-figure" });
  box.append(el("span", label, { class: "tile-sub" }), el("strong", value));
  return box;
}

// Farbstufen des Höchststands (blass und schräg gestreift, damit er nicht wie der Live-Wert wirkt)
const SOC_LEVELS = [
  [60, "ok"],
  [30, "mid"],
  [15, "low"],
  [0, "crit"],
];
const socLevel = (pct) => SOC_LEVELS.find(([min]) => pct >= min)[1];

// Akku hochkant: Füllstand nach Ladestand; live mit Zustand darunter, sonst der Tageshöchststand
function batteryGauge(live, pct, isLive) {
  const soc = pct == null ? null : Math.min(Math.max(pct, 0), 100);
  const box = el("div", null, { class: "battery", role: "img", "aria-label": `${t(isLive ? "Ladestand" : "Höchststand")} ${fmt.pct(soc == null ? null : soc / 100)}` });
  const body = el("div", null, { class: "battery-body" });
  const fill = el("div", null, { class: "battery-fill" });
  fill.style.height = `${soc ?? 0}%`;
  body.append(fill);
  box.append(el("div", null, { class: "battery-cap" }), body);
  const charge = live.bat_charge ?? 0;
  const discharge = live.bat_discharge ?? 0;
  box.classList.toggle("charging", isLive && charge >= BAT_IDLE_W && charge > discharge);
  if (!isLive) box.classList.add("past", `lvl-${soc == null ? "none" : socLevel(soc)}`);
  const parts = [box];
  // Unter dem Akku immer eine Zeile (im Zeitraum leer), damit die Kachel nicht springt
  parts.push(el("span", isLive ? batteryState(charge, discharge) : NBSP, { class: "tile-sub battery-state" }));
  return parts;
}

const NBSP = "\u00a0"; // Platzhalter, hält die Zeile in der Höhe
const BAT_IDLE_W = 10; // darunter Messrauschen, kein echtes Laden/Entladen
function batteryState(charge, discharge) {
  if (charge >= BAT_IDLE_W && charge > discharge) return `lädt mit ${fmt.w(charge)}`;
  if (discharge >= BAT_IDLE_W) return `entlädt mit ${fmt.w(discharge)}`;
  return "Ruhe";
}

function peakText(peak) {
  if (!peak) return "keine Daten gespeichert";
  return peak.days > 1 ? "Ø Höchststand pro Tag" : "Höchststand";
}

const NUM2 = new Intl.NumberFormat(locale(), { maximumFractionDigits: 2 });

// „9,8 kWp · 3,2 kWh/kWp“, leer ohne eingetragene Anlagengröße
function pvPlantText(e) {
  const kwp = e.plant?.pv_kwp;
  if (kwp == null) return "";
  const yieldText = e.pv_yield == null ? "" : ` · ${NUM2.format(e.pv_yield)} kWh/kWp`;
  return `${NUM2.format(kwp)} kWp${yieldText}`;
}

// „10 kWh · 0,3 Zyklen“
function batteryPlantText(e) {
  const capacity = e.plant?.battery_kwh;
  if (capacity == null) return "";
  const cycles = e.battery_cycles == null ? "" : t(" · {} Zyklen", NUM2.format(e.battery_cycles));
  return `${NUM2.format(capacity)} kWh${cycles}`;
}

function batteryTile(data, isLive) {
  const e = data.energy;
  const pct = isLive ? e.live.soc : e.soc_peak?.pct;
  const sub = isLive ? "Aktuell" : peakText(e.soc_peak); // je eine Zeile, Live und Zeitraum gleich hoch
  const bat = splitTile("Batterie", pct == null ? "–" : fmt.pct(pct / 100), sub, batteryGauge(e.live, pct, isLive));
  bat.querySelector(".tile-main").append(
    sideFigure("geladen", fmt.kwh(e.kwh.bat_charge)),
    sideFigure("entladen", fmt.kwh(e.kwh.bat_discharge)),
    ...(batteryPlantText(e) ? [sideFigure("Kapazität", batteryPlantText(e))] : []),
    sideFigure("Wirkungsgrad", fmt.pct(e.battery_efficiency)), // immer da, damit die Kachel nicht springt
  );
  bat.classList.add("battery-tile");
  return bat;
}

// Kacheln neben dem Energiefluss
function sideTiles(data) {
  const e = data.energy;
  const k = e.kwh;
  const tiles = [];
  if ("pv" in k) {
    tiles.push(splitTile("PV-Ertrag", fmt.kwh(k.pv), pvPlantText(e), [sideFigure("Eigenverbrauch", fmt.pct(e.self_consumption))]));
  }
  tiles.push(
    splitTile("Autarkie", fmt.pct(e.autarky), "", [
      sideFigure("Netzbezug", fmt.kwh(k.grid_import)),
      sideFigure("Einspeisung", fmt.kwh(k.grid_export)),
    ]),
  );
  if ("bat_charge" in k) tiles.push(batteryTile(data, flow.live(data)));
  return tiles;
}

// Gleichmäßige Zeilen: so viele Spalten wie passen, aber verteilt (7 Kacheln → 4 + 3 statt 6 + 1)
const KPI_MIN_W = 170;
const KPI_GAP = 12;
function balanceKpis() {
  const box = $("kpis");
  const count = box.children.length;
  if (!count) return;
  const fit = Math.max(1, Math.floor((box.clientWidth + KPI_GAP) / (KPI_MIN_W + KPI_GAP)));
  const rows = Math.ceil(count / fit);
  box.style.setProperty("--kpi-cols", String(Math.ceil(count / rows)));
}
new ResizeObserver(balanceKpis).observe($("kpis"));

function renderSide(data) {
  $("flow-side").replaceChildren(...(data.energy?.roles.includes("grid") ? sideTiles(data) : []));
}

// Zählerstände des Netzzählers: Stand am Anfang und am Ende des gewählten Zeitraums
const METER_LABELS = { import: "Bezug", export: "Einspeisung" };

function renderMeters(data) {
  const meters = data.energy?.meters;
  $("meter-card").hidden = !meters;
  if (!meters) return;
  const rows = Object.entries(METER_LABELS)
    .filter(([key]) => key in meters)
    .map(([key, label]) => {
      const { start, end } = meters[key];
      const diff = start == null || end == null ? null : Math.max(end - start, 0);
      const row = el("tr");
      row.append(
        el("td", label),
        el("td", fmt.kwh(start), { class: "num" }),
        el("td", fmt.kwh(end), { class: "num" }),
        el("td", fmt.kwh(diff), { class: "num" }),
      );
      return row;
    });
  $("meters").replaceChildren(...rows);
}

function renderKpis(data) {
  $("kpis").replaceChildren(...kpiTiles(data));
  renderSide(data);
  renderMeters(data);
  balanceKpis();
}

// Ohne Gesamtwerte (Konto mit eingeschränktem Zugriff) nur die Summe der freigegebenen Kreise
function kpiTiles(data) {
  if (data.energy?.roles.includes("grid")) return energyTiles(data);
  if (!data.totals) return circuitTiles(data);
  const tot = data.totals;
  const share = tot.mains_kwh > 0 ? tot.circuits_kwh / tot.mains_kwh : null;
  const tiles = [
    tile("Verbrauch", fmt.kwh(tot.mains_kwh), "Summe der Hauptphasen"),
    tile("Kosten", fmt.eur(tot.mains_cost), priceSub(data)),
    ...forecastTile(data),
    tile("In Kreisen erfasst", fmt.kwh(tot.circuits_kwh), t("{} des Verbrauchs", fmt.pct(share))),
  ];
  if (data.is_now) tiles.splice(2, 0, tile("Live", fmt.w(tot.live_mains_w), "aktuelle Leistung"));
  return tiles;
}

function circuitTiles(data) {
  const circuits = data.channels.filter((c) => c.kind === "circuit");
  const kwh = circuits.reduce((sum, c) => sum + c.kwh, 0);
  return [tile("Freigegebene Kreise", fmt.kwh(kwh), t("{} Kreise", circuits.length))];
}

function shareBar(value, max) {
  const bar = el("span", null, { class: "bar" });
  bar.style.width = `${max > 0 ? Math.round((value / max) * 100) : 0}%`;
  return bar;
}

function renderGroups(data) {
  const body = $("groups");
  body.replaceChildren();
  if (!data.groups.length) {
    const tr = el("tr");
    const how = user.role !== "user" ? " Über Einrichtung → Gruppen." : "";
    tr.append(el("td", `Noch keine Gruppe angelegt.${how}`, { colspan: "5", class: "muted" }));
    body.append(tr);
    return;
  }
  const max = Math.max(...data.groups.map((g) => g.kwh));
  for (const g of [...data.groups].sort((a, b) => b.kwh - a.kwh)) {
    const name = el("td");
    name.append(userText(g.name, "strong"), shareBar(g.kwh, max));
    const tr = el("tr");
    tr.append(
      name,
      el("td", data.is_now ? fmt.w(g.live_w) : "–", { class: "num" }),
      el("td", fmt.kwh(g.kwh), { class: "num" }),
      el("td", fmt.eur(g.cost), { class: "num" }),
      el("td", g.alarm_w == null ? "–" : fmt.w(g.alarm_w), { class: "num" }),
    );
    body.append(tr);
  }
}

function line(label, value) {
  const row = el("div", null, { class: "line" });
  row.append(el("span", label), el("strong", value));
  return row;
}

function renderPhases(data) {
  // Hauptphasen gibt es nur mit der Freigabe der Gesamtwerte
  if (!data.phases) {
    $("phases").replaceChildren(el("p", t("Die Hauptphasen sind für dieses Konto nicht freigegeben."), { class: "muted" }));
    return;
  }
  const cards = data.phases.map((p) => {
    const card = el("article", null, { class: "card phase" });
    card.append(
      el("h3", `Hauptphase ${p.phase}`),
      line("Live", data.is_now ? fmt.w(p.live_w) : "–"),
      line("Verbrauch", fmt.kwh(p.mains_kwh)),
      line("Kosten", fmt.eur(p.mains_cost)),
      line("davon Kreise", fmt.kwh(p.circuits_kwh)),
      line("Nicht erfasst", fmt.kwh(p.rest_kwh)),
    );
    return card;
  });
  $("phases").replaceChildren(...cards);
}

// Sortierung der Kreisliste: Klick auf eine Spalte, erneuter Klick dreht die Richtung
const TEXT_COLUMNS = new Set(["name", "phase"]);
const sort = { col: "kwh", dir: "desc", ...loadPrefs().sort };

function compareBy(col) {
  if (TEXT_COLUMNS.has(col)) {
    return (a, b) => (a[col] || "").localeCompare(b[col] || "", language(), { numeric: true });
  }
  return (a, b) => (a[col] ?? -Infinity) - (b[col] ?? -Infinity);
}

function setupSorting() {
  for (const th of $("circuit-head").querySelectorAll("th[data-sort]")) {
    const btn = el("button", th.textContent, { type: "button", class: "sort" });
    btn.append(el("span", null, { class: "sort-mark", "aria-hidden": "true" }));
    btn.addEventListener("click", () => {
      const col = th.dataset.sort;
      if (sort.col === col) sort.dir = sort.dir === "asc" ? "desc" : "asc";
      else Object.assign(sort, { col, dir: TEXT_COLUMNS.has(col) ? "asc" : "desc" });
      savePrefs({ sort });
      if (state.summary) renderCircuits(state.summary);
    });
    th.replaceChildren(btn);
  }
}

function renderSortHeads() {
  for (const th of $("circuit-head").querySelectorAll("th[data-sort]")) {
    const mark = th.querySelector(".sort-mark");
    if (th.dataset.sort === sort.col) {
      th.setAttribute("aria-sort", sort.dir === "asc" ? "ascending" : "descending");
      mark.textContent = sort.dir === "asc" ? " ▲" : " ▼";
    } else {
      th.removeAttribute("aria-sort");
      mark.textContent = "";
    }
  }
}

function renderCircuits(data) {
  const cmp = compareBy(sort.col);
  const dir = sort.dir === "asc" ? 1 : -1;
  const circuits = data.channels.filter((c) => c.kind === "circuit").sort((a, b) => dir * cmp(a, b));
  renderSortHeads();
  const max = Math.max(0, ...circuits.map((c) => c.kwh));
  const body = $("circuits");
  body.replaceChildren();
  for (const c of circuits) {
    const name = el("td");
    name.append(userText(c.name), shareBar(c.kwh, max));
    const tr = el("tr");
    tr.append(
      name,
      el("td", c.phase || "–", { class: "phase-badge" }),
      el("td", data.is_now ? fmt.w(c.live_w) : "–", { class: "num" }),
      el("td", fmt.kwh(c.kwh), { class: "num" }),
      el("td", fmt.eur(c.cost), { class: "num" }),
    );
    body.append(tr);
  }
}

function renderStatus(data) {
  const since = data.first_ts ? `Daten seit ${fmt.dateTime(data.first_ts)}` : "noch keine Daten";
  const source = data.source ? ` · Quelle ${data.source}` : ""; // ohne Freigabe der Gesamtwerte fehlt die Quelle
  $("status").textContent = `Stand ${fmt.dateTime(data.updated)}${source} · ${since}`;
}

// ---------------------------------------------------------------- Laden

async function loadSummary() {
  const data = await api(`/api/summary?${query()}`);
  state.summary = data;
  period.update(data.period, data.first_ts);
  if (!state.uiLoaded) {
    const ui = await api("/api/ui");
    chart.setVisible(ui.visible, catalog(data));
    state.uiLoaded = true;
  }
  chart.setCatalog(catalog(data));
  settings.update(data);
  renderStatus(data);
  renderKpis(data);
  flow.render(data);
  renderGroups(data);
  renderPhases(data);
  renderCircuits(data);
}

async function loadSeries() {
  chart.render(await api(`/api/series?${query()}`));
  state.lastSeries = Date.now();
}

async function loadAll() {
  try {
    await loadSummary();
    await loadSeries();
  } catch (err) {
    showError(err);
  }
}

async function tick() {
  if (!state.summary?.is_now || document.hidden) return;
  try {
    await loadSummary();
    if (Date.now() - state.lastSeries >= SERIES_REFRESH_MS) await loadSeries();
  } catch (err) {
    showError(err);
  }
}

// Ansichten auf dem Handy (am PC blendet das CSS nichts aus)
const VIEWS = ["overview", "chart", "groups", "phases", "circuits", "alarms"];

function setView(name) {
  for (const sec of document.querySelectorAll("main > [data-view]")) {
    sec.classList.toggle("view-on", sec.dataset.view === name);
  }
  for (const btn of document.querySelectorAll("[data-view-btn]")) {
    if (btn.dataset.viewBtn === name) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  }
  savePrefs({ view: name });
  if (name === "chart") chart.chart?.resize();
  window.scrollTo(0, 0);
}

function setupViews() {
  for (const btn of document.querySelectorAll("[data-view-btn]")) {
    btn.addEventListener("click", () => setView(btn.dataset.viewBtn));
  }
  const { view } = loadPrefs();
  setView(VIEWS.includes(view) ? view : "overview");
}

// Einklappbare Karten; welche zu sind, merkt sich das Cookie
function readCollapsed() {
  const { collapsed } = loadPrefs();
  return new Set(Array.isArray(collapsed) ? collapsed : []);
}

// Auf dem Handy ist der Verlauf ein eigener Reiter, dort gibt es nichts einzuklappen
const MOBILE = window.matchMedia("(max-width: 640px)");

function setupCollapse() {
  const collapsed = readCollapsed();
  for (const btn of document.querySelectorAll("button.collapse")) {
    const id = btn.getAttribute("aria-controls");
    const apply = (open) => {
      btn.setAttribute("aria-expanded", String(open));
      $(id).hidden = !open;
    };
    apply(!collapsed.has(id));
    btn.addEventListener("click", () => {
      if (btn.hasAttribute("data-desktop-only") && MOBILE.matches) return;
      const open = btn.getAttribute("aria-expanded") !== "true";
      apply(open);
      if (open) collapsed.delete(id);
      else collapsed.add(id);
      savePrefs({ collapsed: [...collapsed] });
    });
  }
}

setupViews();
setupSorting();
setupCollapse();
new AlarmView(showError).start();
await loadAll();
setInterval(() => void tick(), LIVE_REFRESH_MS);
