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

const elements = new Map([["update-form", placeholder({ update_interval: select })]]);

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
console.log(
  JSON.stringify({
    options: select.children.map((o) => [o.tag, o.attrs.value, o.textContent]),
    initial,
    shown,
  }),
);
