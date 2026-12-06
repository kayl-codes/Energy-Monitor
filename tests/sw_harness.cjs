// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Führt static/sw.js mit nachgebauten Browser-Schnittstellen aus (Speicher, Netz, Ereignisse) und
// schreibt das Ergebnis eines Falls als JSON auf die Standardausgabe. Gestartet von tests/test_sw.py.
// Aufruf: node sw_harness.cjs <fall>
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const CURRENT = "energy-shell-v1"; // PREFIX + die Version, die loadWorker() einsetzt

function loadWorker() {
  const raw = fs.readFileSync(path.join(__dirname, "..", "static", "sw.js"), "utf8");
  const source = raw
    .replace('"__VERSION__"', '"v1"')
    .replace("[/* __PRECACHE__ */]", '["/", "/main.js"]');
  // Heißt ein Platzhalter in sw.js anders, soll der Fehler hier benannt werden und nicht als
  // rätselhafter Unterschied in den Ergebnissen auftauchen
  if (source.includes("__VERSION__") || source.includes("__PRECACHE__")) {
    throw new Error("Platzhalter in sw.js nicht ersetzt: Harness an die Vorlage anpassen");
  }
  return source;
}

// Wie im Browser lässt sich der Inhalt nur einmal lesen: consume() (Lesen oder Ablegen im Speicher)
// verbraucht ihn, danach scheitern consume() und clone()
function makeResponse(body, status = 200) {
  let used = false;
  return {
    ok: status < 400,
    status,
    consume() {
      if (used) throw new Error("body already used");
      used = true;
      return body;
    },
    clone() {
      if (used) throw new Error("body already used");
      return makeResponse(body, status);
    },
  };
}

// opts: existing (Namen), entries ({name: {schlüssel: text}}), addAllFails, deleteFails (Namen),
//       openFails, matchFails, putFails, fetchFails, status (Antwort des Servers)
function build(opts) {
  const log = { order: [], skipWaiting: 0, fetched: [], added: [], warned: [] };
  const listeners = {};
  const stores = new Map((opts.existing ?? []).map((name) => [name, new Map()]));
  for (const [name, entries] of Object.entries(opts.entries ?? {})) {
    const hits = Object.entries(entries).map(([key, text]) => [key, makeResponse(text)]);
    stores.set(name, new Map(hits));
  }
  const cacheOf = (name) => {
    const entries = stores.get(name);
    return {
      addAll: async (requests) => {
        log.added.push(...requests.map((request) => `${request.url} ${request.cache}`));
        // strenger als der Browser (dort ist addAll atomar): bleibt ein Teilstand liegen, muss das
        // Aufräumen des Workers ihn trotzdem entfernen
        for (const request of opts.addAllFails ? requests.slice(0, 1) : requests) {
          entries.set(request.url, makeResponse("vorgeladen"));
        }
        if (opts.addAllFails) throw new Error("Netz weg");
      },
      match: async (key) => {
        if (opts.matchFails) throw new Error("Lesefehler");
        return entries.get(key)?.clone();
      },
      put: async (key, response) => {
        if (opts.putFails) throw new Error("Speicher voll");
        entries.set(key, makeResponse(response.consume(), response.status));
      },
    };
  };
  const caches = {
    has: async (name) => stores.has(name),
    open: async (name) => {
      if (opts.openFails) throw new Error("Speicher kaputt");
      if (!stores.has(name)) stores.set(name, new Map());
      return cacheOf(name);
    },
    keys: async () => {
      if (opts.keysFails) throw new Error("Aufzählung kaputt");
      return [...stores.keys()];
    },
    delete: async (name) => {
      log.order.push(`delete ${name}`);
      // wie im Browser erst später fertig: ein Worker, der nicht darauf wartet, meldet sich zu früh
      await new Promise((resolve) => setTimeout(resolve));
      log.order.push(`done ${name}`);
      if ((opts.deleteFails ?? []).includes(name)) throw new Error("nicht löschbar");
      return stores.delete(name);
    },
  };
  const sandbox = {
    caches,
    URL,
    Request: class { constructor(url, init) { this.url = url; this.cache = init?.cache; } },
    fetch: async (url, init) => {
      log.fetched.push(`${url} ${init?.cache}`);
      if (opts.fetchFails) throw new Error("offline");
      return makeResponse("vom Server", opts.status ?? 200);
    },
    console: { warn: (...args) => log.warned.push(args.map(String).join(" ")), info() {}, error() {} },
    self: {
      location: { origin: "https://geraet" },
      addEventListener: (type, fn) => { listeners[type] = fn; },
      skipWaiting: () => { log.skipWaiting += 1; },
      clients: { claim: async () => { log.order.push("claim"); } },
    },
  };
  vm.runInNewContext(loadWorker(), sandbox); // NOSONAR S1523: gewollt, der Harness führt die eigene sw.js aus
  const stored = () => [...(stores.get(CURRENT)?.keys() ?? [])];
  return { listeners, log, stored };
}

async function fire(listeners, type) {
  const event = { waitUntil(promise) { this.promise = promise; } };
  listeners[type](event);
  if (!event.promise) throw new Error(`${type}: waitUntil nicht aufgerufen`);
  try {
    await event.promise;
    return { rejected: false };
  } catch (err) {
    return { rejected: true, message: err.message };
  }
}

// null: der Worker lässt die Anfrage unberührt (geht ohne ihn ans Netz)
function ask(listeners, url, method = "GET") {
  const answers = [];
  listeners.fetch({ request: { method, url }, respondWith: (promise) => answers.push(promise) });
  return answers.length > 0 ? answers[0] : null;
}

const CASES = {
  async install_ok() {
    const { listeners, log, stored } = build({});
    const result = await fire(listeners, "install");
    // danach kommt eine vorgeladene Datei ohne Netz
    const answer = await ask(listeners, "https://geraet/main.js");
    return {
      ...result,
      added: log.added,
      skipWaiting: log.skipWaiting,
      stored: stored(),
      body: answer.consume(),
      fetched: log.fetched,
    };
  },
  async install_fails_new_cache() {
    const { listeners, log, stored } = build({ addAllFails: true });
    const result = await fire(listeners, "install");
    // vom halben Füllen darf nichts übrig bleiben
    return { ...result, order: log.order, skipWaiting: log.skipWaiting, stored: stored() };
  },
  async install_fails_cache_of_active_worker() {
    const { listeners, log, stored } = build({
      addAllFails: true,
      entries: { [CURRENT]: { "/main.js": "aus dem Speicher" } },
    });
    const result = await fire(listeners, "install");
    // die Oberfläche des aktiven Workers bleibt vollständig erhalten, auch ohne Löschaufruf
    return { ...result, order: log.order, kept: stored().includes("/main.js") };
  },
  async install_fails_and_cleanup_fails() {
    const { listeners, log } = build({ addAllFails: true, deleteFails: [CURRENT] });
    return { ...(await fire(listeners, "install")), warned: log.warned };
  },
  async activate_with_undeletable_old_caches() {
    const old = ["energy-shell-alt1", "energy-shell-alt2"];
    const { listeners, log } = build({ existing: [CURRENT, ...old, "fremd"], deleteFails: old });
    return { ...(await fire(listeners, "activate")), order: log.order, warned: log.warned };
  },
  async activate_with_failing_enumeration() {
    // alte Speicher sind da, werden aber nicht gefunden und darum nicht angefasst
    const { listeners, log } = build({
      existing: [CURRENT, "energy-shell-alt1", "fremd"],
      keysFails: true,
    });
    return { ...(await fire(listeners, "activate")), order: log.order, warned: log.warned };
  },
  async fetch_hit_comes_from_storage() {
    const { listeners, log } = build({ entries: { [CURRENT]: { "/main.js": "aus dem Speicher" } } });
    const answer = await ask(listeners, "https://geraet/main.js");
    return { body: answer.consume(), fetched: log.fetched };
  },
  async fetch_start_page_is_kept_under_the_root() {
    const { listeners, log, stored } = build({ existing: [CURRENT] });
    const answer = await ask(listeners, "https://geraet/index.html");
    return { body: answer.consume(), fetched: log.fetched, stored: stored() };
  },
  async fetch_keeps_only_good_answers() {
    const { listeners, stored } = build({ existing: [CURRENT], status: 404 });
    const answer = await ask(listeners, "https://geraet/main.js");
    return { status: answer.status, body: answer.consume(), stored: stored() };
  },
  async fetch_leaves_data_and_foreign_requests_alone() {
    const { listeners } = build({ existing: [CURRENT] });
    const requests = [
      ["https://geraet/api/summary"],
      ["https://geraet/api/auth"],
      ["https://geraet/license"],
      ["https://geraet/sw.js"],
      ["https://fremd/main.js"],
      ["https://geraet/main.js", "POST"],
    ];
    const handled = requests
      .filter(([url, method]) => ask(listeners, url, method) !== null)
      .map(([url, method]) => `${method ?? "GET"} ${url}`);
    return { handled };
  },
  async fetch_with_full_storage() {
    const { listeners, log, stored } = build({ existing: [CURRENT], putFails: true });
    const answer = await ask(listeners, "https://geraet/main.js");
    return { body: answer.consume(), stored: stored(), warned: log.warned };
  },
  async fetch_with_failing_lookup() {
    const { listeners, log, stored } = build({ existing: [CURRENT], matchFails: true });
    const answer = await ask(listeners, "https://geraet/main.js");
    return { body: answer.consume(), stored: stored(), warned: log.warned };
  },
  async fetch_offline_without_a_hit() {
    const { listeners, stored } = build({ existing: [CURRENT], fetchFails: true });
    try {
      await ask(listeners, "https://geraet/main.js");
      return { rejected: false };
    } catch (err) {
      return { rejected: true, message: err.message, stored: stored() };
    }
  },
  async fetch_with_unreadable_storage() {
    const { listeners, log } = build({ openFails: true });
    const answer = await ask(listeners, "https://geraet/main.js");
    return { body: answer.consume(), fetched: log.fetched, warned: log.warned };
  },
};

const name = process.argv[2];
if (!CASES[name]) {
  console.error(`unbekannter Fall: ${name}`);
  process.exit(2);
}
CASES[name]()
  .then((result) => console.log(JSON.stringify(result)))
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });
