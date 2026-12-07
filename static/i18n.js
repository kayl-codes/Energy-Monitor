// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Zweisprachigkeit: Der deutsche Text ist der Schlüssel, lang/en.js liefert die englischen Texte.
// Auf Englisch übersetzt ein Beobachter alle Textknoten und Attribute der Seite, auch später
// eingefügte. So braucht nicht jede Zeile Code ein t(); nur Texte außerhalb des DOM
// (Diagramme, confirm, Benachrichtigungen) gehen ausdrücklich durch t().

const STORE_KEY = "em_lang";
export const DE = "de";
export const EN = "en";
// data-label: die Tabellenköpfe der Handy-Ansicht zeigt das CSS über attr() an
const ATTRIBUTES = ["title", "placeholder", "aria-label", "alt", "data-label"];
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "TEXTAREA"]);

function stored() {
  try {
    return localStorage.getItem(STORE_KEY) === EN ? EN : DE;
  } catch {
    return DE; // Speicher gesperrt: Deutsch
  }
}

let lang = stored();
let exact = new Map();
let patterns = [];

export const language = () => lang;
export const locale = () => (lang === EN ? "en-GB" : "de-DE");

const escapeRegex = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, String.raw`\$&`);

function load(catalogue) {
  exact = new Map(Object.entries(catalogue));
  // Vorlagen mit {}: die längsten (genauesten) zuerst
  patterns = [...exact.entries()]
    .filter(([key]) => key.includes("{}"))
    .sort((a, b) => b[0].replaceAll("{}", "").length - a[0].replaceAll("{}", "").length)
    .map(([key, value]) => ({
      // (.*?) wie im Backend: auch ein leerer Wert passt in die Vorlage
      regex: new RegExp(`^${key.split("{}").map(escapeRegex).join("(.*?)")}$`, "s"),
      value,
      // Nur mit Platzhalter am Rand kann Rand-Leerraum zur Vorlage gehören (siehe translateText)
      edge: key.startsWith("{}") || key.endsWith("{}"),
    }));
}

if (lang === EN) {
  try {
    load((await import("./lang/en.js")).default);
  } catch (err) {
    console.error("Englischer Katalog nicht ladbar, die Oberfläche bleibt deutsch", err);
    lang = DE; // lieber Deutsch als halb übersetzt
  }
}
document.documentElement.lang = lang;

function fill(template, parts) {
  let i = 0;
  return template.replaceAll("{}", () => parts[i++] ?? "");
}

/** Text übersetzen; unbekannte Texte bleiben unverändert. Mit Werten ersetzt t(text, a, b) die {} der Reihe nach. */
export function t(text, ...args) {
  if (typeof text !== "string") return text;
  const out = lang === EN ? translateText(text) : text;
  return args.length ? fill(out, args) : out;
}

function translateText(raw) {
  // Rand und Kern ohne Regex: ein `\s*…\s*`-Muster wird bei langem Leerraum quadratisch langsam
  const core = raw.trim();
  const start = raw.indexOf(core);
  const lead = raw.slice(0, start);
  const tail = raw.slice(start + core.length);
  if (!/[A-Za-zÄÖÜäöüß]{2}/.test(core)) return raw; // Zahlen und Zeichen: nichts zu übersetzen
  const key = core.replace(/\s+/g, " ");
  const direct = exact.get(key);
  if (direct !== undefined) return lead + direct + tail;
  for (const { regex, value, edge } of patterns) {
    // der Kern mit seinem Leerraum als Zweites: ein leerer Wert lässt in der Vorlage zwei Leerzeichen
    // stehen (wie im Backend), die das Falten oben sonst entfernt
    // (jede Form nur, wenn sie sich von der schon geprüften unterscheidet: unpassende Texte sind der Regelfall)
    const found = regex.exec(key) ?? (core === key ? null : regex.exec(core));
    if (found) return lead + fill(value, found.slice(1).map(translateText)) + tail;
    // zuletzt der Rohtext: ein leerer Wert am Rand lässt Leerraum stehen, den die Vorlage verlangt
    // (`{} (Gruppe)` mit leerem Namen); Rand und Kern sind dann Teil der Vorlage, nichts bleibt übrig.
    // Ohne Platzhalter am Rand trifft die Vorlage den Rohtext nur, wenn der Kern schon traf
    const whole = raw === core || !edge ? null : regex.exec(raw);
    if (whole) return fill(value, whole.slice(1).map(translateText));
  }
  return raw;
}

function translateNode(node) {
  const next = translateText(node.nodeValue);
  if (next !== node.nodeValue) node.nodeValue = next;
}

function translateAttributes(element) {
  for (const name of ATTRIBUTES) {
    const value = element.getAttribute(name);
    if (!value) continue;
    const next = translateText(value);
    if (next !== value) element.setAttribute(name, next);
  }
}

const skipped = (element) =>
  !element || SKIP_TAGS.has(element.tagName) || element.closest("[translate=no]") !== null;

function translateTree(root) {
  if (root.nodeType === Node.TEXT_NODE) {
    if (!skipped(root.parentElement)) translateNode(root);
    return;
  }
  if (root.nodeType !== Node.ELEMENT_NODE || skipped(root)) return;
  translateAttributes(root);
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) translateNode(node);
    else if (SKIP_TAGS.has(node.tagName) || node.getAttribute("translate") === "no") {
      // Teilbaum überspringen: Walker hinter das Element setzen
      let last = node;
      while (last.lastChild) last = last.lastChild;
      walker.currentNode = last;
    } else translateAttributes(node);
  }
}

function observe() {
  const observer = new MutationObserver((records) => {
    for (const record of records) {
      if (record.type === "childList") record.addedNodes.forEach(translateTree);
      else if (record.type === "characterData") translateTree(record.target);
      else if (record.type === "attributes" && !skipped(record.target)) translateAttributes(record.target);
    }
  });
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ATTRIBUTES,
  });
}

if (lang === EN) {
  translateTree(document.documentElement);
  observe();
}

/** Sprache des Servers übernehmen. Weicht sie ab, merkt sich der Browser sie und lädt neu. */
export function adoptLanguage(code) {
  if (code !== DE && code !== EN) return false; // Antwort ohne Sprache: nichts umstellen
  if (code === stored()) return false;
  try {
    localStorage.setItem(STORE_KEY, code);
  } catch (err) {
    console.warn("Sprache lässt sich in diesem Browser nicht merken", err);
    return false; // ohne Speicher kein Neuladen, sonst endlos
  }
  if (stored() !== code) return false; // Speicher verwirft still: ebenfalls kein Neuladen
  window.location.reload();
  return true;
}
