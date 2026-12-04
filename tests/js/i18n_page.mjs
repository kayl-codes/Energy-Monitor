// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Prüfhelfer für tests/test_i18n.py: Führt das echte static/i18n.js in Node aus und meldet als JSON,
// was t() und adoptLanguage() tun (Texte mit Werten, Muster, Fehlerpfade des Speichers, Neuladen).
// Aufruf: node i18n_page.mjs <i18n.js-URL>
// Kein DOM, keine Pakete: `document`, `localStorage` und `window` sind nachgebaut.

const [i18nUrl] = process.argv.slice(2);

let reloads = 0;
const element = { nodeType: 1, tagName: "HTML", closest: () => null, getAttribute: () => null };
globalThis.Node = { TEXT_NODE: 3, ELEMENT_NODE: 1 };
globalThis.NodeFilter = { SHOW_ELEMENT: 1, SHOW_TEXT: 4 };
globalThis.MutationObserver = class {
  observe() {
    // Attrappe: ohne DOM gibt es nichts zu beobachten
  }
};
globalThis.document = {
  documentElement: element,
  createTreeWalker: () => ({ nextNode: () => null }),
};
globalThis.window = { location: { reload: () => reloads++ } };

// Speicher in drei Ausprägungen: normal, gesperrt (setItem wirft), verwirft still
function useStorage(kind, start) {
  const data = new Map(start ? [["em_lang", start]] : []);
  globalThis.localStorage = {
    getItem: (key) => data.get(key) ?? null,
    setItem(key, value) {
      if (kind === "locked") throw new Error("gesperrt");
      if (kind !== "discarding") data.set(key, value);
    },
  };
  return data;
}

let instance = 0;
// frische Instanz je Fall: die Sprache wird beim Laden des Moduls festgelegt
const load = () => import(`${i18nUrl}?case=${instance++}`);

const result = {};

useStorage("normal", "en");
const en = await load();
result.english = {
  language: en.language(),
  plain: en.t("Keine neuere Version gefunden."),
  values: en.t("Version {} installiert, Server startet neu …", "1.2.3"),
  fullSentence: en.t("Neue Version installiert, Server startet neu …"), // ohne Versionsangabe (settings.js)
  groupSuffix: en.t("{} (Gruppe)", "Haus"), // der Name bleibt, wie er vergeben wurde
  emptyValue: en.t("Konto „“ löschen?"), // ein leerer Wert passt ebenfalls in die Vorlage
  padded: en.t("\n  Keine neuere Version gefunden.\t "), // Rand bleibt, nur der Kern wird übersetzt
  multiline: en.t("  Keine neuere\n Version gefunden. "), // Leerraum im Kern wird zu einem Leerzeichen
  blank: [en.t(""), en.t("   "), en.t(" 42 ")], // nichts zu übersetzen: unverändert
  unknown: en.t("Gibt es nicht im Katalog"),
  notText: en.t(42),
};

useStorage("normal");
const de = await load();
result.german = {
  language: de.language(),
  plain: de.t("Keine neuere Version gefunden."),
  values: de.t("Version {} installiert, Server startet neu …", "1.2.3"),
};

const adopt = async (kind, start, code) => {
  reloads = 0;
  const data = useStorage(kind, start);
  const page = await load();
  const returned = page.adoptLanguage(code);
  return { returned, reloads, stored: data.get("em_lang") ?? null };
};
result.adopt = {
  invalidCode: await adopt("normal", undefined, "fr"),
  noCode: await adopt("normal", undefined, undefined),
  sameLanguage: await adopt("normal", "en", "en"),
  germanIsDefault: await adopt("normal", undefined, "de"),
  switchToEnglish: await adopt("normal", undefined, "en"),
  switchToGerman: await adopt("normal", "en", "de"),
  lockedStorage: await adopt("locked", undefined, "en"),
  discardingStorage: await adopt("discarding", undefined, "en"),
};

console.log(JSON.stringify(result));
