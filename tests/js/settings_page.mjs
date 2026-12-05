// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Prüfhelfer für tests/test_updater.py: Führt den echten Konstruktor der Einstellungsseite
// (static/settings.js) in Node aus und meldet, was die Auswahl des Prüfintervalls bekommt.
// Aufruf: node settings_page.mjs <settings.js-URL> <Intervall in s> … (je eines für showUpdate())
// Kein DOM, keine Pakete: `document` ist nachgebaut, echt genug ist nur die Intervall-Auswahl.

const [settingsUrl, ...intervals] = process.argv.slice(2);

// Alles, was der Test nicht ansieht: jede Eigenschaft gibt es, jeder Aufruf geht.
function placeholder(known = {}) {
  // `then` fehlt bewusst: Sonst gälte der Platzhalter als Promise, und ein `await` hinge.
  const own = { querySelectorAll: () => [], [Symbol.toPrimitive]: () => "", then: undefined, ...known };
  return new Proxy(function stub() {}, {
    get(_target, prop) {
      if (!(prop in own)) own[prop] = placeholder();
      return own[prop];
    },
    set(_target, prop, value) {
      own[prop] = value;
      return true;
    },
    apply: () => placeholder(),
  });
}

// Wie ein echtes <select>: Ein Wert ohne passende Option lässt die Auswahl leer.
const select = {
  children: [],
  chosen: "",
  get value() {
    return this.chosen;
  },
  set value(wanted) {
    this.chosen = this.children.some((option) => option.attrs.value === wanted) ? wanted : "";
  },
  replaceChildren(...children) {
    this.children = children;
    this.chosen = children[0]?.attrs.value ?? "";
  },
};

// Formular der Systemeinstellungen: Felder mit Wert, die Sprache wählt wie ein <select>
const systemForm = placeholder({
  hostname: { value: "" },
  holiday_state: Object.create(select),
  language: Object.create(select),
});
const elements = new Map([
  ["update-form", placeholder({ update_interval: select })],
  ["system-form", systemForm],
]);

globalThis.document = {
  documentElement: {},
  createElement: (tag) => ({
    tag,
    textContent: null,
    attrs: {},
    setAttribute(key, value) {
      this.attrs[key] = value;
    },
  }),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, placeholder());
    return elements.get(id);
  },
};

// saveSystem() schickt per fetch; der Test hält fest, was gesendet wird
globalThis.window = { dispatchEvent: () => {} };
globalThis.location = { port: "8097" };
const sent = [];
const serverState = {
  hostname: "alt",
  holiday_state: "BY",
  language: "de",
  languages: { de: "Deutsch", en: "English" },
  address: null,
  running: false,
};
let failNext = false;
const lockState = () =>
  [systemForm.hostname, systemForm.holiday_state, systemForm.language].map((c) => !!c.disabled);
let lockedDuring = null;
globalThis.fetch = async (_path, options) => {
  lockedDuring ??= lockState();
  sent.push(JSON.parse(options.body));
  if (failNext) {
    failNext = false;
    return { ok: false, status: 500, json: async () => ({ error: "kaputt" }) };
  }
  return { ok: true, status: 200, json: async () => serverState };
};

const { Settings } = await import(settingsUrl);
const settings = new Settings(
  () => {},
  () => ({}),
  { name: "Chef", role: "admin" },
);
const initial = select.value;
const shown = intervals.map((interval) => {
  settings.showUpdate({ enabled: false, repo: "", interval_s: Number(interval), rc: false });
  return select.value;
});

// Systemeinstellungen speichern: nur senden, was sich gegenüber dem angezeigten Stand ändert
const submit = (page) => page.saveSystem({ preventDefault: () => {} });
settings.showSystem(serverState);
systemForm.language.value = "en";
await submit(settings);
await submit(settings); // zeigt wieder den Stand des Servers: nichts geändert
systemForm.hostname.value = "neu";
systemForm.holiday_state.value = "NW";
await submit(settings);
const fresh = new Settings(
  () => {},
  () => ({}),
  { name: "Chef", role: "admin" },
); // ohne showSystem: kein Stand zum Vergleichen, alles wird gesendet
systemForm.holiday_state.value = "BY"; // der Konstruktor baut die Auswahl neu auf
await submit(fresh);
const systemSent = sent.slice();

// zweimal kurz hintereinander absenden: nur das erste geht raus, das zweite verglich sonst
// gegen den Stand vor dem ersten
systemForm.language.value = "en";
const before = sent.length;
await Promise.all([submit(settings), submit(settings)]);
const overlap = sent.length - before;
const lockedAfter = lockState();

// ein fehlgeschlagenes Speichern gibt das Formular wieder frei: der nächste Versuch geht raus
systemForm.language.value = "en";
failNext = true;
const beforeFailure = sent.length;
await submit(settings);
const lockedAfterFailure = lockState(); // auch nach einem Fehler wieder frei
await submit(settings);
const afterFailure = sent.length - beforeFailure;

console.log(
  JSON.stringify({
    options: select.children.map((o) => [o.tag, o.attrs.value, o.textContent]),
    initial,
    shown,
    system: systemSent,
    overlap,
    lockedDuring,
    lockedAfter,
    lockedAfterFailure,
    afterFailure,
  }),
);
