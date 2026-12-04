// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Energiefluss wie die HA-Energieverteilung: Netz, PV, Batterie und Haus als Kreise,
// Linien mit laufenden Punkten je Fluss. Live in W oder für den Zeitraum in kWh.
import { fmt, locale } from "./util.js";
import { loadPrefs, savePrefs } from "./prefs.js";

const NS = "http://www.w3.org/2000/svg";
const R = 40;
const LABEL_DY = -27; // Überschrift: fester Platz oben im Kreis
const LINE_H = 13; // Zeilenabstand der Werte
const TALL_SHIFT = 6; // dreizeilige Werte (Batterie) rücken von der Überschrift ab
const VIEWBOX = "-2 -2 326 306"; // Platz für die Ringe um Haus und Batterie
const NODES = {
  pv: { x: 160, y: 45, label: "PV", color: "var(--s3)" },
  grid: { x: 45, y: 150, label: "Netz", color: "var(--s0)" },
  house: { x: 275, y: 150, label: "Haus", color: "var(--ink)" },
  battery: { x: 160, y: 255, label: "Batterie", color: "var(--s4)" },
};
// Flüsse: Schlüssel aus /api/summary energy.flows_*, Pfad, Farbe, benötigte Rollen
const FLOWS = [
  ["grid_house", "M 79 150 L 241 150", "var(--s0)", ["grid"]],
  ["pv_house", "M 172 77 C 178 128, 205 146, 241 148", "var(--s3)", ["pv"]],
  ["pv_grid", "M 148 77 C 142 128, 115 146, 79 148", "var(--s6)", ["pv", "grid"]],
  ["pv_battery", "M 160 79 L 160 221", "var(--s3)", ["pv", "battery"]],
  ["battery_house", "M 172 223 C 178 172, 205 154, 241 152", "var(--s4)", ["battery"]],
  ["grid_battery", "M 79 152 C 115 154, 142 172, 148 223", "var(--s0)", ["grid", "battery"]],
  ["battery_grid", "M 148 223 C 142 172, 115 154, 79 152", "var(--s6)", ["grid", "battery"]],
];
const SLOTS = 8;
const REST_COLOR = "var(--muted)";
const REST_LABEL = "Außerhalb der Gruppen";

function svg(tag, attrs = {}, text = null) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text != null) node.textContent = text;
  return node;
}

// Kurze Zahlen für die Kreise: drei gültige Stellen, ab 1000 die nächste Einheit
// (1.954,21 kWh → 1,95 MWh), damit nichts über den Rand ragt
function fractionDigits(abs) {
  if (abs < 10) return 2;
  if (abs < 100) return 1;
  return 0;
}

function short(value, units) {
  if (value == null || !Number.isFinite(value)) return "–";
  let [scaled, unit] = [value, units[0]];
  for (let i = 1; i < units.length && Math.abs(scaled) >= 1000; i++) {
    scaled /= 1000;
    unit = units[i];
  }
  const digits = unit === "W" ? 0 : fractionDigits(Math.abs(scaled));
  return `${scaled.toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits })} ${unit}`;
}

const shortPower = (w) => short(w, ["W", "kW", "MW"]);
const shortEnergy = (kwh) => short(kwh, ["kWh", "MWh", "GWh"]);

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Je stärker der Fluss, desto schneller die Punkte (Sekunden pro Durchlauf)
function duration(watts) {
  return Math.max(1.2, 6 - 1.5 * Math.log10(Math.max(watts, 1))).toFixed(2);
}

// Linien und laufende Punkte für alle Flüsse, deren Rollen konfiguriert sind
function flowLines(flows, roles, toWatts) {
  const out = [];
  for (const [key, path, color, needs] of FLOWS) {
    if (!needs.every((r) => roles.has(r))) continue;
    const value = flows?.[key] ?? 0;
    out.push(svg("path", { d: path, class: "flow-line", stroke: color, opacity: value > 0 ? 1 : 0.25 }));
    if (value > 0 && !reducedMotion()) {
      const dot = svg("circle", { r: 3.5, fill: color });
      dot.append(svg("animateMotion", { dur: `${duration(toWatts(value))}s`, repeatCount: "indefinite", path }));
      out.push(dot);
    }
  }
  return out;
}

export class FlowView {
  // slotsOf: liefert die Farbplätze des Verlaufs ({key: slot}), damit eine Gruppe überall gleich aussieht
  // onMode: wird nach jedem Wechsel Live/Zeitraum gerufen (die Kacheln daneben folgen dem Modus)
  constructor(box, slotsOf = () => ({}), onMode = () => {}) {
    this.box = box;
    this.slotsOf = slotsOf;
    this.onMode = onMode;
    this.colors = [];
    this.mode = loadPrefs().flow === "period" ? "period" : "live";
    this.data = null;
    const buttons = [...document.querySelectorAll("[data-flow]")];
    for (const o of buttons) o.setAttribute("aria-pressed", String(o.dataset.flow === this.mode));
    for (const b of buttons) {
      b.addEventListener("click", () => {
        this.mode = b.dataset.flow;
        savePrefs({ flow: this.mode });
        for (const o of buttons) o.setAttribute("aria-pressed", String(o === b));
        this.render(this.data);
        this.onMode();
      });
    }
  }

  // Live-Werte gibt es nur für den heutigen Tag; jeder andere Zeitraum zeigt seine kWh
  isToday(data) {
    return Boolean(data?.is_now) && data.period?.name === "day";
  }

  // Zeigt der Fluss gerade Live-Werte?
  live(data) {
    return this.mode === "live" && this.isToday(data);
  }

  render(data) {
    this.data = data;
    const energy = data?.energy;
    const card = this.box.closest(".card");
    card.hidden = !energy?.roles.includes("grid");
    if (card.hidden) return;
    card.querySelector(".small-seg").hidden = !this.isToday(data); // Live/Zeitraum nur für heute
    const live = this.live(data);
    const flows = live ? energy.flows_w : energy.flows_kwh;
    const values = live ? energy.live : energy.kwh;
    const format = live ? shortPower : shortEnergy;
    const toWatts = live ? (v) => v : (v) => v * 1000;
    const roles = new Set([...energy.roles, "house"]);
    this.colors = this.groupColors(data.groups);

    const root = svg("svg", { viewBox: VIEWBOX, role: "img", "aria-label": this.describe(flows, format) });
    root.append(...flowLines(flows, roles, toWatts));
    for (const [role, node] of Object.entries(NODES)) {
      if (roles.has(role)) root.append(this.node(role, node, values, format, data));
    }
    this.box.replaceChildren(root, this.legend(data, live));
  }

  node(role, n, values, format, data) {
    const g = svg("g");
    g.append(svg("circle", { cx: n.x, cy: n.y, r: R, class: "flow-node", stroke: n.color }));
    if (role === "house") this.groupRing(g, n, data, values);
    const soc = this.soc(data);
    if (role === "battery" && soc != null) this.socRing(g, n, soc, !this.live(data));
    // Überschrift immer oben im Kreis, die Werte als Block um die Kreismitte
    const lines = this.nodeLines(role, values, format, data);
    g.append(svg("text", { x: n.x, y: n.y + LABEL_DY, class: "flow-label" }, n.label));
    lines.forEach((text, i) => {
      const dy = (i - (lines.length - 1) / 2) * LINE_H + (lines.length > 2 ? TALL_SHIFT : 0);
      g.append(svg("text", { x: n.x, y: n.y + dy, class: "flow-value" }, text));
    });
    return g;
  }

  nodeLines(role, values, format, data) {
    switch (role) {
      case "grid":
        return [`↓ ${format(values.grid_import)}`, `↑ ${format(values.grid_export)}`];
      case "pv":
        return [format(values.pv)];
      case "battery": {
        const soc = this.soc(data);
        const lines = [`↑ ${format(values.bat_discharge)}`, `↓ ${format(values.bat_charge)}`];
        return soc == null ? lines : [...lines, fmt.pct(soc / 100)];
      }
      default:
        return [format(values.house)];
    }
  }

  // Ladestand: live der aktuelle, sonst der (durchschnittliche) Tageshöchststand des Zeitraums
  soc(data) {
    return this.live(data) ? data.energy.live.soc : data.energy.soc_peak?.pct;
  }

  socRing(g, n, soc, past) {
    const circ = 2 * Math.PI * (R + 5);
    const share = Math.min(Math.max(soc / 100, 0), 1);
    g.append(
      svg("circle", {
        cx: n.x,
        cy: n.y,
        r: R + 5,
        class: past ? "flow-ring past" : "flow-ring",
        stroke: n.color,
        "stroke-dasharray": `${circ * share} ${circ}`,
        transform: `rotate(-90 ${n.x} ${n.y})`,
      }),
    );
  }

  // Ring um das Haus: Anteile der Gruppen am Hausverbrauch, der Rest (Kreise ohne Gruppe,
  // nicht erfasst, außerhalb der Vue) grau
  groupRing(g, n, data, values) {
    const live = this.live(data);
    const total = values.house;
    if (!total) return;
    const circ = 2 * Math.PI * (R + 5);
    let offset = 0;
    const segment = (value, color) => {
      const len = circ * Math.min(value / total, 1 - offset / circ);
      if (len < 1) return; // Rundungsreste nicht als Punkt zeichnen
      g.append(
        svg("circle", {
          cx: n.x,
          cy: n.y,
          r: R + 5,
          class: "flow-ring",
          stroke: color,
          "stroke-dasharray": `${Math.max(len - 2, 0)} ${circ}`,
          "stroke-dashoffset": -offset,
          transform: `rotate(-90 ${n.x} ${n.y})`,
        }),
      );
      offset += len;
    };
    data.groups.forEach((grp, i) => {
      const value = live ? grp.live_w : grp.kwh;
      if (value > 0) segment(value, this.colors[i]);
    });
    segment(total * (1 - offset / circ), REST_COLOR);
  }

  // Im Verlauf sichtbare Gruppen behalten ihre Farbe, die übrigen bekommen freie Plätze
  groupColors(groups) {
    const visible = this.slotsOf() ?? {};
    const used = new Set(Object.values(visible));
    const free = Array.from({ length: SLOTS }, (_, i) => i).filter((i) => !used.has(i));
    return groups.map((g, i) => `var(--s${visible[g.key] ?? free.shift() ?? i % SLOTS})`);
  }

  legend(data, live) {
    const box = document.createElement("div");
    box.className = "flow-legend";
    const entries = data.groups.map((grp, i) => [grp.name, this.colors[i], true]);
    for (const [name, color, own] of [...entries, [REST_LABEL, REST_COLOR, false]]) {
      const item = document.createElement("span");
      if (own) item.setAttribute("translate", "no"); // Gruppenname, nicht der Text „Außerhalb der Gruppen“
      const dot = document.createElement("span");
      dot.className = "chip-dot";
      dot.style.background = color;
      dot.style.borderColor = "transparent";
      item.append(dot, ` ${name}`);
      box.append(item);
    }
    if (!this.isToday(data)) {
      const note = document.createElement("span");
      note.className = "muted";
      note.textContent = "Zeitraum: Werte in kWh";
      box.append(note);
    }
    return box;
  }

  describe(flows, format) {
    if (!flows) return "Energiefluss: keine aktuellen Werte";
    return `Energiefluss: Haus ${format(flows.house)}, aus PV ${format(flows.pv_house)}, aus Netz ${format(flows.grid_house)}, aus Batterie ${format(flows.battery_house)}`;
  }
}
