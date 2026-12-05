// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Zeitraumwahl: Tag | Monat | Jahr | Zeitraum (von–bis), ‹ › für vorher/nachher,
// Kalender passend zum Zeitraum.
import { $, el, isoDate, parseIso, addDays, locale, t, MONTHS, MONTHS_LONG, WEEKDAYS } from "./util.js";
import { loadPrefs, savePrefs } from "./prefs.js";
import { holidays } from "./holidays.js";

// Knopf „zum aktuellen Zeitraum“: Beschriftung und vollständiger Text für Screenreader
const TODAY_LABELS = {
  day: ["Heute", "Heute"],
  month: ["Dieser", "Dieser Monat"],
  year: ["Dieses", "Dieses Jahr"],
  range: ["Bis heute", "Zeitraum bis heute"],
};
const DEFAULT_RANGE_DAYS = 7;
// früheres von zwei ISO-Daten (Text-Vergleich)
const earlier = (a, b) => (a.localeCompare(b) <= 0 ? a : b);

export class PeriodBar {
  constructor(onChange) {
    this.onChange = onChange;
    this.holidayState = ""; // Bundesland für die Feiertage im Kalender
    this.period = "day";
    this.anchor = isoDate(new Date());
    this.end = null; // nur beim frei gewählten Zeitraum
    this.info = null;
    this.firstYear = new Date().getFullYear();
    this.popYear = null;
    this.calMonth = null; // angezeigter Monat im Kalender des Zeitraums
    this.pending = null; // erster Klick im Kalender, das Ende fehlt noch
    this.readPrefs();
    this.readHash();
    this.bind();
    this.render();
  }

  // Ohne Adresse mit Datum startet die Seite mit der zuletzt gewählten Art (Tag, Monat, …)
  readPrefs() {
    const { period, rangeDays } = loadPrefs();
    if (!["day", "month", "year", "range"].includes(period)) return;
    this.period = period;
    if (period === "range") {
      const days = Number.isInteger(rangeDays) && rangeDays > 0 ? rangeDays : DEFAULT_RANGE_DAYS;
      this.end = this.anchor;
      this.anchor = addDays(this.anchor, 1 - days);
    }
  }

  readHash() {
    const m = /^#(day|month|year|range)\/(\d{4}-\d{2}-\d{2})(?:\/(\d{4}-\d{2}-\d{2}))?$/.exec(location.hash);
    if (!m || (m[1] === "range") !== Boolean(m[3])) return;
    [, this.period, this.anchor] = m;
    this.end = m[3] ?? null;
  }

  bind() {
    for (const b of document.querySelectorAll("[data-period]")) {
      b.addEventListener("click", () => this.choose(b.dataset.period));
    }
    $("prev").addEventListener("click", () => this.info && this.set(this.period, this.info.prev, this.info.prev_end));
    $("next").addEventListener("click", () => this.info?.has_next && this.set(this.period, this.info.next, this.info.next_end));
    $("today").addEventListener("click", () => this.today());
    window.addEventListener("hashchange", () => {
      this.readHash();
      this.render();
      this.onChange();
    });
    document.addEventListener("click", (ev) => {
      const pop = $("month-pop");
      const inside = ev.composedPath().includes(pop) || ev.target.id === "month-btn";
      if (!pop.hidden && !inside) this.closePop();
    });
  }

  closePop() {
    $("month-pop").hidden = true;
    this.pending = null; // halb gewählter Zeitraum verfällt
  }

  // Text des gewählten Zeitraums (für den Export)
  label() {
    const day = (iso) => parseIso(iso).toLocaleDateString(locale());
    const d = parseIso(this.anchor);
    if (this.period === "day") return t("Tag {}", day(this.anchor));
    if (this.period === "month") return t("Monat {} {}", MONTHS_LONG[d.getMonth()], d.getFullYear());
    if (this.period === "year") return t("Jahr {}", d.getFullYear());
    return t("Zeitraum {} – {}", day(this.anchor), day(this.end));
  }

  // Wechsel über die Knöpfe: ein Zeitraum startet mit dem bisher gezeigten Bereich
  choose(period) {
    if (period !== "range") return this.set(period, this.anchor);
    const today = isoDate(new Date());
    if (this.period === "day") return this.set("range", addDays(this.anchor, 1 - DEFAULT_RANGE_DAYS), this.anchor);
    const last = this.info?.last_day ?? this.anchor;
    return this.set("range", this.info?.anchor ?? this.anchor, earlier(last, today));
  }

  // „Heute“ bzw. beim Zeitraum: gleiche Länge, endet heute
  today() {
    const today = isoDate(new Date());
    if (this.period !== "range") return this.set(this.period, today);
    return this.set("range", addDays(today, 1 - (this.info?.days ?? DEFAULT_RANGE_DAYS)), today);
  }

  set(period, anchor, end = null) {
    const today = isoDate(new Date());
    this.period = period;
    this.anchor = earlier(anchor, today);
    this.end = null;
    let hash = `#${period}/${this.anchor}`;
    if (period === "range") {
      this.end = !end || end > today ? today : end;
      if (this.end < this.anchor) this.anchor = this.end;
      hash = `#range/${this.anchor}/${this.end}`;
    }
    history.replaceState(null, "", hash);
    const days = this.end ? Math.round((parseIso(this.end) - parseIso(this.anchor)) / 86_400_000) + 1 : null;
    savePrefs({ period, rangeDays: days });
    this.render();
    this.onChange();
  }

  // Wird nach jeder Antwort des Servers mit den Zeitraum-Kenndaten aufgerufen
  update(info, firstTs) {
    this.info = info;
    if (firstTs) this.firstYear = new Date(firstTs * 1000).getFullYear();
    $("next").disabled = !info.has_next;
    $("prev").disabled = firstTs != null && info.start <= firstTs;
    this.render();
  }

  render() {
    for (const b of document.querySelectorAll("[data-period]")) {
      b.setAttribute("aria-pressed", String(b.dataset.period === this.period));
    }
    const [label, full] = TODAY_LABELS[this.period];
    $("today").textContent = label;
    $("today").title = full;
    $("today").setAttribute("aria-label", full);
    const box = $("picker");
    box.replaceChildren();
    if (this.period === "day") box.append(this.dayPicker());
    else if (this.period === "month") box.append(this.monthButton());
    else if (this.period === "range") box.append(this.rangeButton());
    else box.append(this.yearPicker());
  }

  // Ein Knopf mit „von – bis“, der den Kalender öffnet
  rangeButton() {
    const day = (iso) => parseIso(iso).toLocaleDateString(locale());
    const btn = el("button", `${day(this.anchor)} – ${day(this.end)}`, {
      type: "button",
      id: "month-btn",
      class: "picker-btn",
      "aria-haspopup": "dialog",
    });
    btn.addEventListener("click", () => {
      const pop = $("month-pop");
      if (!pop.hidden) return this.closePop();
      this.pending = null;
      const last = parseIso(this.end);
      this.calMonth = new Date(last.getFullYear(), last.getMonth(), 1);
      this.renderRangePop();
      pop.hidden = false;
    });
    return btn;
  }

  // Kalender: erster Klick = Anfang, zweiter = Ende; Anfang und Ende kräftig, dazwischen hell
  renderRangePop() {
    const pop = $("month-pop");
    const today = isoDate(new Date());
    const first = this.calMonth;
    const head = el("div", null, { class: "pop-head" });
    const back = el("button", "‹", { type: "button", "aria-label": "Monat zurück" });
    const fwd = el("button", "›", { type: "button", "aria-label": "Monat vor" });
    fwd.disabled = isoDate(new Date(first.getFullYear(), first.getMonth() + 1, 1)) > today;
    back.addEventListener("click", () => this.moveCalendar(-1));
    fwd.addEventListener("click", () => this.moveCalendar(1));
    head.append(back, el("strong", `${MONTHS_LONG[first.getMonth()]} ${first.getFullYear()}`), fwd);

    const grid = el("div", null, { class: "cal-grid" });
    for (const name of WEEKDAYS) grid.append(el("span", name, { class: "cal-head" }));
    const offset = (first.getDay() + 6) % 7; // Woche beginnt am Montag
    for (let i = 0; i < offset; i += 1) grid.append(el("span"));
    const [lo, hi] = this.pending ? [this.pending, this.pending] : [this.anchor, this.end];
    const days = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
    const feiertage = holidays(first.getFullYear(), this.holidayState);
    for (let n = 1; n <= days; n += 1) {
      const iso = isoDate(new Date(first.getFullYear(), first.getMonth(), n));
      const classes = ["cal-day"];
      if (iso === lo) classes.push("cal-start");
      if (iso === hi) classes.push("cal-end");
      if (iso > lo && iso < hi) classes.push("cal-between");
      if (iso === today) classes.push("cal-today");
      const weekday = new Date(first.getFullYear(), first.getMonth(), n).getDay();
      if (weekday === 0 || weekday === 6) classes.push("cal-weekend");
      const holiday = feiertage.get(iso);
      if (holiday) classes.push("cal-holiday");
      const holidayName = holiday && t(holiday); // vor dem Zusammensetzen: das Ganze steht nicht im Katalog
      const btn = el("button", String(n), {
        type: "button",
        class: classes.join(" "),
        title: holidayName,
        "aria-label": holiday ? `${n}. ${holidayName}` : null,
      });
      btn.disabled = iso > today;
      btn.addEventListener("click", () => this.pickDay(iso));
      grid.append(btn);
    }
    const hint = this.pending ? "Jetzt das Ende wählen" : "Anfang wählen, dann Ende";
    const legend = el("p", "Sa/So hell hinterlegt, Feiertage rot", { class: "muted small cal-hint" });
    pop.replaceChildren(head, grid, el("p", hint, { class: "muted small cal-hint" }), legend);
  }

  moveCalendar(months) {
    this.calMonth = new Date(this.calMonth.getFullYear(), this.calMonth.getMonth() + months, 1);
    this.renderRangePop();
  }

  pickDay(iso) {
    if (!this.pending) {
      this.pending = iso;
      this.renderRangePop();
      return;
    }
    const [from, to] = [this.pending, iso].sort((a, b) => a.localeCompare(b));
    this.closePop();
    this.set("range", from, to);
  }

  dayPicker() {
    const input = el("input", null, { type: "date", max: isoDate(new Date()), "aria-label": "Tag wählen" });
    input.value = this.anchor;
    input.addEventListener("change", () => input.value && this.set("day", input.value));
    return input;
  }

  monthButton() {
    const d = parseIso(this.anchor);
    const btn = el("button", `${MONTHS_LONG[d.getMonth()]} ${d.getFullYear()}`, {
      type: "button",
      id: "month-btn",
      class: "picker-btn",
      "aria-haspopup": "dialog",
    });
    btn.addEventListener("click", () => {
      this.popYear = d.getFullYear();
      this.renderMonthPop();
      $("month-pop").hidden = !$("month-pop").hidden;
    });
    return btn;
  }

  renderMonthPop() {
    const pop = $("month-pop");
    pop.replaceChildren();
    const now = new Date();
    const head = el("div", null, { class: "pop-head" });
    const back = el("button", "‹", { type: "button", "aria-label": "Jahr zurück" });
    const fwd = el("button", "›", { type: "button", "aria-label": "Jahr vor" });
    back.disabled = this.popYear <= this.firstYear;
    fwd.disabled = this.popYear >= now.getFullYear();
    back.addEventListener("click", () => { this.popYear -= 1; this.renderMonthPop(); });
    fwd.addEventListener("click", () => { this.popYear += 1; this.renderMonthPop(); });
    head.append(back, el("strong", String(this.popYear)), fwd);
    const grid = el("div", null, { class: "month-grid" });
    const current = parseIso(this.anchor);
    MONTHS.forEach((name, i) => {
      const future = this.popYear === now.getFullYear() && i > now.getMonth();
      const active = this.popYear === current.getFullYear() && i === current.getMonth();
      const b = el("button", name, { type: "button", "aria-pressed": String(active) });
      b.disabled = future;
      b.addEventListener("click", () => {
        this.closePop();
        this.set("month", isoDate(new Date(this.popYear, i, 1)));
      });
      grid.append(b);
    });
    pop.append(head, grid);
  }

  yearPicker() {
    const select = el("select", null, { "aria-label": "Jahr wählen", class: "picker-btn" });
    const current = parseIso(this.anchor).getFullYear();
    for (let y = new Date().getFullYear(); y >= this.firstYear; y -= 1) {
      select.append(el("option", String(y), { value: String(y), selected: y === current }));
    }
    select.addEventListener("change", () => this.set("year", `${select.value}-01-01`));
    return select;
  }
}
