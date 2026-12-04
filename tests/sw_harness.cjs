// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Führt static/sw.js mit nachgebauten Browser-Schnittstellen aus (Speicher, Netz, Ereignisse) und
// schreibt das Ergebnis eines Falls als JSON auf die Standardausgabe. Gestartet von tests/test_sw.py.
// Aufruf: node sw_harness.cjs <fall>
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const CURRENT = "energy-shell-v1";

function loadWorker() {
  const raw = fs.readFileSync(path.join(__dirname, "..", "static", "sw.js"), "utf8");
  return raw.replace('"__VERSION__"', '"v1"').replace("[/* __PRECACHE__ */]", '["/", "/main.js"]');
}

// opts: existing (Namen), addAllFails, deleteFails (Namen), openFails
function build(opts) {
  const log = { deleted: [], skipWaiting: 0, claimed: 0, fetched: [], warned: [] };
  const listeners = {};
  const store = new Map((opts.existing ?? []).map((name) => [name, new Map()]));
  const cache = {
    addAll: async () => {
      if (opts.addAllFails) throw new Error("Netz weg");
    },
    match: async () => undefined,
    put: async () => {},
  };
  const caches = {
    has: async (name) => store.has(name),
    open: async (name) => {
      if (opts.openFails) throw new Error("Speicher kaputt");
      if (!store.has(name)) store.set(name, new Map());
      return cache;
    },
    keys: async () => [...store.keys()],
    delete: async (name) => {
      log.deleted.push(name);
      if ((opts.deleteFails ?? []).includes(name)) throw new Error("nicht löschbar");
      return store.delete(name);
    },
  };
  const network = { ok: true, status: 200, body: "vom Server", clone() { return this; } };
  const sandbox = {
    caches,
    URL,
    Request: class { constructor(url, init) { this.url = url; this.cache = init?.cache; } },
    fetch: async (url) => { log.fetched.push(url); return network; },
    console: { warn: (...args) => log.warned.push(String(args[0])), info() {}, error() {} },
    self: {
      location: { origin: "http://geraet" },
      addEventListener: (type, fn) => { listeners[type] = fn; },
      skipWaiting: () => { log.skipWaiting += 1; },
      clients: { claim: async () => { log.claimed += 1; } },
    },
  };
  vm.runInNewContext(loadWorker(), sandbox);
  return { listeners, log, network };
}

async function fire(listeners, type, extra = {}) {
  const event = { waitUntil(promise) { this.promise = promise; }, ...extra };
  listeners[type](event);
  try {
    await event.promise;
    return { rejected: false };
  } catch (err) {
    return { rejected: true, message: err.message };
  }
}

const CASES = {
  async install_ok() {
    const { listeners, log } = build({});
    return { ...(await fire(listeners, "install")), deleted: log.deleted, skipWaiting: log.skipWaiting };
  },
  async install_fails_new_cache() {
    const { listeners, log } = build({ addAllFails: true });
    return { ...(await fire(listeners, "install")), deleted: log.deleted, skipWaiting: log.skipWaiting };
  },
  async install_fails_cache_of_active_worker() {
    const { listeners, log } = build({ addAllFails: true, existing: [CURRENT] });
    return { ...(await fire(listeners, "install")), deleted: log.deleted };
  },
  async install_fails_and_cleanup_fails() {
    const { listeners } = build({ addAllFails: true, deleteFails: [CURRENT] });
    return await fire(listeners, "install");
  },
  async activate_with_undeletable_old_cache() {
    const old = ["energy-shell-alt1", "energy-shell-alt2"];
    const { listeners, log } = build({ existing: [CURRENT, ...old, "fremd"], deleteFails: [old[0]] });
    return { ...(await fire(listeners, "activate")), deleted: log.deleted, claimed: log.claimed };
  },
  async fetch_with_unreadable_storage() {
    const { listeners, log, network } = build({ openFails: true });
    let answer;
    const request = { method: "GET", url: "http://geraet/main.js" };
    listeners.fetch({ request, respondWith: (promise) => { answer = promise; } });
    return { body: (await answer).body === network.body, fetched: log.fetched };
  },
};

const name = process.argv[2];
if (!CASES[name]) {
  console.error(`unbekannter Fall: ${name}`);
  process.exit(2);
}
CASES[name]().then((result) => console.log(JSON.stringify(result)));
