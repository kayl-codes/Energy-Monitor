// Prüfhelfer für tests/test_account_connectors.py: Führt die echten Reiter static/account.js und
// static/connectors.js in Node aus. Ein kleiner DOM-Baum (Elemente, Auswahllisten, Ereignisse, Suche
// nach id, Name, Klasse), eine Fetch-Attrappe mit festgelegten Antworten und Zeitgeber, die der Test
// von Hand auslöst. Gemeldet wird je Prüfung {name, got, want}; der Python-Test vergleicht.
// Aufruf: node account_connectors_page.mjs <static-URL mit / am Ende> <JSON: Konnektor-Typen> <JSON: Kategorien>
// Kein Browser, keine Pakete.

const [staticUrl, typesJson, categoriesJson, MASK] = process.argv.slice(2);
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
  const attr = /^\[([\w-]+)=["']?([^"'\]]+)["']?\]$/.exec(selector);
  if (attr) return node.attrs[attr[1]] === attr[2];
  if (selector.startsWith(".")) return node.classes.has(selector.slice(1));
  if (/^[a-z]+$/.test(selector)) return node.tagName === selector.toUpperCase();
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
    this.textContent = "";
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

function accountPage() {
  const password = ["password", "input", "password"];
  // Wie in index.html: Das Zurücksetzen-Formular startet verborgen und zeigt sich erst mit fremden Konten
  const resetForm = namedForm("account-reset", [["account", "select"], password]);
  resetForm.hidden = true;
  return [
    node("div", { id: "account-who" }),
    node("button", { id: "account-logout" }),
    node("output", { id: "account-logout-msg" }),
    namedForm("account-password", [["old", "input", "password"], ["password", "input", "password"], ["repeat", "input", "password"]]),
    namedForm("account-add", [["account", "input", "text"], ["role", "select"], password]),
    resetForm,
    namedForm("account-token", [password]),
    node("div", { id: "account-token-value" }),
    node("ul", { id: "account-users" }),
    node("output", { id: "account-users-msg" }),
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

globalThis.fetch = (path, opts = {}) => {
  const method = opts.method ?? "GET";
  const body = opts.body ? JSON.parse(opts.body) : null;
  requests.push({ method, path, body });
  const key = `${method} ${path}`;
  if (handlers[key]) return Promise.resolve(handlers[key](body));
  if (key === "GET /api/connectors") return Promise.resolve(connectorsReply());
  // Eine Anfrage ohne Antwort-Festlegung ist ein Fehler des Tests, sonst bestehen Prüfungen wie „sendet nichts“ leer
  results.push({ name: `unerwartete Anfrage ${key}`, got: key, want: "festgelegte Antwort" });
  return Promise.resolve(response({}, 500));
};

const timers = [];
globalThis.setTimeout = (fn) => timers.push(fn);
globalThis.clearTimeout = () => {};

function reset() {
  handlers = {};
  requests.length = 0;
  reloads = 0;
  confirmTexts.length = 0;
  timers.length = 0;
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

const ADMIN = { name: "Chef", role: "admin" };
const USER = { name: "Anna", role: "user" };
const USERS = [ADMIN, USER];
const sortedUsers = [
  { name: "Chef", role: "admin" },
  { name: "Anna", role: "admin" },
];

await scenario("Konto: Kopfzeile und Rollenauswahl", () => {
  buildPage(accountPage());
  const tab = new AccountTab(ADMIN);
  check("Konto: Admin hat Admin-Rechte", tab.isAdmin, true);
  check("Konto: Kopfzeile nennt Name und Rolle", $("account-who").textContent, "Chef · Administrator");
  check("Konto: Neues Konto bietet beide Rollen", $("account-add").role.children.map((o) => o.value), ["admin", "user"]);
  check("Konto: Neues Konto ist vorab Benutzer", $("account-add").role.value, "user");
});

await scenario("Konto: Benutzer lädt keine Kontenliste", async () => {
  buildPage(accountPage());
  const tab = new AccountTab(USER);
  await tab.load();
  check("Konto: Benutzer ruft keine Kontenliste ab", requests.map((r) => r.path), []);
  check("Konto: Benutzer sieht keine Konten", $("account-users").children.length, 0);
  check("Konto: Zurücksetzen bleibt für Benutzer verborgen", $("account-reset").hidden, true);
});

// Admin-Liste: gemeinsamer Aufbau für die folgenden Prüfungen
async function adminList() {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  await tab.load();
  return tab;
}

await scenario("Konto: Admin-Liste mit gesperrtem eigenem Konto", async () => {
  await adminList();
  const rows = $("account-users").children;
  check("Konto: Liste zeigt jedes Konto", rows.map((r) => r.querySelector("strong").textContent), ["Chef", "Anna"]);
  check("Konto: eigenes Konto trägt den Hinweis", rows.map((r) => r.querySelector("small")?.textContent ?? null), ["das bist du", null]);
  check("Konto: eigenes Konto ist nicht löschbar", rows.map((r) => r.querySelector("button").disabled), [true, false]);
  check("Konto: Rolle je Konto vorausgewählt", rows.map((r) => r.querySelector("select").value), ["admin", "user"]);
  check("Konto: Zurücksetzen wählt nur fremde Konten", $("account-reset").account.children.map((o) => o.value), ["Anna"]);
  check("Konto: Zurücksetzen ist sichtbar", $("account-reset").hidden, false);
});

await scenario("Konto: Zurücksetzen bleibt verborgen, wenn kein fremdes Konto existiert", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply([ADMIN]);
  const tab = new AccountTab(ADMIN);
  await tab.load();
  check("Konto: allein als Admin bleibt Zurücksetzen verborgen", $("account-reset").hidden, true);
  check("Konto: allein als Admin hat Zurücksetzen keine Auswahl", $("account-reset").account.children.length, 0);
});

await scenario("Konto: Rollenwechsel", async () => {
  await adminList();
  handlers["POST /api/auth/users/role"] = () => usersReply(sortedUsers);
  const annaRole = $("account-users").children[1].querySelector("select");
  annaRole.value = "admin";
  annaRole.dispatch("change");
  await settle();
  check("Konto: Rollenwechsel sendet Name und Rolle", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users/role",
    body: { name: "Anna", role: "admin" },
  });
  check("Konto: Liste zeigt die Antwort", $("account-users").children[1].querySelector("select").value, "admin");
  check("Konto: fremdes Konto lädt die Seite nicht neu", reloads, 0);
  const own = $("account-users").children[0].querySelector("select");
  own.value = "user";
  own.dispatch("change");
  await settle();
  check("Konto: eigene Rolle lädt die Seite neu", reloads, 1);
});

// Die Attrappe oben setzt das Zurücksetzen-Formular selbst auf verborgen; hier wird die echte index.html geprüft
await scenario("Konto: Zurücksetzen-Formular startet in index.html verborgen", async () => {
  const { readFile } = await import("node:fs/promises");
  const html = await readFile(new URL("index.html", staticUrl), "utf8");
  // Reihenfolge der Attribute egal: das Formular über seine id finden, dann auf „hidden“ prüfen
  const tag = /<form\b[^>]*\bid="account-reset"[^>]*>/.exec(html)?.[0] ?? "";
  check("Konto: index.html blendet das Zurücksetzen-Formular aus", /\shidden[\s>]/.test(tag), true);
});

await scenario("Konto: Löschen braucht Bestätigung", async () => {
  await adminList();
  handlers["POST /api/auth/users/delete"] = () => usersReply([ADMIN]);
  const remove = $("account-users").children[1].querySelector("button");
  confirmAnswer = false;
  remove.dispatch("click");
  await settle();
  check("Konto: Löschen ohne Bestätigung sendet nichts", requests.filter((r) => r.method === "POST").length, 0);
  confirmAnswer = true;
  remove.dispatch("click");
  await settle();
  check("Konto: Bestätigung nennt das Konto", confirmTexts.at(-1), "Konto „Anna“ löschen?");
  check("Konto: Löschen sendet den Namen", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users/delete",
    body: { name: "Anna" },
  });
});

await scenario("Konto: veraltete Antwort überschreibt die neuere nicht", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => pending.push(resolve));
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  pending[1](usersReply(sortedUsers));
  await settle();
  pending[0](usersReply([ADMIN, { name: "Anna", role: "user" }]));
  await Promise.all([first, second]);
  check("Konto: neuere Antwort bleibt sichtbar", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: ältere Erfolgsmeldung überschreibt keine neuere Fehlermeldung", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => pending.push(resolve));
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  pending[1](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  pending[0](usersReply(sortedUsers));
  await Promise.all([first, second]);
  check("Konto: neuere Fehlermeldung bleibt stehen", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
});

await scenario("Konto: überholte Nachladung überschreibt die neuere Liste nicht", async () => {
  buildPage(accountPage());
  const pending = [];
  const reloads = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => pending.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => reloads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  pending[1](usersReply(sortedUsers));
  await settle();
  pending[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  check("Konto: überholte Änderung lädt nicht nach", reloads.length, 0);
  await Promise.all([first, second]);
  check("Konto: neuere Liste bleibt sichtbar", $("account-users").children[1].querySelector("select").value, "admin");
  check("Konto: neuere Erfolgsmeldung bleibt sichtbar", $("account-users-msg").textContent, "Gespeichert.");
});

await scenario("Konto: überholte Anlage lädt die neuere Liste nicht neu", async () => {
  buildPage(accountPage());
  const adds = [];
  const roles = [];
  const reloads = [];
  handlers["POST /api/auth/users"] = () => new Promise((resolve) => adds.push(resolve));
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => roles.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => reloads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "user";
  form.password.value = "geheim";
  const first = tab.addUser(form).catch(() => {});
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  roles[0](usersReply(sortedUsers));
  await settle();
  adds[0](response({ error: "Name vergeben" }, 400));
  await settle();
  check("Konto: überholte Anlage lädt nicht nach", reloads.length, 0);
  await Promise.all([first, second]);
  check("Konto: neuere Liste bleibt nach überholter Anlage", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: veraltetes Erstladen überschreibt die neuere Liste nicht", async () => {
  buildPage(accountPage());
  const loads = [];
  const roles = [];
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => loads.push(resolve));
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => roles.push(resolve));
  const tab = new AccountTab(ADMIN);
  const loading = tab.load();
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  roles[0](usersReply(sortedUsers));
  await settle();
  loads[0](usersReply([ADMIN, { name: "Anna", role: "user" }]));
  await Promise.all([loading, changing]);
  check("Konto: neuere Liste bleibt nach veraltetem Erstladen", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: veraltete Fehlschlag-Nachladung leert kein frisches Token", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => pending.push(resolve));
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  $("account-token-value").append(node("code", {}, "NOTFALL-TOKEN"));
  pending[1](usersReply(sortedUsers));
  await settle();
  pending[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await Promise.all([first, second]);
  check("Konto: frisches Token bleibt nach veralteter Änderung", $("account-token-value").children.length, 1);
});

await scenario("Konto: fehlgeschlagene aktuelle Änderung leert kein frisches Token", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => response({ error: "Der letzte Administrator bleibt." }, 400);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  $("account-token-value").append(node("code", {}, "NOTFALL-TOKEN"));
  await tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  check("Konto: Token bleibt nach fehlgeschlagener Änderung", $("account-token-value").children.length, 1);
});

await scenario("Konto: Öffnen des Reiters leert das Token", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  $("account-token-value").append(node("code", {}, "NOTFALL-TOKEN"));
  await tab.load();
  check("Konto: Öffnen leert das Token", $("account-token-value").children.length, 0);
});

await scenario("Konto: zwei Öffnungen überschreiben die neuere Liste nicht", async () => {
  buildPage(accountPage());
  const loads = [];
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => loads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const older = tab.load();
  const newer = tab.load();
  loads[1](usersReply(sortedUsers));
  await settle();
  loads[0](usersReply(USERS));
  await Promise.all([older, newer]);
  check("Konto: neuere Öffnung bleibt sichtbar", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: Nachladung nach Fehler wird von einer neueren Öffnung überholt", async () => {
  buildPage(accountPage());
  const roles = [];
  const reloads = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => roles.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => reloads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  roles[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  const opening = tab.load();
  reloads[1](usersReply(sortedUsers));
  await settle();
  reloads[0](usersReply(USERS));
  await Promise.all([changing, opening]);
  check("Konto: neuere Öffnung bleibt nach überholter Nachladung", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: Öffnen während einer Änderung zeigt nach ihr keinen alten Stand", async () => {
  buildPage(accountPage());
  const roles = [];
  const loads = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => roles.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => loads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  const opening = tab.load();
  roles[0](usersReply(sortedUsers));
  await settle();
  loads[0](usersReply(USERS));
  await Promise.all([changing, opening]);
  check("Konto: Öffnung während Änderung zeigt nicht den Stand vor ihr", $("account-users").children[1].querySelector("select").value, "admin");
});

await scenario("Konto: überholte fehlgeschlagene Änderung verdrängt keine spätere Öffnung", async () => {
  buildPage(accountPage());
  const roles = [];
  const loads = [];
  handlers["POST /api/auth/users/role"] = () => new Promise((resolve) => roles.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => loads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  roles[1](usersReply(sortedUsers));
  await settle();
  const opening = tab.load();
  roles[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  loads[0](usersReply(USERS));
  await Promise.all([first, second, opening]);
  check("Konto: spätere Öffnung bleibt nach überholter Änderung", $("account-users").children[1].querySelector("select").value, "user");
  check("Konto: überholte Änderung lädt nicht nach, die Öffnung ist die einzige Abfrage", loads.length, 1);
});

await scenario("Konto: Öffnen während einer Anlage zeigt nach ihr keinen alten Stand", async () => {
  buildPage(accountPage());
  const adds = [];
  const loads = [];
  handlers["POST /api/auth/users"] = () => new Promise((resolve) => adds.push(resolve));
  handlers["GET /api/auth/users"] = () => new Promise((resolve) => loads.push(resolve));
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "user";
  form.password.value = "geheim";
  const adding = tab.addUser(form);
  const opening = tab.load();
  adds[0](usersReply([ADMIN, USER, { name: "Bert", role: "user" }]));
  await settle();
  loads[0](usersReply(USERS));
  await Promise.all([adding, opening]);
  check("Konto: neues Konto bleibt nach Öffnung während der Anlage", $("account-users").children.length, 3);
});

await scenario("Konto: Öffnen nach einer Änderung zeigt die geladene Liste", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => usersReply(sortedUsers);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  await tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  await tab.load();
  check("Konto: Öffnen nach Änderung zeigt die geladene Liste", $("account-users").children[1].querySelector("select").value, "user");
});

await scenario("Konto: Fehler lädt die Liste neu und meldet den Grund", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => response({ error: "Der letzte Administrator bleibt." }, 400);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const saved = await tab.change("/api/auth/users/role", { name: "Chef", role: "user" });
  check("Konto: Fehler meldet Misserfolg", saved, false);
  check("Konto: Fehlertext steht bei der Kontenliste", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
  check("Konto: Fehlertext ist als Fehler markiert", $("account-users-msg").classList.contains("error"), true);
  check("Konto: nach dem Fehler wird die Liste neu geladen", requests.at(-1).path, "/api/auth/users");
});

await scenario("Konto: Passwortwechsel", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/password"] = () => response({});
  const tab = new AccountTab(USER);
  check("Konto: Benutzer hat keine Admin-Rechte", tab.isAdmin, false);
  const form = $("account-password");
  form.old.value = "alt";
  form.password.value = "neu-1";
  form.repeat.value = "neu-1";
  form.dispatch("submit");
  await settle();
  check("Konto: Passwortwechsel sendet altes und neues Passwort", requests.at(-1), {
    method: "POST",
    path: "/api/auth/password",
    body: { old: "alt", new: "neu-1" },
  });
  check("Konto: Erfolgsmeldung nach dem Wechsel", form.querySelector(".msg").textContent, "Passwort geändert. Andere Geräte wurden abgemeldet.");
  check("Konto: Formular ist danach leer", [form.old.value, form.password.value, form.repeat.value], ["", "", ""]);

  requests.length = 0;
  form.old.value = "alt";
  form.password.value = "a";
  form.repeat.value = "b";
  form.dispatch("submit");
  await settle();
  check("Konto: abweichende Wiederholung sendet nichts", requests.length, 0);
  check("Konto: abweichende Wiederholung meldet den Fehler", form.querySelector(".msg").textContent, "Die Passwörter stimmen nicht überein.");
  check("Konto: Fehler ist als Fehler markiert", form.querySelector(".msg").classList.contains("error"), true);
});

await scenario("Konto: Notfall-Token wird einmal angezeigt", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/token"] = () => response({ emergency_token: "ABCD-1234" });
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const form = $("account-token");
  form.password.value = "pw";
  form.dispatch("submit");
  await settle();
  check("Konto: Token-Erzeugung sendet das Passwort", requests.at(-1), {
    method: "POST",
    path: "/api/auth/token",
    body: { password: "pw" },
  });
  check("Konto: Token steht im Anzeigefeld", $("account-token-value").children.filter((c) => c.tagName === "CODE").map((c) => c.textContent), ["ABCD-1234"]);
  check("Konto: Meldung weist auf den einmaligen Token hin", form.querySelector(".msg").textContent, "Neuer Token. Er wird nur jetzt angezeigt, der alte ist ungültig.");
  await tab.load();
  check("Konto: erneutes Laden entfernt den Token", $("account-token-value").children.length, 0);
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
  check("Konnektor: Liste zeigt den neuen Stand", $("conn-list").children[0].querySelector("small").textContent.startsWith(`${SIGNAL_TYPE.label} · verbunden`), true);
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
await scenario("Konto: Netzfehler meldet sich statt still zu bestehen", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  await tab.load();
  handlers["POST /api/auth/users/role"] = () => Promise.reject(new TypeError("Failed to fetch"));
  const saved = await tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  check("Konto: Netzfehler gilt nicht als Erfolg", saved, false);
  check("Konto: Netzfehler steht bei der Kontenliste", $("account-users-msg").textContent, "Failed to fetch");
  check("Konto: Netzfehler ist als Fehler markiert", $("account-users-msg").classList.contains("error"), true);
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

console.log(JSON.stringify({ checks: results }));
