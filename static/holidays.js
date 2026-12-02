// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Gesetzliche Feiertage in Deutschland: bundesweit und je Bundesland (für den Kalender).
// Regional nur in Teilen geltende Tage (z. B. Mariä Himmelfahrt in Bayern) fehlen bewusst.

export const STATES = [
  ["", "Nur bundesweite Feiertage"],
  ["BW", "Baden-Württemberg"],
  ["BY", "Bayern"],
  ["BE", "Berlin"],
  ["BB", "Brandenburg"],
  ["HB", "Bremen"],
  ["HH", "Hamburg"],
  ["HE", "Hessen"],
  ["MV", "Mecklenburg-Vorpommern"],
  ["NI", "Niedersachsen"],
  ["NW", "Nordrhein-Westfalen"],
  ["RP", "Rheinland-Pfalz"],
  ["SL", "Saarland"],
  ["SN", "Sachsen"],
  ["ST", "Sachsen-Anhalt"],
  ["SH", "Schleswig-Holstein"],
  ["TH", "Thüringen"],
];

const DAY_MS = 86_400_000;
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

// Ostersonntag nach Gauß/Butcher
export function easter(year) {
  const a = year % 19;
  const b = Math.floor(year / 100);
  const c = year % 100;
  const d = Math.floor(b / 4);
  const e = b % 4;
  const f = Math.floor((b + 8) / 25);
  const g = Math.floor((b - f + 1) / 3);
  const h = (19 * a + b - d - g + 15) % 30;
  const i = Math.floor(c / 4);
  const k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7;
  const m = Math.floor((a + 11 * h + 22 * l) / 451);
  const month = Math.floor((h + l - 7 * m + 114) / 31);
  const day = ((h + l - 7 * m + 114) % 31) + 1;
  return new Date(year, month - 1, day);
}

const fixed = (month, day) => ({ month, day });
const EPIPHANY = fixed(1, 6);
const WOMENS_DAY = fixed(3, 8);
const CHILDRENS_DAY = fixed(9, 20);
const REFORMATION = fixed(10, 31);
const ALL_SAINTS = fixed(11, 1);

// je Bundesland: zusätzliche feste Tage und bewegliche (Tage nach Ostern)
const EXTRA = {
  BW: { fixed: [[EPIPHANY, "Heilige Drei Könige"], [ALL_SAINTS, "Allerheiligen"]], easter: [[60, "Fronleichnam"]] },
  BY: { fixed: [[EPIPHANY, "Heilige Drei Könige"], [ALL_SAINTS, "Allerheiligen"]], easter: [[60, "Fronleichnam"]] },
  BE: { fixed: [[WOMENS_DAY, "Internationaler Frauentag"]], easter: [] },
  BB: { fixed: [[REFORMATION, "Reformationstag"]], easter: [[0, "Ostersonntag"], [49, "Pfingstsonntag"]] },
  HB: { fixed: [[REFORMATION, "Reformationstag"]], easter: [] },
  HH: { fixed: [[REFORMATION, "Reformationstag"]], easter: [] },
  HE: { fixed: [], easter: [[60, "Fronleichnam"]] },
  MV: { fixed: [[WOMENS_DAY, "Internationaler Frauentag"], [REFORMATION, "Reformationstag"]], easter: [] },
  NI: { fixed: [[REFORMATION, "Reformationstag"]], easter: [] },
  NW: { fixed: [[ALL_SAINTS, "Allerheiligen"]], easter: [[60, "Fronleichnam"]] },
  RP: { fixed: [[ALL_SAINTS, "Allerheiligen"]], easter: [[60, "Fronleichnam"]] },
  SL: { fixed: [[ALL_SAINTS, "Allerheiligen"]], easter: [[60, "Fronleichnam"]] },
  SN: { fixed: [[REFORMATION, "Reformationstag"]], easter: [], bussTag: true },
  ST: { fixed: [[EPIPHANY, "Heilige Drei Könige"], [REFORMATION, "Reformationstag"]], easter: [] },
  SH: { fixed: [[REFORMATION, "Reformationstag"]], easter: [] },
  TH: { fixed: [[CHILDRENS_DAY, "Weltkindertag"], [REFORMATION, "Reformationstag"]], easter: [] },
};

// Buß- und Bettag: der Mittwoch vor dem 23. November
function bussTag(year) {
  const nov23 = new Date(year, 10, 23);
  const back = ((nov23.getDay() + 7 - 3) % 7) || 7;
  return new Date(nov23.getTime() - back * DAY_MS);
}

const cache = new Map();

// Map "JJJJ-MM-TT" → Name der Feiertage eines Jahres im gewählten Bundesland ("" = nur bundesweite)
export function holidays(year, state = "") {
  const key = `${year}-${state}`;
  if (cache.has(key)) return cache.get(key);
  const base = easter(year);
  const days = new Map();
  const add = (date, name) => days.set(iso(date), name);
  const after = (n) => new Date(year, base.getMonth(), base.getDate() + n);
  add(new Date(year, 0, 1), "Neujahr");
  add(after(-2), "Karfreitag");
  add(after(1), "Ostermontag");
  add(new Date(year, 4, 1), "Tag der Arbeit");
  add(after(39), "Christi Himmelfahrt");
  add(after(50), "Pfingstmontag");
  add(new Date(year, 9, 3), "Tag der Deutschen Einheit");
  add(new Date(year, 11, 25), "1. Weihnachtstag");
  add(new Date(year, 11, 26), "2. Weihnachtstag");
  const extra = EXTRA[state];
  if (extra) {
    for (const [{ month, day }, name] of extra.fixed) add(new Date(year, month - 1, day), name);
    for (const [n, name] of extra.easter) add(after(n), name);
    if (extra.bussTag) add(bussTag(year), "Buß- und Bettag");
  }
  cache.set(key, days);
  return days;
}
