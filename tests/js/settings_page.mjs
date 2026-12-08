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
const proxyBox = { checked: false };
const proxyFields = { disabled: true };
const proxyMsg = { textContent: "", classList: { toggle: () => {} } };
const elements = new Map([
  ["update-form", placeholder({ update_interval: select })],
  ["system-form", systemForm],
  ["proxy-form", placeholder({ trust_proxy: proxyBox })],
  ["proxy-fields", proxyFields],
  ["proxy-msg", proxyMsg],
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
let failPath = "";
let holdNext = false; // die nächste Antwort erst nach release(), mit dem Stand von jetzt
let release = null;
const lockState = () =>
  [systemForm.hostname, systemForm.holiday_state, systemForm.language].map((c) => !!c.disabled);
let lockedDuring = null;
const proxyLocked = [];
const messageDuring = [];
globalThis.fetch = async (path, options) => {
  if (options?.body) {
    lockedDuring ??= lockState();
    const body = JSON.parse(options.body);
    if ("trust_proxy" in body) {
      proxyLocked.push(proxyFields.disabled);
      messageDuring.push(proxyMsg.textContent);
    }
    sent.push(body);
  }
  const failed = failNext || path === failPath;
  failNext = false;
  let answer = serverState;
  if (holdNext) {
    holdNext = false;
    answer = { ...serverState };
    await new Promise((resolve) => {
      release = resolve;
    });
  }
  if (failed) return { ok: false, status: 500, json: async () => ({ error: "kaputt" }) };
  return { ok: true, status: 200, json: async () => answer };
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

// Proxy-Schalter: ohne geladenen Stand gesperrt, gesendet wird immer der angezeigte Wert
const submitProxy = () => settings.saveProxy({ preventDefault: () => {} });
const proxy = {};
proxyFields.disabled = false;
failNext = true;
holdNext = true;
const failing = settings.loadSystem();
proxy.lockedWhileLoading = proxyFields.disabled; // schon vor der Antwort
release();
await failing;
proxy.lockedAfterFailedLoad = proxyFields.disabled;
proxy.loadError = proxyMsg.textContent;
failPath = "/api/backup"; // der Schalter hängt nicht an den übrigen Abfragen
await settings.loadSystem();
proxy.lockedWithoutBackup = proxyFields.disabled;
failPath = "";
serverState.trust_proxy = true;
await settings.loadSystem();
proxy.loaded = [proxyBox.checked, proxyFields.disabled];
const beforeProxy = sent.length;
proxyBox.checked = false;
serverState.trust_proxy = false;
await submitProxy();
proxy.afterSave = [proxyMsg.textContent, proxyFields.disabled];
await submitProxy();
await settings.loadSystem();
proxy.messageAfterReload = proxyMsg.textContent;
// Reiter neu geöffnet, während gespeichert wird: bleibt gesperrt, bis die Antwort da ist
const pending = submitProxy();
settings.showProxy({ trust_proxy: true });
proxy.reopenedWhileSaving = [proxyBox.checked, proxyFields.disabled];
await pending;
proxyBox.checked = true; // noch nicht gespeichert
await submit(settings);
proxy.keptAfterSystemSave = proxyBox.checked;
failNext = true;
await submitProxy();
proxy.afterFailure = [proxyBox.checked, proxyFields.disabled];
proxy.saveError = proxyMsg.textContent;
await submitProxy(); // der Server antwortet mit "aus"
proxy.followsServer = proxyBox.checked;
proxy.sent = sent.slice(beforeProxy).filter((body) => "trust_proxy" in body);
proxy.lockedDuring = proxyLocked.slice();
proxy.messageDuring = messageDuring.slice();

// verspätete Antworten: ein älteres Laden setzt den Schalter nicht mehr
serverState.trust_proxy = true;
holdNext = true;
const older = settings.loadSystem();
serverState.trust_proxy = false;
await settings.loadSystem();
release();
await older;
proxy.afterOlderLoad = proxyBox.checked;
// und eines von vor dem Ende eines Speicherns auch nicht
proxyBox.checked = true;
const saving = submitProxy();
holdNext = true;
const late = settings.loadSystem(); // beantwortet mit dem Stand vor dem Speichern
serverState.trust_proxy = true;
await saving;
release();
await late;
proxy.afterLoadFromBeforeSave = [proxyBox.checked, proxyFields.disabled];
// ältere Antwort zuerst: gesperrt bleibt es, bis die jüngste da ist
holdNext = true;
const first = settings.loadSystem();
const releaseFirst = release;
holdNext = true;
const second = settings.loadSystem();
releaseFirst();
await first;
proxy.lockedUntilNewest = proxyFields.disabled;
release();
await second;
proxy.openAfterNewest = !proxyFields.disabled;

console.log(
  JSON.stringify({
    proxy,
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
