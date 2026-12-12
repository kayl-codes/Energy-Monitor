// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Gemeinsame Hilfen: API-Aufrufe, Formatierung, DOM-Erzeugung.
import { EN, language, locale, t } from "./i18n.js";

export { t } from "./i18n.js";
export { locale, language };

const NUM = new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const EUR = new Intl.NumberFormat(locale(), { style: "currency", currency: "EUR" });
const INT = new Intl.NumberFormat(locale(), { maximumFractionDigits: 0 });

export const fmt = {
  w: (v) => (v == null ? "–" : `${INT.format(v)} W`),
  kwh: (v) => (v == null ? "–" : `${NUM.format(v)} kWh`),
  eur: (v) => (v == null ? "–" : EUR.format(Math.abs(v) < 0.005 ? 0 : v)), // kein „−0,00 €“
  pct: (v) => (v == null || !Number.isFinite(v) ? "–" : `${INT.format(v * 100)} %`),
  dateTime: (ts) =>
    ts == null
      ? "–"
      : new Date(ts * 1000).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }),
};

export const $ = (id) => document.getElementById(id);

export function el(tag, text, attrs = {}) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== false && v != null) node.setAttribute(k, v === true ? "" : v);
  }
  return node;
}

/** Name, den der Nutzer vergeben hat (Kreis, Gruppe, Konto, Alarm): bleibt auf Englisch unübersetzt,
 * auch wenn er zufällig einem Katalogtext gleicht („Haus“, „Batterie“). */
export const userText = (name, tag = "span") => el(tag, name, { translate: "no" });

// timeoutMs: nur für Aufrufe, hinter denen andere warten (Warteschlange im Reiter „Konto“); ohne Angabe ohne Frist
export async function api(path, body, timeoutMs) {
  const opts = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  const { res, data } = timeoutMs ? await readWithin(path, opts, timeoutMs) : await readResponse(path, opts);
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

async function readResponse(path, opts) {
  const res = await fetch(path, opts);
  if (res.status === 401) window.location.reload(); // abgemeldet: zur Anmeldung, auch wenn der Antworttext ausbleibt
  const data = await res.json().catch(() => ({}));
  return { res, data };
}

// Die Frist gilt für Anfrage und Antworttext: Bleibt der Körper aus, endet das Lesen mit dem Abbruch.
// Der Server kann die Änderung trotzdem noch speichern; darauf weist die Meldung hin.
async function readWithin(path, opts, timeoutMs) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  // Nur bei einer Änderung (POST) kann der Server noch speichern; beim Lesen gibt es nichts zu warnen
  const text = opts.method === "POST" ? "Server antwortet nicht. Eine Änderung kann trotzdem gespeichert sein." : "Server antwortet nicht.";
  const timedOut = () => new Error(t(text));
  try {
    const out = await readResponse(path, { ...opts, signal: abort.signal });
    if (abort.signal.aborted) throw timedOut(); // der Abbruch beim Lesen des Körpers wird in readResponse zu {}
    return out;
  } catch (err) {
    throw abort.signal.aborted ? timedOut() : err;
  } finally {
    clearTimeout(timer);
  }
}

export function setMsg(node, text, isError = false) {
  node.textContent = text;
  node.classList.toggle("error", isError);
}

// Datum ↔ ISO-Text in Ortszeit (ohne UTC-Verschiebung von toISOString)
export function isoDate(d) {
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd}`;
}

export function parseIso(text) {
  const [y, m, d] = text.split("-").map(Number);
  return new Date(y, m - 1, d);
}

// Datum um n Tage verschieben (n darf negativ sein)
export function addDays(text, n) {
  const d = parseIso(text);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}

const english = language() === EN;
export const MONTHS = english
  ? ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
  : ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"];
export const MONTHS_LONG = english
  ? ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
  : ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"];
export const WEEKDAYS = english
  ? ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
  : ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
