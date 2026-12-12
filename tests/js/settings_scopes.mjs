// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Prüfhelfer für tests/test_settings_scopes.py: Führt das echte Settings.open() (static/settings.js)
// für jedes Konto und jeden Einstieg aus und meldet, welche Tabs sichtbar und welcher gewählt ist.
// Aufruf: node settings_scopes.mjs <settings.js-URL> <JSON: [[Tab, Einstieg], …]> <JSON: alle ids der index.html> <auth.js-URL>
// Ein Konto ohne Admin-Rechte erreicht nur „Einstellungen“ (der Knopf der Einrichtung ist für es verborgen).
// Kein DOM, keine Pakete: `document` ist nachgebaut, echt genug sind nur Tabs und Panels.

const [settingsUrl, tabsJson, idsJson, authUrl] = process.argv.slice(2);
const tabList = JSON.parse(tabsJson);
const pageIds = new Set(JSON.parse(idsJson));

// Alles, was der Test nicht ansieht: jede Eigenschaft gibt es, jeder Aufruf geht.
function placeholder() {
  // `then` fehlt bewusst: Sonst gälte der Platzhalter als Promise, und ein `await` hinge.
  const own = { querySelectorAll: () => [], [Symbol.toPrimitive]: () => "", then: undefined };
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

const tabs = tabList.map(([name, scope, admin, manager]) => ({
  dataset: { tab: name, scope, ...(admin ? { admin: "" } : {}), ...(manager ? { manager: "" } : {}) },
  hidden: false,
  selected: null,
  setAttribute(key, value) {
    if (key === "aria-selected") this.selected = value === "true";
  },
  addEventListener() {},
}));
const panels = new Map(tabList.map(([name]) => [`tab-${name}`, { hidden: true }]));
const title = { textContent: "" };
const dialog = placeholder();
dialog.querySelectorAll = (selector) => (selector === "[role=tab]" ? tabs : []);
let shown = false;
dialog.showModal = () => {
  shown = true;
};

// Die Einstiegsknöpfe behalten ihre Klick-Handler, der Test löst sie aus (statt open() direkt zu rufen)
const clickHandlers = {};
const button = (id) => ({ addEventListener: (type, handler) => type === "click" && (clickHandlers[id] = handler) });
const ENTRY_BUTTON = { setup: "open-setup", settings: "open-settings" };
const elements = new Map([
  ["settings", dialog],
  ["settings-title", title],
  ...Object.values(ENTRY_BUTTON).map((id) => [id, button(id)]),
  ...panels,
]);
globalThis.document = {
  documentElement: {},
  body: { dataset: {}, classList: { remove() {} } },
  createElement: () => ({ setAttribute() {}, append() {}, addEventListener() {} }),
  getElementById(id) {
    // eine ID, die die Seite nicht hat, liefert im Browser null: dort würde der Zugriff werfen
    if (!pageIds.has(id)) throw new Error(`id ${id} fehlt in index.html`);
    if (!elements.has(id)) elements.set(id, placeholder());
    return elements.get(id);
  },
};
globalThis.window = { dispatchEvent: () => {} };
globalThis.location = { port: "8097" };
let authState = {};
globalThis.fetch = async (path) => ({
  ok: true,
  status: 200,
  json: async () => (path === "/api/auth" ? authState : {}),
});
// showTab() stößt das Laden des Reiters an; was dort schiefgeht, gehört nicht zu diesem Test
process.on("unhandledRejection", () => {});

const { Settings } = await import(settingsUrl);

const report = {};
for (const [role, scopes] of [["admin", ["setup", "settings"]], ["manager", ["setup", "settings"]], ["user", ["settings"]]]) {
  for (const scope of scopes) {
    for (const panel of panels.values()) panel.hidden = true;
    for (const tab of tabs) {
      tab.hidden = false;
      tab.selected = null;
    }
    shown = false;
    new Settings(() => {}, () => ({ label: "" }), { name: "Test", role });
    clickHandlers[ENTRY_BUTTON[scope]]();
    report[`${role}/${scope}`] = {
      shown,
      title: title.textContent,
      visibleTabs: tabs.filter((tab) => !tab.hidden).map((tab) => tab.dataset.tab),
      selected: tabs.filter((tab) => tab.selected).map((tab) => tab.dataset.tab),
      visiblePanels: [...panels].filter(([, panel]) => !panel.hidden).map(([id]) => id),
    };
  }
}
// Die CSS-Regel body[data-role="user"] greift nur, wenn die Anmeldung die Rolle am body setzt
const { requireLogin } = await import(authUrl);
const roles = {};
for (const role of ["admin", "manager", "user"]) {
  document.body.dataset = {};
  authState = { user: { name: "Test", role } };
  await requireLogin();
  roles[role] = document.body.dataset.role ?? null;
}
console.log(JSON.stringify({ report, roles }));
