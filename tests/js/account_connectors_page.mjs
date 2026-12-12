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

const TIMEOUT_TEXT = "Server antwortet nicht. Eine Änderung kann trotzdem gespeichert sein.";
const READ_TIMEOUT_TEXT = "Server antwortet nicht.";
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
  check("Konto: eigene Rolle sendet Name und Rolle", requests.findLast((q) => q.method === "POST"), {
    method: "POST",
    path: "/api/auth/users/role",
    body: { name: "Chef", role: "user" },
  });
  check("Konto: eigene Rolle lädt die Seite neu", reloads, 1);
});

// Die Attrappe oben setzt das Zurücksetzen-Formular selbst auf verborgen; hier wird die echte index.html geprüft
await scenario("Konto: Zurücksetzen-Formular startet in index.html verborgen", async () => {
  const { readFile } = await import("node:fs/promises");
  const html = await readFile(new URL("index.html", staticUrl), "utf8");
  // Reihenfolge der Attribute egal: das Formular über seine id finden, dann auf „hidden“ prüfen
  const tag = /<form\b[^>]*\bid="account-reset"[^>]*>/.exec(html)?.[0] ?? "";
  check("Konto: index.html blendet das Zurücksetzen-Formular aus", /\shidden(?=[\s=>/])/.test(tag), true);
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

// Gemeinsame Hilfe: Antwort, die der Test von Hand freigibt
const deferred = (queue) => () => new Promise((resolve) => queue.push(resolve));
const roleOf = (index) => $("account-users").children[index].querySelector("select").value;
// Namen der angezeigten Konten: prüft, welche Zeilen stehen, nicht nur wie viele
const accountNames = () => [...$("account-users").children].map((li) => li.querySelector("strong").textContent);

await scenario("Konto: Änderungen laufen nacheinander und die letzte Antwort bleibt sichtbar", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  await settle();
  check("Konto: die zweite Änderung wartet auf die erste", pending.length, 1);
  pending[0](usersReply([ADMIN, { name: "Anna", role: "user" }]));
  await settle();
  check("Konto: danach geht die zweite Änderung hinaus", requests.map((r) => r.body.role), ["user", "admin"]);
  pending[1](usersReply(sortedUsers));
  await Promise.all([first, second]);
  check("Konto: die letzte Antwort bleibt sichtbar", roleOf(1), "admin");
});

await scenario("Konto: Fehler der ersten Änderung lädt vor der zweiten nach", async () => {
  buildPage(accountPage());
  const pending = [];
  const reloads = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = deferred(reloads);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  await settle();
  pending[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  check("Konto: die zweite Änderung wartet auf die Nachladung", requests.map((r) => `${r.method} ${r.path}`), [
    "POST /api/auth/users/role",
    "GET /api/auth/users",
  ]);
  reloads[0](usersReply(USERS));
  await settle();
  check("Konto: Fehlertext steht vor der zweiten Antwort", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
  check("Konto: Liste zeigt den gespeicherten Stand vor der zweiten Antwort", roleOf(1), "user");
  check("Konto: danach geht die zweite Änderung hinaus", requests.at(-1).body, { name: "Anna", role: "admin" });
  pending[1](usersReply(sortedUsers));
  const results = await Promise.all([first, second]);
  check("Konto: erste Änderung meldet Misserfolg, zweite Erfolg", results, [false, true]);
  check("Konto: Meldung stammt von der zweiten Änderung", $("account-users-msg").textContent, "Gespeichert.");
  check("Konto: Liste zeigt den Stand der zweiten Änderung", roleOf(1), "admin");
});

await scenario("Konto: Fehlermeldung der letzten Änderung bleibt stehen", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  await settle();
  pending[0](usersReply(sortedUsers));
  await settle();
  pending[1](response({ error: "Der letzte Administrator bleibt." }, 400));
  await Promise.all([first, second]);
  check("Konto: Fehlermeldung bleibt stehen", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
  check("Konto: Liste zeigt den Server-Stand nach dem Fehler", roleOf(1), "user");
});

await scenario("Konto: fehlgeschlagene Anlage hält die Schlange nicht an", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users"] = () => response({ error: "Name vergeben" }, 400);
  handlers["POST /api/auth/users/role"] = () => usersReply(sortedUsers);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.password.value = "geheim";
  const adding = tab.addUser(form).catch((err) => err.message);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  check("Konto: Anlage meldet den Fehler an den Aufrufer", await adding, "Name vergeben");
  check("Konto: spätere Änderung läuft trotz Fehler", await changing, true);
  check("Konto: Liste zeigt die spätere Änderung", roleOf(1), "admin");
  check(
    "Konto: nach dem Fehler lädt die Anlage nach, erst dann läuft die Änderung",
    requests.map((r) => `${r.method} ${r.path}`),
    ["POST /api/auth/users", "GET /api/auth/users", "POST /api/auth/users/role"],
  );
  check("Konto: Eingaben bleiben nach dem Fehler für einen neuen Versuch stehen", [form.account.value, form.password.value], ["Bert", "geheim"]);
});

await scenario("Konto: Token bleibt bei wartenden Änderungen und Fehlern stehen", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const first = tab.change("/api/auth/users/role", { name: "Anna", role: "user" });
  const second = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  $("account-token-value").append(node("code", {}, "NOTFALL-TOKEN"));
  await settle();
  pending[0](response({ error: "Der letzte Administrator bleibt." }, 400));
  await settle();
  pending[1](usersReply(sortedUsers));
  await Promise.all([first, second]);
  check("Konto: frisches Token bleibt nach Fehler und Nachladung", $("account-token-value").children.length, 1);
});

await scenario("Konto: fehlgeschlagene Änderung leert kein frisches Token", async () => {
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

await scenario("Konto: Öffnen leert das Token auch, wenn die Schlange noch arbeitet", async () => {
  buildPage(accountPage());
  const pending = [];
  handlers["POST /api/auth/users/role"] = deferred(pending);
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  $("account-token-value").append(node("code", {}, "NOTFALL-TOKEN"));
  const opening = tab.load();
  check("Konto: Token ist beim Öffnen sofort weg", $("account-token-value").children.length, 0);
  await settle();
  pending[0](usersReply(sortedUsers));
  await Promise.all([changing, opening]);
});

await scenario("Konto: zwei Öffnungen laden nacheinander, die letzte bleibt sichtbar", async () => {
  buildPage(accountPage());
  const loads = [];
  handlers["GET /api/auth/users"] = deferred(loads);
  const tab = new AccountTab(ADMIN);
  const older = tab.load();
  const newer = tab.load();
  await settle();
  check("Konto: die zweite Öffnung wartet auf die erste", loads.length, 1);
  loads[0](usersReply(USERS));
  await settle();
  loads[1](usersReply(sortedUsers));
  await Promise.all([older, newer]);
  check("Konto: neuere Öffnung bleibt sichtbar", roleOf(1), "admin");
});

await scenario("Konto: Öffnen während einer Änderung zeigt nach ihr den Stand mit ihr", async () => {
  buildPage(accountPage());
  const roles = [];
  const loads = [];
  handlers["POST /api/auth/users/role"] = deferred(roles);
  handlers["GET /api/auth/users"] = deferred(loads);
  const tab = new AccountTab(ADMIN);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  const opening = tab.load();
  await settle();
  check("Konto: die Öffnung wartet auf die Änderung", loads.length, 0);
  roles[0](usersReply(sortedUsers));
  await settle();
  check("Konto: die Öffnung fragt nach der Änderung genau einmal ab", loads.length, 1);
  loads[0](usersReply([...sortedUsers, { name: "Cleo", role: "user" }])); // Stand der Öffnung ist neuer als die Antwort der Änderung
  await Promise.all([changing, opening]);
  check("Konto: Öffnung während Änderung zeigt zuletzt den Stand der Öffnung", $("account-users").children.length, 3);
});

await scenario("Konto: Öffnen während einer Anlage zeigt nach ihr den Stand mit ihr", async () => {
  buildPage(accountPage());
  const adds = [];
  const loads = [];
  handlers["POST /api/auth/users"] = deferred(adds);
  handlers["GET /api/auth/users"] = deferred(loads);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "user";
  form.password.value = "geheim";
  const adding = tab.addUser(form);
  const opening = tab.load();
  const withBert = [ADMIN, USER, { name: "Bert", role: "user" }];
  await settle();
  adds[0](usersReply(withBert));
  await settle();
  check("Konto: die Öffnung fragt nach der Anlage genau einmal ab", loads.length, 1);
  loads[0](usersReply([...withBert, { name: "Cleo", role: "user" }])); // Stand der Öffnung ist neuer als die Antwort der Anlage
  await Promise.all([adding, opening]);
  check("Konto: Öffnung während Anlage zeigt zuletzt den Stand der Öffnung", $("account-users").children.length, 4);
});

await scenario("Konto: Netzfehler der Nachladung hält die Schlange nicht an", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => response({ error: "Der letzte Administrator bleibt." }, 400);
  let reload = 0;
  handlers["GET /api/auth/users"] = () => {
    if (++reload === 1) throw new TypeError("Failed to fetch"); // fetch selbst scheitert, keine HTTP-Antwort
    return usersReply(sortedUsers);
  };
  const tab = new AccountTab(ADMIN);
  const saved = await tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  check("Konto: Änderung meldet Misserfolg trotz Netzfehler der Nachladung", saved, false);
  check("Konto: die Meldung der Änderung bleibt stehen", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
  await tab.load();
  check("Konto: spätere Öffnung läuft nach fehlgeschlagener Nachladung", roleOf(1), "admin");
});

await scenario("Konto: hängende Anfrage endet nach der Frist und gibt die Schlange frei", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => new Promise(() => {}); // antwortet nie
  handlers["GET /api/auth/users"] = () => usersReply(sortedUsers);
  const tab = new AccountTab(ADMIN);
  const hanging = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  const opening = tab.load();
  await settle();
  check("Konto: die Öffnung wartet auf die hängende Anfrage", requests.length, 1);
  check("Konto: die Frist der Anfrage beträgt 20 Sekunden", delays[0], 20000);
  timers[0](); // die Frist der hängenden Anfrage läuft ab
  check("Konto: hängende Änderung meldet Misserfolg", await hanging, false);
  await opening;
  check("Konto: danach lädt die Öffnung die Liste", roleOf(1), "admin");
  check("Konto: die Meldung der Änderung nennt die Frist", $("account-users-msg").textContent, TIMEOUT_TEXT);
});

await scenario("Konto: Frist gilt auch für den Antworttext", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => ({ ok: true, status: 200, json: () => new Promise(() => {}) }); // Köpfe da, Körper bleibt aus
  const tab = new AccountTab(ADMIN);
  const opening = tab.load();
  await settle();
  check("Konto: die Frist gilt ab Anfragebeginn 20 Sekunden", delays[0], 20000);
  timers[0]();
  await opening;
  check("Konto: ausbleibender Antworttext endet mit der Fristmeldung", $("account-users-msg").textContent, READ_TIMEOUT_TEXT);
  check("Konto: ausbleibender Antworttext lässt die Liste leer", $("account-users").children.length, 0);
});

await scenario("Konto: ausbleibender Antworttext einer Änderung endet mit der Fristmeldung", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users/role"] = () => ({ ok: true, status: 200, json: () => new Promise(() => {}) });
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  await settle();
  timers[0]();
  check("Konto: Änderung ohne Antworttext meldet Misserfolg", await changing, false);
  check("Konto: Meldung nennt die Frist und die mögliche Speicherung", $("account-users-msg").textContent, TIMEOUT_TEXT);
});

await scenario("Konto: verspätete Frist nach erfolgreicher Antwort ändert nichts", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  await tab.load();
  timers[0](); // die Frist läuft erst nach der Antwort ab
  await settle();
  check("Konto: der Timer der Anfrage wurde nach der Antwort aufgeräumt", [...cleared], [1]);
  check("Konto: Liste bleibt nach verspäteter Frist stehen", $("account-users").children.length, 2);
  check("Konto: verspätete Frist meldet nichts", $("account-users-msg").textContent, "");
});

await scenario("Konto: Abmeldung (401) mit Antworttext lädt die Seite neu und meldet den Grund", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => ({ ok: false, status: 401, json: async () => ({ error: "Nicht angemeldet" }) });
  const tab = new AccountTab(ADMIN);
  await tab.load();
  check("Konto: 401 lädt die Seite neu", reloads, 1);
  check("Konto: 401 meldet den Fehlertext", $("account-users-msg").textContent, "Nicht angemeldet");
  check("Konto: der Timer wird auch nach einem Fehler aufgeräumt", [...cleared], [1]);
});

await scenario("Konto: Abmeldung (401) mit ausbleibendem Antworttext lädt die Seite trotzdem neu", async () => {
  buildPage(accountPage());
  handlers["GET /api/auth/users"] = () => ({ ok: false, status: 401, json: () => new Promise(() => {}) });
  const tab = new AccountTab(ADMIN);
  const opening = tab.load();
  await settle();
  check("Konto: 401 lädt die Seite schon vor dem Ende der Frist neu", reloads, 1);
  timers[0]();
  await opening;
  check("Konto: danach steht die Fristmeldung", $("account-users-msg").textContent, READ_TIMEOUT_TEXT);
});

await scenario("Konto: Eingaben während des Wartens bleiben nach der Anlage stehen", async () => {
  buildPage(accountPage());
  const roles = [];
  const adds = [];
  handlers["POST /api/auth/users/role"] = deferred(roles);
  handlers["POST /api/auth/users"] = deferred(adds);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "user";
  form.password.value = "geheim";
  const changing = tab.change("/api/auth/users/role", { name: "Anna", role: "admin" });
  const adding = tab.addUser(form);
  form.account.value = "Cleo"; // der Nutzer tippt weiter, während die Anlage wartet
  await settle();
  roles[0](usersReply(sortedUsers));
  await settle();
  adds[0](usersReply([ADMIN, USER, { name: "Bert", role: "user" }]));
  await Promise.all([changing, adding]);
  check("Konto: neue Eingabe bleibt nach der Anlage stehen", form.account.value, "Cleo");
  check("Konto: der gesendete Name ist der alte", requests.at(-1).body.name, "Bert");
  check("Konto: das gesendete Passwort bleibt nicht im Formular", form.password.value, "");
});

await scenario("Konto: unveränderte Eingaben werden nach der Anlage geleert", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users"] = () => usersReply([ADMIN, USER, { name: "Bert", role: "user" }]);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "admin";
  form.password.value = "geheim";
  const text = await tab.addUser(form);
  check("Konto: Anlage meldet Erfolg", text, "Konto angelegt.");
  check("Konto: Formular ist leer", [form.account.value, form.password.value], ["", ""]);
  check("Konto: Rolle ist wieder Benutzer", form.role.value, "user");
});

await scenario("Konto: zweiter Klick auf Löschen löscht nicht noch einmal", async () => {
  const tab = await adminList();
  const deletes = [];
  handlers["POST /api/auth/users/delete"] = deferred(deletes);
  const remove = $("account-users").children[1].querySelector("button");
  remove.dispatch("click");
  remove.dispatch("click");
  await settle();
  check("Konto: nur eine Bestätigung bei doppeltem Klick", confirmTexts.length, 1);
  check("Konto: nur eine Löschanfrage bei doppeltem Klick", deletes.length, 1);
  deletes[0](usersReply([ADMIN]));
  await settle();
  check("Konto: Löschen meldet Erfolg", $("account-users-msg").textContent, "Gespeichert.");
  check("Konto: Liste ohne das gelöschte Konto", accountNames(), ["Chef"]);
  // Anna kommt zurück (anderes Gerät): die Löschung ist wieder möglich, die Sperre wurde freigegeben
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  await tab.load();
  handlers["POST /api/auth/users/delete"] = () => usersReply([ADMIN]);
  $("account-users").children[1].querySelector("button").dispatch("click");
  await settle();
  check("Konto: nach Erfolg fragt ein neuer Klick erneut", confirmTexts.length, 2);
  check("Konto: nach Erfolg geht eine zweite Löschanfrage hinaus", requests.filter((r) => r.path === "/api/auth/users/delete").length, 2);
});

await scenario("Konto: nach fehlgeschlagener Löschung geht ein neuer Versuch", async () => {
  await adminList();
  handlers["POST /api/auth/users/delete"] = () => response({ error: "gesperrt" }, 400);
  const asked = confirmTexts.length;
  $("account-users").children[1].querySelector("button").dispatch("click");
  await settle();
  check("Konto: fehlgeschlagene Löschung meldet den Grund", $("account-users-msg").textContent, "gesperrt");
  handlers["POST /api/auth/users/delete"] = () => usersReply([ADMIN]);
  $("account-users").children[1].querySelector("button").dispatch("click");
  await settle();
  check("Konto: zweiter Versuch fragt erneut", confirmTexts.length - asked, 2);
  check("Konto: zweiter Versuch löscht das Konto", accountNames(), ["Chef"]);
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
await scenario("Konto: Anlegen-Formular sendet beim Absenden", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users"] = () => usersReply([ADMIN, USER, { name: "Bert", role: "user" }]);
  new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "user";
  form.password.value = "geheim";
  form.dispatch("submit");
  await settle();
  check("Konto: Absenden legt das Konto an", requests.at(-1), {
    method: "POST",
    path: "/api/auth/users",
    body: { name: "Bert", role: "user", password: "geheim" },
  });
  check("Konto: Liste zeigt das neue Konto", accountNames(), ["Chef", "Anna", "Bert"]);
});

// Schaltfläche einer Zeile oder des Formulars über ihre Beschriftung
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

await scenario("Konto: hängende Anlage endet nach der Frist und gibt die Schlange frei", async () => {
  buildPage(accountPage());
  handlers["POST /api/auth/users"] = () => new Promise(() => {}); // antwortet nie
  handlers["GET /api/auth/users"] = () => usersReply(USERS);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.password.value = "geheim";
  const adding = tab.addUser(form).catch((err) => err.message);
  const opening = tab.load();
  await settle();
  check("Konto: die Anlage hat eine Frist von 20 Sekunden", delays[0], 20000);
  timers[0]();
  check("Konto: hängende Anlage meldet die Frist", await adding, TIMEOUT_TEXT);
  await opening;
  check("Konto: danach lädt die Öffnung die Liste mit eigener Frist", [...delays], [20000, 20000, 20000]);
  check("Konto: das Formular bleibt nach der Frist stehen", [form.account.value, form.password.value], ["Bert", "geheim"]);
});

await scenario("Konto: scheitert die eigene Rollenänderung, lädt die Seite nicht neu", async () => {
  const tab = await adminList();
  handlers["POST /api/auth/users/role"] = () => response({ error: "Der letzte Administrator bleibt." }, 400);
  await tab.setRole(ADMIN.name, "user");
  check("Konto: Seite bleibt nach gescheiterter eigener Änderung stehen", reloads, 0);
  check("Konto: der Grund wird gemeldet", $("account-users-msg").textContent, "Der letzte Administrator bleibt.");
});

await scenario("Konto: nach dem Warten bleibt stehen, was der Nutzer geändert hat", async () => {
  buildPage(accountPage());
  const adds = [];
  handlers["POST /api/auth/users"] = deferred(adds);
  const tab = new AccountTab(ADMIN);
  const form = $("account-add");
  form.account.value = "Bert";
  form.role.value = "admin";
  form.password.value = "geheim";
  const adding = tab.addUser(form);
  await settle();
  form.role.value = "user"; // nur die Rolle ändert sich, der Name bleibt
  adds[0](usersReply([ADMIN, USER, { name: "Bert", role: "admin" }]));
  await adding;
  check("Konto: geänderte Rolle bleibt, der Name auch", [form.account.value, form.role.value], ["Bert", "user"]);

  const more = [];
  handlers["POST /api/auth/users"] = deferred(more);
  form.account.value = "Cleo";
  form.role.value = "user";
  form.password.value = "alt";
  const second = tab.addUser(form);
  await settle();
  form.password.value = "neu"; // nur das Passwort ändert sich
  more[0](usersReply([ADMIN, USER, { name: "Cleo", role: "user" }]));
  await second;
  check("Konto: neues Passwort bleibt stehen", form.password.value, "neu");
  check("Konto: der abgesendete Name wird geleert", form.account.value, "");
});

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

await settle(); // eine späte unbehandelte Ablehnung soll noch in die Ausgabe kommen
console.log(JSON.stringify({ checks: results }));
