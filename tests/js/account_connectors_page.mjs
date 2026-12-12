// Prüfhelfer für tests/test_account_connectors.py: Führt die echten Reiter static/account.js und
// static/connectors.js in Node aus. Ein kleiner DOM-Baum (Elemente, Auswahllisten, Ereignisse, Suche
// nach id, Name, Klasse), eine Fetch-Attrappe mit festgelegten Antworten und Zeitgeber, die der Test
// von Hand auslöst. Gemeldet wird je Prüfung {name, got, want}; der Python-Test vergleicht.
// Aufruf: node account_connectors_page.mjs <static-URL mit / am Ende> <JSON: Konnektor-Typen> <JSON: Kategorien> <Maske für Geheimnisse>
// Kein Browser, keine Pakete.

const [staticUrl, typesJson, categoriesJson, MASK] = process.argv.slice(2);
if (MASK === undefined) throw new Error("Aufruf: Maske für Geheimnisse fehlt (vierter Parameter)");
const TYPES = JSON.parse(typesJson);
const CATEGORIES = JSON.parse(categoriesJson);

const results = [];
// undefined bleibt als eigener Wert sichtbar: Ein Tippfehler im Eigenschaftsnamen soll nicht still null werden
const check = (name, got, want) => results.push({ name, got: got === undefined ? "<undefined>" : got, want });

// Eine unbehandelte Ablehnung beendet Node sonst, bevor das JSON gedruckt ist
process.on("unhandledRejection", (err) => results.push({ name: "unbehandelte Ablehnung", error: String(err?.stack ?? err) }));

// ---------------------------------------------------------------- DOM

class FakeText {
  constructor(data) {
    this.data = data;
    this.parent = null;
  }
}

function matches(node, selector) {
  const bare = /^\[([\w-]+)\]$/.exec(selector);
  if (bare) return bare[1] in node.attrs;
  const attr = /^\[([\w-]+)=["']?([^"'\]]+)["']?\]$/.exec(selector);
  if (attr) return node.attrs[attr[1]] === attr[2];
  if (selector.startsWith(".")) return node.classes.has(selector.slice(1));
  if (/^[a-z][a-z0-9]*$/.test(selector)) return node.tagName === selector.toUpperCase();
  throw new Error(`Selektor nicht nachgebaut: ${selector}`);
}

class FakeElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.attrs = {};
    this.classes = new Set();
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.stored = ""; // Wert eines input oder option
    this.picked = null; // gewählte Option eines select; null heißt: die erste
    this.classList = {
      toggle: (name, force) => {
        const on = force ?? !this.classes.has(name);
        if (on) this.classes.add(name);
        else this.classes.delete(name);
        return on;
      },
      contains: (name) => this.classes.has(name),
    };
  }

  get value() {
    if (this.tagName !== "SELECT") return this.stored;
    if (this.picked === null) return this.options()[0]?.value ?? "";
    return this.picked;
  }

  set value(next) {
    const text = String(next);
    if (this.tagName !== "SELECT") this.stored = text;
    else this.picked = this.options().some((option) => option.value === text) ? text : "";
  }

  options() {
    return this.children.filter((child) => child.tagName === "OPTION");
  }

  setAttribute(name, value) {
    const text = String(value);
    this.attrs[name] = text;
    if (name === "class") this.classes = new Set(text.split(/\s+/).filter(Boolean));
    if (name === "value") this.stored = text;
    if (name === "disabled") this.disabled = true;
    if (name === "checked") this.checked = true;
  }

  // Wie im Browser: Text aller Kinder zusammen (Texte von el() und h() ebenso)
  get textContent() {
    return this.children.map((child) => (child instanceof FakeText ? child.data : child.textContent)).join("");
  }

  set textContent(text) {
    this.replaceChildren(String(text));
  }

  get dataset() {
    const out = {};
    for (const [key, value] of Object.entries(this.attrs)) {
      if (key.startsWith("data-")) out[key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value;
    }
    return out;
  }

  getAttribute(name) {
    return this.attrs[name] ?? null;
  }

  append(...nodes) {
    for (const node of nodes) {
      const child = typeof node === "string" ? new FakeText(node) : node;
      child.parent?.detach(child);
      child.parent = this;
      this.children.push(child);
    }
  }

  detach(child) {
    this.children = this.children.filter((item) => item !== child);
    child.parent = null;
  }

  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.picked = null;
    this.append(...nodes);
  }

  remove() {
    this.parent?.detach(this);
  }

  descendants() {
    return this.children.flatMap((child) => (child instanceof FakeElement ? [child, ...child.descendants()] : []));
  }

  querySelectorAll(selector) {
    return this.descendants().filter((node) => matches(node, selector));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  // Formular-Reset: Eingaben auf ihren Anfangswert, Auswahllisten auf die erste Option
  reset() {
    for (const node of this.descendants()) {
      if (node.tagName === "INPUT") node.stored = node.getAttribute("value") ?? "";
      if (node.tagName === "SELECT") node.picked = null;
    }
  }

  addEventListener(type, handler) {
    this.listeners[type] ??= [];
    this.listeners[type].push(handler);
  }

  dispatch(type, event = {}) {
    const handlers = this.listeners[type] ?? [];
    // Ohne Listener täte der Aufruf nichts und eine Negativprüfung bestünde leer
    if (!handlers.length) throw new Error(`kein Listener für ${type} auf ${this.tagName}`);
    for (const handler of handlers) handler({ preventDefault() {}, ...event });
  }

  scrollIntoView() {
    this.scrolled = true;
  }
}

const body = new FakeElement("body");
globalThis.document = {
  documentElement: {},
  body,
  createElement: (tag) => new FakeElement(tag),
  getElementById(id) {
    const found = body.querySelector(`[id=${id}]`);
    if (!found) throw new Error(`id ${id} fehlt in der Seite`);
    return found;
  },
};

const $ = (id) => document.getElementById(id);

function node(tag, attrs = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value !== false && value != null) element.setAttribute(key, value === true ? "" : value);
  }
  element.append(...children);
  return element;
}

// Formular mit benannten Feldern (form.password), Meldefeld und Absenden-Knopf wie in index.html
function namedForm(id, fields) {
  const form = node("form", { id });
  for (const [name, tag, type] of fields) {
    const field = node(tag, { name, type });
    form.append(field);
    form[name] = field;
  }
  form.append(node("output", { class: "msg" }), node("button", { type: "submit" }, "Senden"));
  return form;
}

// Wie der Bereich „Konto“ in index.html: Untermenü, Kontenliste mit Suche, Anlage, eigenes Konto, Token
function accountPage() {
  const password = ["password", "input", "password"];
  const subtab = (name, attrs = {}) => node("button", { type: "button", "data-acc-sub": name, ...attrs }, name);
  const filter = node("select", { id: "account-role-filter" });
  filter.append(
    ...[
      ["user", "Benutzer"],
      ["manager", "Manager"],
      ["admin", "Administrator"],
      ["", "Alle Rollen"],
    ].map(([value, text]) => node("option", { value }, text)),
  );
  return [
    node(
      "div",
      { id: "account-subtabs" },
      subtab("users", { "data-manager": true }),
      subtab("new", { "data-manager": true }),
      subtab("own"),
      subtab("token", { "data-admin": true }),
    ),
    node(
      "div",
      { id: "acc-users" },
      node("input", { id: "account-search", type: "search" }),
      filter,
      node("ul", { id: "account-users" }),
      node("output", { id: "account-users-msg" }),
      node("div", { id: "account-detail" }),
    ),
    node("div", { id: "acc-new" }, namedForm("account-add", [["account", "input", "text"], ["role", "select"], password])),
    node(
      "div",
      { id: "acc-own" },
      node("div", { id: "account-who" }),
      node("button", { id: "account-logout" }),
      node("output", { id: "account-logout-msg" }),
      namedForm("account-password", [
        ["old", "input", "password"],
        ["password", "input", "password"],
        ["repeat", "input", "password"],
      ]),
    ),
    node("div", { id: "acc-token" }, namedForm("account-token", [password]), node("div", { id: "account-token-value" })),
  ];
}

function connectorsPage() {
  const form = node("form", { id: "conn-form" });
  form.hidden = true;
  return [node("button", { id: "conn-add" }), node("ul", { id: "conn-list" }), node("output", { id: "conn-msg" }), form];
}

function buildPage(children) {
  body.replaceChildren(...children);
}

// ---------------------------------------------------------------- Browser-Umgebung

let reloads = 0;
let confirmAnswer = true;
const confirmTexts = [];
globalThis.window = {
  location: { reload: () => (reloads += 1), host: "test" },
  confirm: (text) => {
    confirmTexts.push(text);
    return confirmAnswer;
  },
  dispatchEvent() {},
};
globalThis.location = window.location;

// Antworten je „METHODE /pfad“; ohne Eintrag gilt der Standard
const requests = [];
let handlers = {};
let currentItems = [];
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const usersReply = (users) => response({ users });
const connectorsReply = () => response({ types: TYPES, categories: CATEGORIES, items: currentItems });

// Wie das echte fetch: ein ausgelöstes Abbruchsignal beendet die Anfrage mit AbortError
const abortion = (signal) =>
  new Promise((_, reject) => signal.addEventListener("abort", () => reject(new DOMException("Abgebrochen", "AbortError"))));
const withAbort = (result, signal) =>
  signal
    ? Promise.race([
        result.then((res) => ({ ...res, json: () => Promise.race([res.json(), abortion(signal)]) })),
        abortion(signal),
      ])
    : result;

globalThis.fetch = (path, opts = {}) => {
  const method = opts.method ?? "GET";
  const body = opts.body ? JSON.parse(opts.body) : null;
  requests.push({ method, path, body });
  const key = `${method} ${path}`;
  if (handlers[key]) return withAbort(Promise.resolve(handlers[key](body)), opts.signal);
  if (key === "GET /api/connectors") return Promise.resolve(connectorsReply());
  // Eine Anfrage ohne Antwort-Festlegung ist ein Fehler des Tests, sonst bestehen Prüfungen wie „sendet nichts“ leer
  results.push({ name: `unerwartete Anfrage ${key}`, got: key, want: "festgelegte Antwort" });
  return Promise.resolve(response({}, 500));
};

const timers = [];
const delays = []; // gewünschte Wartezeit je Timer, damit Tests die Frist prüfen können
globalThis.setTimeout = (fn, ms) => {
  delays.push(ms);
  return timers.push(fn);
};
const cleared = []; // Kennungen der aufgeräumten Timer
globalThis.clearTimeout = (id) => cleared.push(id);

function reset() {
  handlers = {};
  requests.length = 0;
  reloads = 0;
  confirmTexts.length = 0;
  timers.length = 0;
  delays.length = 0;
  cleared.length = 0;
  confirmAnswer = true;
}

// Wartet, bis alle Promise-Ketten abgearbeitet sind (setImmediate kommt nach den Mikrotasks)
const settle = () => new Promise((resolve) => setImmediate(resolve));

async function scenario(name, run) {
  reset();
  try {
    await run();
  } catch (err) {
    results.push({ name, error: String(err?.stack ?? err) });
  }
}

const { AccountTab } = await import(new URL("account.js", staticUrl).href);
const { ConnectorsTab } = await import(new URL("connectors.js", staticUrl).href);

// ---------------------------------------------------------------- Konto

const ADMIN = { name: "Chef", role: "admin", access: null, flags: { totals: true, alarms: true, export: true } };
const MANAGER = { name: "Lea", role: "manager", access: null, flags: { totals: false, alarms: true, export: false } };
const USER = { name: "Anna", role: "user", access: [], flags: { totals: false, alarms: true, export: false } };
const USERS = [ADMIN, USER];
const sortedUsers = [
  { name: "Chef", role: "admin", access: null, flags: ADMIN.flags },
  { name: "Anna", role: "admin", access: null, flags: USER.flags },
];
const TIMEOUT_TEXT = "Server antwortet nicht. Eine Änderung kann trotzdem gespeichert sein.";
const READ_TIMEOUT_TEXT = "Server antwortet nicht.";
const PASSWORD = "geheim-123";
const CIRCUITS = {
  channels: [
    { key: "kueche", kind: "circuit", name: "Küche" },
    { key: "wohnzi", kind: "circuit", name: "Wohnzimmer" },
    { key: "garage", kind: "circuit", name: "Garage" },
  ],
  groups: [{ id: 1, name: "Erdgeschoss", members: ["kueche", "wohnzi"] }],
};
const circuits = () => CIRCUITS;

// Antwort, die der Test von Hand freigibt
const deferred = (queue) => () => new Promise((resolve) => queue.push(resolve));
const names = () => [...$("account-users").children].map((li) => li.querySelector("strong").textContent);
const pick = (name) => [...$("account-users").querySelectorAll("button")].find((b) => b.querySelector("strong").textContent === name);
const detail = () => $("account-detail");
const roleSelect = () => detail().querySelectorAll("select")[0];
const deleteButton = () => detail().querySelector(".danger");
const boxes = () => detail().querySelectorAll('[type="checkbox"]');
const posts = () => requests.filter((r) => r.method === "POST").length;
// Alle Anfragen als „METHODE /pfad“, in der Reihenfolge, in der sie hinausgingen
const order = () => requests.map((r) => `${r.method} ${r.path}`);
// Ergebnis eines Aufrufs als Text: Fehler werden sofort gefangen, damit keine Ablehnung unbehandelt bleibt
const outcome = (promise) => promise.then(() => "ok", (err) => err.message);

async function adminList() {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN, circuits);
  await tab.load();
  return tab;
}

function fillAddForm(name, role = "user") {
  const form = $("account-add");
  form.account.value = name;
  form.role.value = role;
  form.password.value = PASSWORD;
  return form;
}

await scenario("Konto: Kopfzeile und Rollenauswahl als Administrator", () => {
  buildPage(accountPage());
  const tab = new AccountTab(ADMIN, circuits);
  check("Konto: Administrator hat Admin-Rechte", tab.isAdmin, true);
  check("Konto: Kopfzeile nennt Name und Rolle", $("account-who").textContent, "Chef · Administrator");
  check("Konto: Anlage bietet alle drei Rollen", $("account-add").role.children.map((o) => o.value), ["user", "manager", "admin"]);
  check("Konto: Anlage ist vorab Benutzer", $("account-add").role.value, "user");
});

await scenario("Konto: Manager bietet keine Administrator-Rolle an", () => {
  buildPage(accountPage());
  new AccountTab(MANAGER, circuits);
  check("Konto: Manager bietet nur Benutzer und Manager", $("account-add").role.children.map((o) => o.value), ["user", "manager"]);
  check("Konto: Manager landet im Reiter Konten", $("acc-users").hidden, false);
});

await scenario("Konto: Benutzer lädt keine Kontenliste", async () => {
  buildPage(accountPage());
  const tab = new AccountTab(USER, circuits);
  await tab.load();
  check("Konto: Benutzer ruft keine Kontenliste ab", requests.map((r) => r.path), []);
  check("Konto: Benutzer sieht den Kontenbereich nicht", $("acc-users").hidden, true);
  check("Konto: Benutzer landet im Reiter Mein Konto", $("acc-own").hidden, false);
});

await scenario("Konto: Admin-Liste zeigt jedes Konto mit Rolle", async () => {
  await adminList();
  check("Konto: Liste zeigt jedes Konto", names(), ["Chef", "Anna"]);
  check("Konto: Liste zeigt die Rollen", $("account-users").children.map((li) => li.querySelector(".badge").textContent), [
    "Administrator",
    "Benutzer",
  ]);
  check("Konto: das erste Konto ist vorausgewählt", detail().querySelector("h3")?.textContent ?? null, "Chef");
});

await scenario("Konto: eigenes Konto ist nicht löschbar", async () => {
  await adminList();
  check("Konto: eigenes Konto lässt sich nicht löschen", deleteButton().disabled, true);
  check("Konto: eigenes Konto trägt den Hinweis in der Kopfzeile", detail().querySelector("small")?.textContent ?? null, "das bist du");
  pick("Anna").dispatch("click");
  check("Konto: fremdes Konto lässt sich löschen", deleteButton().disabled, false);
});

await scenario("Konto: Suche filtert die Liste", async () => {
  await adminList();
  $("account-search").value = "ann";
  $("account-search").dispatch("input");
  check("Konto: Suche zeigt nur passende Konten", names(), ["Anna"]);
  $("account-search").value = "zzz";
  $("account-search").dispatch("input");
  check("Konto: ohne Treffer steht ein Hinweis", $("account-users").children[0].classes.has("muted"), true);
});

await scenario("Konto: Rollenfilter zeigt nur die gewählte Rolle", async () => {
  await adminList();
  $("account-role-filter").value = "user";
  $("account-role-filter").dispatch("change");
  check("Konto: Filter Benutzer zeigt nur Benutzer", names(), ["Anna"]);
  $("account-role-filter").value = "";
  $("account-role-filter").dispatch("change");
  check("Konto: Filter Alle Rollen zeigt alle", names(), ["Chef", "Anna"]);
});

await scenario("Konto: Rollenwechsel sendet Name und Rolle", async () => {
  await adminList();
  handlers["POST /api/auth/users/role"] = () => usersReply(USERS);
  pick("Anna").dispatch("click");
  roleSelect().value = "manager";
  roleSelect().dispatch("change");
  await settle();
  check("Konto: Rollenwechsel sendet Name und Rolle", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users/role",
    body: { name: "Anna", role: "manager" },
  });
  check("Konto: fremdes Konto lädt die Seite nicht neu", reloads, 0);
});

await scenario("Konto: eigene Rolle lädt die Seite neu", async () => {
  await adminList();
  handlers["POST /api/auth/users/role"] = () => usersReply(USERS);
  roleSelect().value = "user";
  roleSelect().dispatch("change");
  await settle();
  check("Konto: eigene Rolle sendet Name und Rolle", requests.at(-1).body, { name: "Chef", role: "user" });
  check("Konto: eigene Rolle lädt die Seite neu", reloads, 1);
});

await scenario("Konto: fehlgeschlagene Rollenänderung meldet den Grund und lädt nicht neu", async () => {
  await adminList();
  handlers["POST /api/auth/users/role"] = () => response({ error: "Der letzte Administrator bleibt." }, 400);
  roleSelect().value = "user";
  roleSelect().dispatch("change");
  await settle();
  check("Konto: Fehlermeldung steht bei der Liste", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
  check("Konto: Fehlermeldung ist als Fehler markiert", $("account-users-msg").classList.contains("error"), true);
  check("Konto: eigene Rolle lädt bei Fehler nicht neu", reloads, 0);
});

await scenario("Konto: Löschen braucht Bestätigung", async () => {
  await adminList();
  handlers["POST /api/auth/users/delete"] = () => usersReply([ADMIN]);
  pick("Anna").dispatch("click");
  confirmAnswer = false;
  deleteButton().dispatch("click");
  await settle();
  check("Konto: Löschen ohne Bestätigung sendet nichts", posts(), 0);
  confirmAnswer = true;
  deleteButton().dispatch("click");
  await settle();
  check("Konto: Bestätigung nennt das Konto", confirmTexts.at(-1), "Konto „Anna“ löschen?");
  check("Konto: Löschen sendet den Namen", requests.at(-1), { method: "POST", path: "/api/auth/users/delete", body: { name: "Anna" } });
});

await scenario("Konto: zweiter Aufruf von Löschen löscht nicht noch einmal", async () => {
  const tab = await adminList();
  const pending = [];
  handlers["POST /api/auth/users/delete"] = deferred(pending);
  const first = outcome(tab.deleteUser("Anna"));
  const second = outcome(tab.deleteUser("Anna"));
  await settle();
  check("Konto: der zweite Aufruf sendet nichts", posts(), 1);
  pending[0](usersReply([ADMIN]));
  await settle();
  check("Konto: der erste Aufruf meldet Erfolg", await first, "ok");
  check("Konto: der zweite Aufruf endet ohne Fehler", await second, "ok");
});

await scenario("Konto: nach fehlgeschlagener Löschung geht ein neuer Versuch", async () => {
  const tab = await adminList();
  handlers["POST /api/auth/users/delete"] = () => response({ error: "gesperrt" }, 400);
  await tab.deleteUser("Anna");
  check("Konto: fehlgeschlagene Löschung meldet den Grund", $("account-users-msg").textContent, "gesperrt");
  handlers["POST /api/auth/users/delete"] = () => usersReply([ADMIN]);
  await tab.deleteUser("Anna");
  check("Konto: neuer Versuch wird gesendet", posts(), 2);
  check("Konto: neuer Versuch meldet Erfolg", $("account-users-msg").textContent, "Konto gelöscht.");
});

await scenario("Konto: Änderungen laufen nacheinander und die letzte Antwort bleibt sichtbar", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  const tab = new AccountTab(ADMIN, circuits);
  const first = outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "user" }));
  const second = outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "admin" }));
  await settle();
  check("Konto: die zweite Änderung wartet auf die erste", pending.length, 1);
  pending[0](usersReply([ADMIN, { ...USER, role: "user" }]));
  await settle();
  check("Konto: danach geht die zweite Änderung hinaus", requests.map((r) => r.body.role), ["user", "admin"]);
  pending[1](usersReply(sortedUsers));
  await settle();
  check("Konto: beide Änderungen melden Erfolg", [await first, await second], ["ok", "ok"]);
  check("Konto: die letzte Antwort bleibt sichtbar", tab.accounts.find((a) => a.name === "Anna").role, "admin");
});

await scenario("Konto: Fehler der ersten Änderung lädt vor der zweiten nach", async () => {
  buildPage(accountPage());
  const pending = [];
  const reloadsQueue = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = deferred(reloadsQueue);
  const tab = new AccountTab(ADMIN, circuits);
  const first = outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "user" }));
  const second = outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "admin" }));
  await settle();
  pending[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  check("Konto: die zweite Änderung wartet auf die Nachladung", order(), ["POST /api/auth/users/role", "GET /api/auth/users"]);
  reloadsQueue[0](usersReply(USERS));
  await settle();
  check("Konto: danach geht die zweite Änderung hinaus", order().at(-1), "POST /api/auth/users/role");
  pending[1](usersReply(sortedUsers));
  await settle();
  check("Konto: erste Änderung meldet Fehler, zweite Erfolg", [await first, await second], ["Der letzte Administrator bleibt.", "ok"]);
});

await scenario("Konto: fehlgeschlagene Anlage hält die Schlange nicht an", async () => {
  await adminList();
  const form = fillAddForm("Neu");
  handlers["POST /api/auth/users"] = () => response({ error: "Name vergeben" }, 400);
  form.dispatch("submit");
  await settle();
  check("Konto: Anlage meldet den Fehler im Formular", form.querySelector(".msg").textContent, "Name vergeben");
  check("Konto: Eingaben bleiben nach einem Fehler stehen", form.account.value, "Neu");
  handlers["POST /api/auth/users/role"] = () => usersReply(USERS);
  roleSelect().value = "user";
  roleSelect().dispatch("change");
  await settle();
  check("Konto: danach läuft die nächste Änderung", order().at(-1), "POST /api/auth/users/role");
});

await scenario("Konto: Anlegen-Formular sendet beim Absenden", async () => {
  await adminList();
  const form = fillAddForm("Neu");
  handlers["POST /api/auth/users"] = () => usersReply([...USERS, { name: "Neu", role: "user", access: [], flags: USER.flags }]);
  form.dispatch("submit");
  await settle();
  check("Konto: Anlage sendet Name, Rolle und Passwort", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users",
    body: { name: "Neu", role: "user", password: PASSWORD },
  });
  check("Konto: Anlage zeigt das neue Konto", names(), ["Chef", "Anna", "Neu"]);
  check("Konto: Anlage meldet Erfolg", form.querySelector(".msg").textContent, "Konto angelegt. Den Zugriff legst du unter „Konten“ fest.");
});

await scenario("Konto: Eingaben während des Wartens bleiben nach der Anlage stehen", async () => {
  await adminList();
  const form = fillAddForm("Neu");
  const pending = [];
  handlers["POST /api/auth/users"] = deferred(pending);
  form.dispatch("submit");
  await settle();
  form.account.value = "Neu2";
  pending[0](usersReply(USERS));
  await settle();
  check("Konto: neu getippter Name bleibt stehen", form.account.value, "Neu2");
  check("Konto: abgesendetes Passwort wird geleert", form.password.value, "");
});

await scenario("Konto: unveränderte Eingaben werden nach der Anlage geleert", async () => {
  await adminList();
  const form = fillAddForm("Neu");
  const pending = [];
  handlers["POST /api/auth/users"] = deferred(pending);
  form.dispatch("submit");
  await settle();
  pending[0](usersReply(USERS));
  await settle();
  check("Konto: Name wird geleert", form.account.value, "");
  check("Konto: Rolle geht auf Benutzer zurück", form.role.value, "user");
});

await scenario("Konto: Öffnen während einer Änderung zeigt nach ihr den Stand mit ihr", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = () => usersReply(sortedUsers);
  const tab = new AccountTab(ADMIN, circuits);
  const change = outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "admin" }));
  const opened = outcome(tab.load());
  await settle();
  check("Konto: das Öffnen wartet auf die Änderung", order(), ["POST /api/auth/users/role"]);
  pending[0](usersReply(sortedUsers));
  await settle();
  check("Konto: Änderung meldet Erfolg", await change, "ok");
  check("Konto: Öffnen meldet Erfolg", await opened, "ok");
  check("Konto: Liste zeigt den Stand mit der Änderung", tab.accounts.find((a) => a.name === "Anna").role, "admin");
});

await scenario("Konto: Netzfehler der Nachladung hält die Schlange nicht an", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => Promise.reject(new TypeError("Failed to fetch"));
  const tab = new AccountTab(ADMIN, circuits);
  await tab.load();
  check("Konto: Netzfehler steht bei der Kontenliste", $("account-users-msg").textContent, "Failed to fetch");
  check("Konto: Netzfehler ist als Fehler markiert", $("account-users-msg").classList.contains("error"), true);
  handlers["POST /api/auth/users/role"] = () => usersReply(USERS);
  check("Konto: danach läuft eine Änderung normal", await outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "user" })), "ok");
});

await scenario("Konto: hängende Anfrage endet nach der Frist und gibt die Schlange frei", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => new Promise(() => {});
  const tab = new AccountTab(ADMIN, circuits);
  const opened = tab.load();
  await settle();
  timers.at(-1)();
  await opened;
  check("Konto: Frist beim Lesen meldet sich", $("account-users-msg").textContent, READ_TIMEOUT_TEXT);
  handlers["POST /api/auth/users/role"] = () => usersReply(USERS);
  check("Konto: danach läuft eine Änderung", await outcome(tab.change("/api/auth/users/role", { name: "Anna", role: "user" })), "ok");
});

await scenario("Konto: hängende Änderung meldet die Frist mit Hinweis auf Speicherung", async () => {
  await adminList();
  handlers["POST /api/auth/users/role"] = () => new Promise(() => {});
  roleSelect().value = "user";
  roleSelect().dispatch("change");
  await settle();
  timers.at(-1)();
  await settle();
  check("Konto: Frist bei der Änderung nennt die mögliche Speicherung", $("account-users-msg").textContent, TIMEOUT_TEXT);
});

await scenario("Konto: 401 lädt die Seite neu und meldet den Grund", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => response({ error: "Nicht angemeldet" }, 401);
  await new AccountTab(ADMIN, circuits).load();
  check("Konto: 401 lädt die Seite neu", reloads, 1);
  check("Konto: 401 meldet den Fehlertext", $("account-users-msg").textContent, "Nicht angemeldet");
});

await scenario("Konto: Passwort eines anderen Kontos setzen", async () => {
  await adminList();
  pick("Anna").dispatch("click");
  handlers["POST /api/auth/users/password"] = () => response({});
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const form = detail().querySelector("form");
  // Wie im Browser: benannter Zugriff form.password auf das Feld mit diesem name
  form.password = form.querySelector('[type="password"]');
  form.password.value = "neu-geheim-1";
  form.dispatch("submit");
  await settle();
  check("Konto: Zurücksetzen sendet Name und Passwort", order().includes("POST /api/auth/users/password"), true);
  check("Konto: Zurücksetzen sendet das neue Passwort", requests.find((r) => r.path.endsWith("/password")).body, {
    name: "Anna",
    password: "neu-geheim-1",
  });
  check("Konto: Zurücksetzen meldet Erfolg", form.querySelector(".msg").textContent, "Neues Passwort für Anna gespeichert.");
});

await scenario("Konto: Kreis-Häkchen sendet die Freigabe", async () => {
  await adminList();
  handlers["POST /api/auth/users/access"] = () => usersReply(USERS);
  pick("Anna").dispatch("click");
  const kueche = boxes()[1];
  kueche.checked = true;
  kueche.dispatch("change");
  await settle();
  check("Konto: Kreis-Häkchen sendet Name, Kreise und Freigaben", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users/access",
    body: { name: "Anna", access: ["kueche"], flags: USER.flags },
  });
});

await scenario("Konto: Gruppe schaltet alle ihre Kreise", async () => {
  await adminList();
  handlers["POST /api/auth/users/access"] = () => usersReply(USERS);
  pick("Anna").dispatch("click");
  const group = boxes()[0];
  group.checked = true;
  group.dispatch("change");
  await settle();
  check("Konto: Gruppe sendet alle ihre Kreise", requests.at(-1).body.access, ["kueche", "wohnzi"]);
});

await scenario("Konto: Administrator hat keine Kreisauswahl", async () => {
  await adminList();
  check("Konto: Administrator zeigt keine Häkchen", boxes().length, 0);
});

await scenario("Konto: Passwortwechsel sendet altes und neues Passwort", async () => {
  buildPage(accountPage());
  const tab = new AccountTab(USER, circuits);
  await tab.load();
  handlers["POST /api/auth/password"] = () => response({});
  const form = $("account-password");
  form.old.value = "alt-geheim-1";
  form.password.value = "neu-geheim-1";
  form.repeat.value = "neu-geheim-1";
  form.dispatch("submit");
  await settle();
  check("Konto: Passwortwechsel sendet beide Passwörter", requests.at(-1).body, { old: "alt-geheim-1", new: "neu-geheim-1" });
  check("Konto: Passwortwechsel meldet Erfolg", form.querySelector(".msg").textContent, "Passwort geändert. Andere Geräte wurden abgemeldet.");
});

await scenario("Konto: Notfall-Token wird einmal angezeigt", async () => {
  const tab = await adminList();
  handlers["POST /api/auth/token"] = () => response({ emergency_token: "em_abc123" });
  $("account-token").password.value = PASSWORD;
  $("account-token").dispatch("submit");
  await settle();
  check("Konto: Token-Erzeugung sendet das Passwort", requests.at(-1).body, { password: PASSWORD });
  check("Konto: neuer Token steht im Bereich", $("account-token-value").children.length > 0, true);
  await tab.load(); // Öffnen des Reiters
  check("Konto: Öffnen des Reiters leert den Token", $("account-token-value").children.length, 0);
});

await scenario("Konto: index.html zeigt Kontenbereich nur Manager und Administratoren", async () => {
  const { readFile } = await import("node:fs/promises");
  const html = await readFile(new URL("index.html", staticUrl), "utf8");
  const tag = /<div\b[^>]*\bid="acc-users"[^>]*>/.exec(html)?.[0] ?? "";
  check("Konto: index.html markiert den Kontenbereich für Manager", /\sdata-manager(?=[\s=>/])/.test(tag), true);
  const token = /<div\b[^>]*\bid="acc-token"[^>]*>/.exec(html)?.[0] ?? "";
  check("Konto: index.html markiert den Token-Bereich für Administratoren", /\sdata-admin(?=[\s=>/])/.test(token), true);
});


// ---------------------------------------------------------------- Konnektoren

const SIGNAL_TYPE = TYPES.find((type) => type.fields.some((f) => f.kind === "signals"));
const item = (over = {}) => ({
  id: "c1",
  name: "Dach",
  type: SIGNAL_TYPE.type,
  interval: 5,
  enabled: true,
  config: {},
  status: { state: "ok", error: null, signals: [] },
  ...over,
});
const field = (kind) => SIGNAL_TYPE.fields.filter((f) => f.kind === kind);
const plainFields = () => SIGNAL_TYPE.fields.filter((f) => f.kind === "text" || f.kind === "password");

await scenario("Konnektor: leere Liste", async () => {
  buildPage(connectorsPage());
  const tab = new ConnectorsTab();
  await tab.load();
  check("Konnektor: leere Liste erklärt sich selbst", $("conn-list").children.map((li) => li.textContent), [
    "Noch kein Konnektor eingerichtet.",
  ]);
  check("Konnektor: keine Meldung bei leerer Liste", $("conn-msg").textContent, "");
});

await scenario("Konnektor: Liste zeigt Zustand und Werte", async () => {
  buildPage(connectorsPage());
  currentItems = [
    item({ status: { state: "ok", error: null, signals: [{ name: "leistung", value: 1234.5, unit: "W" }, { name: "soc", value: null, unit: "%" }] } }),
    item({ id: "c2", name: "Keller", status: { state: "error", error: "Keine Antwort", signals: [] } }),
  ];
  const tab = new ConnectorsTab();
  await tab.load();
  const rows = $("conn-list").children;
  check("Konnektor: Liste nennt Name und Kennung", rows.map((r) => r.querySelector("strong").textContent), ["Dach (c1)", "Keller (c2)"]);
  check("Konnektor: Zeile nennt Typ, Zustand und Werte", rows.map((r) => r.querySelector("small").textContent), [
    `${SIGNAL_TYPE.label} · verbunden · leistung 1.234,5 W · soc –`,
    `${SIGNAL_TYPE.label} · Fehler · Keine Antwort`,
  ]);
  check("Konnektor: Punkt zeigt den Zustand", rows.map((r) => [...r.querySelector("span").classes].at(-1)), ["ok", "error"]);
});

await scenario("Konnektor: neues Formular mit Typwechsel", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  check("Konnektor: Formular ist nach „Hinzufügen“ offen", $("conn-form").hidden, false);
  check("Konnektor: Vorwahl ist der erste Typ", $("conn-form").querySelector("[name=type]").value, TYPES[0].type);
  check("Konnektor: Kategorie ist zunächst Alle", $("conn-form").querySelector("[name=category]").value, "");

  const typeSelect = $("conn-form").querySelector("[name=type]");
  typeSelect.value = SIGNAL_TYPE.type;
  typeSelect.dispatch("change");
  check("Konnektor: Typwechsel baut das Formular neu", $("conn-form").querySelector("[name=type]").value, SIGNAL_TYPE.type);
  const typeKeys = (type) => type.fields.filter((f) => f.kind !== "signals").map((f) => f.key);
  const inForm = (key) => $("conn-form").querySelector(`[name=${key}]`) !== null;
  check("Konnektor: Felder des neuen Typs sind da", typeKeys(SIGNAL_TYPE).every(inForm), true);
  const onlyOld = typeKeys(TYPES[0]).filter((key) => !typeKeys(SIGNAL_TYPE).includes(key));
  check("Konnektor: Felder des alten Typs sind weg", onlyOld.some(inForm), false);
  check("Konnektor: der Vorwahltyp unterscheidet sich vom gewählten", TYPES[0].type !== SIGNAL_TYPE.type, true);
});

await scenario("Konnektor: Eingaben landen in der Speicherung", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  const typeSelect = $("conn-form").querySelector("[name=type]");
  typeSelect.value = SIGNAL_TYPE.type;
  typeSelect.dispatch("change");

  const form = $("conn-form");
  const expected = {};
  for (const f of plainFields()) {
    expected[f.key] = `wert-${f.key}`;
    form.querySelector(`[name=${f.key}]`).value = expected[f.key];
  }
  for (const f of field("select")) expected[f.key] = f.options[0].value;
  form.querySelector("[name=name]").value = "Neu";
  form.querySelector("[name=interval]").value = "10";
  const row = form.querySelector(".sig-row");
  row.querySelector("[name=sig_name]").value = "leistung";
  row.querySelector("[name=sig_path]").value = "pfad";
  row.querySelector("[name=sig_factor]").value = "1,5";
  row.querySelector("[name=sig_unit]").value = "W";
  expected.signals = [{ name: "leistung", path: "pfad", factor: "1,5", unit: "W" }];

  const body = tab.collect();
  check("Konnektor: Typ, Name, Intervall und Aktiv", [body.type, body.name, body.interval, body.enabled], [SIGNAL_TYPE.type, "Neu", "10", true]);
  check("Konnektor: jedes Feld mit seinem Wert", body.config, expected);

  // Der gesendete Body muss genau die gesammelten Eingaben tragen, nicht nur den Namen
  handlers["POST /api/connectors"] = () => response({});
  await tab.save();
  await settle();
  check("Konnektor: Speichern sendet alle Eingaben", requests.find((r) => r.method === "POST").body, {
    type: SIGNAL_TYPE.type,
    name: "Neu",
    interval: "10",
    enabled: true,
    config: expected,
  });
});

await scenario("Konnektor: Auswahlfelder und Aktiv-Schalter weichen von den Vorgaben ab", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  const withSelects = TYPES.find((type) => type.fields.filter((f) => f.kind === "select").length > 1);
  check("Konnektor: ein Typ mit mehreren Auswahlfeldern ist vorhanden", withSelects !== undefined, true);
  if (!withSelects) return;
  const typeSelect = $("conn-form").querySelector("[name=type]");
  typeSelect.value = withSelects.type;
  typeSelect.dispatch("change");
  const form = $("conn-form");
  const expected = {};
  check("Konnektor: neuer Konnektor ist vorab aktiv", tab.collect().enabled, true);
  for (const f of withSelects.fields.filter((f) => f.kind === "select")) {
    expected[f.key] = f.options.at(-1).value; // nicht die erste Option: die Vorgabe würde sonst jeden Fehler verdecken
    check(`Konnektor: ${f.key} hat mehrere Optionen`, f.options.length > 1, true);
    check(`Konnektor: ${f.key} startet mit der ersten Option`, tab.collect().config[f.key], f.options[0].value);
    form.querySelector(`[name=${f.key}]`).value = expected[f.key];
  }
  form.querySelector("[name=enabled]").checked = false;
  const body = tab.collect();
  check("Konnektor: Auswahlfelder liefern die gewählten Werte", Object.fromEntries(Object.keys(expected).map((key) => [key, body.config[key]])), expected);
  check("Konnektor: ausgeschalteter Konnektor meldet enabled false", body.enabled, false);
});

await scenario("Konnektor: Werte-Liste fügt Zeilen hinzu und entfernt sie", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  const typeSelect = $("conn-form").querySelector("[name=type]");
  typeSelect.value = SIGNAL_TYPE.type;
  typeSelect.dispatch("change");

  const form = $("conn-form");
  const add = form.querySelectorAll("button").find((b) => b.textContent === "Wert hinzufügen");
  add.dispatch("click");
  const rows = form.querySelectorAll(".sig-row");
  check("Konnektor: „Wert hinzufügen“ legt eine zweite Zeile an", rows.length, 2);
  rows[0].querySelector("[name=sig_name]").value = "eins";
  rows[1].querySelector("[name=sig_name]").value = "zwei";
  rows[0].querySelector("button").dispatch("click");
  check("Konnektor: ✕ entfernt die Zeile", tab.collect().config.signals.map((s) => s.name), ["zwei"]);
});

await scenario("Konnektor: Bearbeiten zeigt den gespeicherten Stand", async () => {
  buildPage(connectorsPage());
  // Geheimnisse liefert die API nur als Maske (MASK), nie den Klartext
  const config = {};
  for (const f of plainFields()) config[f.key] = f.kind === "password" ? MASK : `gespeichert-${f.key}`;
  currentItems = [item({ config })];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(currentItems[0]);
  const form = $("conn-form");
  check("Konnektor: Bearbeiten nennt den Typ nur als Text", form.querySelector("p").textContent, `Typ: ${SIGNAL_TYPE.label}`);
  check("Konnektor: Bearbeiten zeigt den Namen", form.querySelector("[name=name]").value, "Dach");
  check("Konnektor: Bearbeiten zeigt die gespeicherten Werte", Object.fromEntries(plainFields().map((f) => [f.key, form.querySelector(`[name=${f.key}]`).value])), config);
  check("Konnektor: Bearbeiten behält die Kennung", tab.collect().id, "c1");
  // Ungeändertes Geheimnis geht als Maske zurück, damit der gespeicherte Wert erhalten bleibt
  check(
    "Konnektor: unverändertes Geheimnis wird als Maske gesendet",
    plainFields().filter((f) => f.kind === "password").map((f) => tab.collect().config[f.key]),
    plainFields().filter((f) => f.kind === "password").map(() => MASK),
  );
});

await scenario("Konnektor: Speichern schließt das Formular und lädt neu", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  $("conn-form").querySelector("[name=name]").value = "Neu";
  handlers["POST /api/connectors"] = () => {
    currentItems = [item({ id: "c9", name: "Neu", status: { state: "wait", error: null, signals: [] } })];
    return response({});
  };
  await tab.save();
  await settle();
  check("Konnektor: Speichern sendet die Eingaben", requests.find((r) => r.method === "POST").body.name, "Neu");
  check("Konnektor: Speichern schließt das Formular", $("conn-form").hidden, true);
  check("Konnektor: Speichern meldet Erfolg", $("conn-msg").textContent, "Gespeichert.");
  check("Konnektor: wartender Konnektor plant ein Nachladen", timers.length, 1);

  currentItems = [item({ id: "c9", name: "Neu" })];
  timers.shift()();
  await settle();
  check("Konnektor: nach dem Nachladen ist kein Timer mehr offen", timers.length, 0);
  check("Konnektor: Liste zeigt genau einen Eintrag", $("conn-list").children.length, 1);
  check("Konnektor: Liste nennt Name und Kennung des gespeicherten Konnektors", $("conn-list").children[0].querySelector("strong").textContent, "Neu (c9)");
  check("Konnektor: Liste zeigt den neuen Stand", $("conn-list").children[0].querySelector("small").textContent, `${SIGNAL_TYPE.label} · verbunden`);
});

await scenario("Konnektor: Speicherfehler bleibt im Formular", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  handlers["POST /api/connectors"] = () => response({ error: "Adresse fehlt" }, 400);
  const reads = () => requests.filter((r) => r.method === "GET").length;
  const before = reads();
  await tab.save();
  await settle();
  check("Konnektor: Speicherfehler steht im Formular", $("conn-form-msg").textContent, "Adresse fehlt");
  check("Konnektor: Formular bleibt bei Fehler offen", $("conn-form").hidden, false);
  check("Konnektor: bei Fehler keine Neuladung", reads() - before, 0);
});

await scenario("Konnektor: Verbindungstest zeigt die gelesenen Werte", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  handlers["POST /api/connectors/test"] = () =>
    response({
      ok: true,
      values: [
        { entity: "sensor.dach_leistung", value: 1234.5, unit: "W" },
        { entity: "sensor.dach_soc", value: null, problem: "nicht gefunden", unit: "%" },
      ],
    });
  await tab.test();
  await settle();
  check("Konnektor: Test meldet Erfolg", $("conn-form-msg").textContent, "Verbindung steht.");
  const lines = $("conn-result").querySelectorAll("li");
  check("Konnektor: Test zeigt jeden Wert", lines.map((li) => li.textContent), ["sensor.dach_leistung = 1.234,5 W", "sensor.dach_soc = – (nicht gefunden)"]);
  check("Konnektor: fehlender Wert ist als Fehler markiert", lines.map((li) => li.classList.contains("error")), [false, true]);

  handlers["POST /api/connectors/test"] = () => response({ ok: false, error: "Gerät antwortet nicht" });
  await tab.test();
  await settle();
  check("Konnektor: fehlgeschlagener Test meldet Keine Werte", $("conn-form-msg").textContent, "Keine Werte.");
  check("Konnektor: fehlgeschlagener Test nennt den Grund", $("conn-result").querySelector("p").textContent, "Gerät antwortet nicht");
});

await scenario("Konnektor: Löschen braucht Bestätigung", async () => {
  buildPage(connectorsPage());
  const dach = item();
  currentItems = [dach];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(dach);
  handlers["POST /api/connectors/delete"] = () => response({ error: "gesperrt" }, 400);
  confirmAnswer = false;
  await tab.remove(dach);
  check("Konnektor: Löschen ohne Bestätigung sendet nichts", requests.filter((r) => r.method === "POST").length, 0);

  confirmAnswer = true;
  await tab.remove(dach);
  await settle();
  check("Konnektor: Fehler beim Löschen steht im Formular", $("conn-form-msg").textContent, "gesperrt");
  check("Konnektor: Formular bleibt bei Löschfehler offen", $("conn-form").hidden, false);

  handlers["POST /api/connectors/delete"] = () => {
    currentItems = [];
    return response({});
  };
  await tab.remove(dach);
  await settle();
  check("Konnektor: Bestätigung nennt den Namen", confirmTexts.at(-1), "Konnektor „Dach“ löschen?");
  check("Konnektor: gelöschter Konnektor verschwindet aus der Liste", $("conn-list").children[0].textContent, "Noch kein Konnektor eingerichtet.");
  check("Konnektor: Löschen sendet die Kennung", requests.findLast((r) => r.path === "/api/connectors/delete"), {
    method: "POST",
    path: "/api/connectors/delete",
    body: { id: "c1" },
  });
  check("Konnektor: Löschen meldet Erfolg", $("conn-msg").textContent, "Gelöscht.");
  check("Konnektor: Löschen schließt das Formular", $("conn-form").hidden, true);
});

// Netzfehler (Ablehnung, kein HTTP-Fehler) dürfen nicht still als Erfolg enden
const buttonLabelled = (root, label) => root.querySelectorAll("button").find((b) => b.textContent === label);

await scenario("Konnektor: Schaltflächen lösen die Aktionen aus", async () => {
  buildPage(connectorsPage());
  currentItems = [item({ id: "c1", name: "Dach" })];
  const tab = new ConnectorsTab();
  await tab.load();
  $("conn-add").dispatch("click");
  check("Konnektor: „Hinzufügen“ öffnet das Formular", $("conn-form").hidden, false);
  buttonLabelled($("conn-form"), "Abbrechen").dispatch("click");
  check("Konnektor: „Abbrechen“ schließt das Formular", $("conn-form").hidden, true);

  buttonLabelled($("conn-list").children[0], "Bearbeiten").dispatch("click");
  check("Konnektor: „Bearbeiten“ zeigt den gespeicherten Namen", $("conn-form").querySelector("[name=name]").value, "Dach");

  handlers["POST /api/connectors/test"] = () => response({ status: { state: "ok", error: null, signals: [] } });
  buttonLabelled($("conn-form"), "Verbindung testen").dispatch("click");
  await settle();
  check("Konnektor: „Verbindung testen“ sendet den Test", requests.at(-1).path, "/api/connectors/test");

  handlers["POST /api/connectors"] = () => response({});
  buttonLabelled($("conn-form"), "Speichern").dispatch("click");
  await settle();
  const saved = requests.filter((r) => r.method === "POST" && r.path === "/api/connectors").at(-1);
  check("Konnektor: „Speichern“ sendet die Eingaben", saved?.body?.name, "Dach");

  buttonLabelled($("conn-list").children[0], "Bearbeiten").dispatch("click");
  handlers["POST /api/connectors/delete"] = () => response({});
  buttonLabelled($("conn-form"), "Löschen").dispatch("click");
  await settle();
  check("Konnektor: „Löschen“ fragt nach", confirmTexts.length, 1);
  const removed = requests.findLast((r) => r.method === "POST");
  check("Konnektor: „Löschen“ sendet die Kennung des angezeigten Konnektors", [removed?.path, removed?.body], [
    "/api/connectors/delete",
    { id: "c1" },
  ]);
});

await scenario("Konnektor: Netzfehler beim Test bleibt sichtbar", async () => {
  buildPage(connectorsPage());
  currentItems = [];
  const tab = new ConnectorsTab();
  await tab.load();
  tab.edit(null);
  handlers["POST /api/connectors/test"] = () => Promise.reject(new TypeError("Failed to fetch"));
  await tab.test();
  await settle();
  check("Konnektor: Netzfehler beim Test steht im Formular", $("conn-form-msg").textContent, "Failed to fetch");
  check("Konnektor: Netzfehler ist als Fehler markiert", $("conn-form-msg").classList.contains("error"), true);
});

await settle(); // eine späte unbehandelte Ablehnung soll noch in die Ausgabe kommen
console.log(JSON.stringify({ checks: results }));
