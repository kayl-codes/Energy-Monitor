// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Verlaufsdiagramm: Tag als Linien (W), Monat/Jahr als Balken (kWh).
// Höchstens 8 Reihen; jede Reihe behält ihren Farbplatz, solange sie sichtbar ist.
/* global Chart */
import { el, fmt, locale, MONTHS, userText } from "./util.js";
import { loadPrefs, savePrefs } from "./prefs.js";

export const MAX_SERIES = 8;
const CATEGORIES = [
  ["energy", "Energie"],
  ["group", "Gruppen"],
  ["main", "Hauptphasen"],
  ["circuit", "Kreise"],
];

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

const HOURLY_HINT = "Für diesen Zeitraum liegen nur Stundenwerte vor (z. B. aus dem HA-Import).";
const TIME = { hour: "2-digit", minute: "2-digit" };
const DAY_MONTH = { day: "2-digit", month: "2-digit" };

// Beschriftung je Bucket; ein Zeitraum über mehrere Tage oder Jahre nennt Datum bzw. Jahr dazu
const DEFAULT_RESOLUTION = { day: "quarter", month: "day", year: "month" };

function bucketLabels(info, buckets) {
  const starts = buckets.slice(0, -1).map((ts) => new Date(ts * 1000));
  const multi = info.name === "range";
  const kind = info.resolution ?? DEFAULT_RESOLUTION[info.name];
  if (kind === "quarter") {
    return starts.map((d) =>
      multi && info.days > 1
        ? `${d.toLocaleDateString(locale(), DAY_MONTH)} ${d.toLocaleTimeString(locale(), TIME)}`
        : d.toLocaleTimeString(locale(), TIME),
    );
  }
  if (kind === "day") {
    return starts.map((d) => (multi ? d.toLocaleDateString(locale(), DAY_MONTH) : String(d.getDate())));
  }
  const years = new Set(starts.map((d) => d.getFullYear()));
  return starts.map((d) => (years.size > 1 ? `${MONTHS[d.getMonth()]} ${String(d.getFullYear()).slice(2)}` : MONTHS[d.getMonth()]));
}

export class SeriesChart {
  constructor({ canvas, chips, table, toggleTable, note, onVisibleChange }) {
    this.canvas = canvas;
    this.chips = chips;
    this.table = table;
    this.note = note;
    this.onVisibleChange = onVisibleChange;
    this.catalog = [];
    this.visible = {};
    this.data = null;
    this.chart = null;
    this.showTable = loadPrefs().table === true;
    toggleTable.setAttribute("aria-pressed", String(this.showTable));
    toggleTable.addEventListener("click", () => {
      this.showTable = !this.showTable;
      savePrefs({ table: this.showTable });
      toggleTable.setAttribute("aria-pressed", String(this.showTable));
      this.renderTable();
    });
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => this.redraw(true));
  }

  setCatalog(items) {
    this.catalog = items;
    const known = new Set(items.map((i) => i.key));
    const kept = Object.fromEntries(Object.entries(this.visible).filter(([k]) => known.has(k)));
    if (Object.keys(kept).length !== Object.keys(this.visible).length) {
      this.visible = kept;
      this.onVisibleChange(this.visible);
    }
    this.renderChips();
  }

  setVisible(map, items) {
    if (map && Object.keys(map).length) {
      this.visible = { ...map };
    } else {
      // Standard: Gruppen, dann Hauptphasen, bis 8 Plätze belegt sind
      const defaults = [...items.filter((i) => i.cat === "group"), ...items.filter((i) => i.cat === "main")];
      this.visible = Object.fromEntries(defaults.slice(0, MAX_SERIES).map((i, slot) => [i.key, slot]));
    }
  }

  toggle(key) {
    if (key in this.visible) {
      delete this.visible[key];
    } else {
      const used = new Set(Object.values(this.visible));
      const free = [...new Array(MAX_SERIES).keys()].find((s) => !used.has(s));
      if (free === undefined) {
        this.note.textContent = `Höchstens ${MAX_SERIES} Reihen gleichzeitig. Bitte erst eine ausblenden.`;
        this.note.classList.remove("info");
        return;
      }
      this.visible[key] = free;
    }
    this.showHint();
    this.onVisibleChange(this.visible);
    this.renderChips();
    this.redraw(false);
  }

  renderChips() {
    this.chips.replaceChildren();
    for (const [cat, label] of CATEGORIES) {
      const items = this.catalog.filter((i) => i.cat === cat);
      if (!items.length) continue;
      const row = el("div", null, { class: "chip-row" });
      row.append(el("span", label, { class: "chip-label" }));
      for (const item of items) {
        const on = item.key in this.visible;
        const chip = el("button", null, { type: "button", class: "chip", "aria-pressed": String(on) });
        const dot = el("span", null, { class: "chip-dot" });
        if (on) dot.style.background = `var(--s${this.visible[item.key]})`;
        chip.append(dot, userText(item.name)); // Hauptleitungen sind schon durch t() gelaufen
        chip.addEventListener("click", () => this.toggle(item.key));
        row.append(chip);
      }
      this.chips.append(row);
    }
  }

  render(data) {
    this.data = data;
    this.showHint();
    this.redraw(false);
  }

  // Hinweis unter den Filtern: nur Stundenwerte vorhanden (z. B. aus dem HA-Import)
  showHint() {
    this.note.textContent = this.data?.coarse ? HOURLY_HINT : "";
    this.note.classList.add("info");
  }

  datasets() {
    const { unit } = this.data.period;
    const names = Object.fromEntries(this.catalog.map((i) => [i.key, i.name]));
    return Object.entries(this.visible)
      .filter(([key]) => this.data.series[key])
      .sort((a, b) => a[1] - b[1])
      .map(([key, slot]) => {
        const s = this.data.series[key];
        const color = cssVar(`--s${slot}`);
        return {
          label: names[key] || key,
          data: unit === "W" ? s.w : s.kwh,
          kwh: s.kwh,
          cost: s.cost,
          borderColor: color,
          backgroundColor: color,
          borderWidth: 2,
          pointRadius: 0,
          pointHoverRadius: 4,
          borderRadius: 4,
          tension: 0.2,
          spanGaps: false,
        };
      });
  }

  options(unit) {
    const ink = cssVar("--muted");
    const grid = cssVar("--grid");
    return {
      responsive: true,
      locale: locale(),
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: true, position: "bottom", labels: { color: ink, boxWidth: 10, boxHeight: 10 } },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const i = ctx.dataIndex;
              const ds = ctx.dataset;
              const main = unit === "W" ? fmt.w(ctx.parsed.y) : fmt.kwh(ctx.parsed.y);
              const extra = unit === "W" ? ` · ${fmt.kwh(ds.kwh[i])}` : "";
              const cost = ds.cost ? ` · ${fmt.eur(ds.cost[i])}` : ""; // ohne Gesamtwerte fehlen die Kosten
              return `${ds.label}: ${main}${extra}${cost}`;
            },
          },
        },
      },
      scales: {
        x: { ticks: { color: ink, maxRotation: 0, autoSkipPadding: 12 }, grid: { display: false } },
        y: {
          beginAtZero: true,
          ticks: { color: ink },
          grid: { color: grid },
          title: { display: true, text: unit, color: ink },
        },
      },
    };
  }

  redraw(themeChanged) {
    if (!this.data) return;
    const { unit } = this.data.period;
    const type = unit === "W" ? "line" : "bar";
    const labels = bucketLabels(this.data.period, this.data.buckets);
    const datasets = this.datasets();
    if (this.chart && (this.chart.config.type !== type || themeChanged)) {
      this.chart.destroy();
      this.chart = null;
    }
    if (this.chart) {
      this.chart.data.labels = labels;
      this.chart.data.datasets = datasets;
      this.chart.options = this.options(unit);
      this.chart.update();
    } else {
      this.chart = new Chart(this.canvas, { type, data: { labels, datasets }, options: this.options(unit) });
    }
    this.renderTable();
  }

  renderTable() {
    this.table.hidden = !this.showTable;
    if (!this.showTable || !this.data) return;
    const { unit } = this.data.period;
    const labels = bucketLabels(this.data.period, this.data.buckets);
    const datasets = this.datasets();
    const thead = el("thead");
    const head = el("tr");
    head.append(el("th", "Zeit"), ...datasets.map((d) => el("th", d.label, { class: "num", translate: "no" })));
    thead.append(head);
    const tbody = el("tbody");
    labels.forEach((label, i) => {
      const tr = el("tr");
      tr.append(el("td", label));
      for (const d of datasets) {
        tr.append(el("td", unit === "W" ? fmt.w(d.data[i]) : fmt.kwh(d.data[i]), { class: "num" }));
      }
      tbody.append(tr);
    });
    this.table.replaceChildren(el("table"));
    this.table.firstChild.append(thead, tbody);
  }
}
