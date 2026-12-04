// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Service Worker der Web-App: hält die Oberfläche auf dem Gerät, übers Netz gehen dann nur noch
// Daten. Der Server setzt VERSION und PRECACHE beim Ausliefern ein (energie/pwa.py); ändert sich
// eine Datei der Oberfläche, ändert sich die Version, und der Browser installiert diesen Worker neu.
const VERSION = "__VERSION__";
const PRECACHE = [/* __PRECACHE__ */];
const PREFIX = "energy-shell-";
const CACHE = PREFIX + VERSION;
// Nie aus dem Speicher: Daten, Lizenztext und der Worker selbst
const NETWORK_ONLY = ["/api/", "/license", "/sw.js"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      // Gab es den Speicher schon, kann er dem aktiven Worker derselben Version gehören: nicht
      // löschen (ein unvollständiger Rest wird vom nächsten gelungenen Install aufgefüllt)
      const existed = await caches.has(CACHE);
      const cache = await caches.open(CACHE);
      try {
        // no-cache: am Server nachfragen statt eine alte Fassung aus dem HTTP-Cache zu nehmen
        await cache.addAll(PRECACHE.map((url) => new Request(url, { cache: "no-cache" }))); // NOSONAR S4158: der Server füllt die Liste beim Ausliefern
      } catch (err) {
        // Der Worker wird nie aktiv, `activate` räumt also nicht auf: den halben Cache selbst löschen
        if (!existed) {
          await caches
            .delete(CACHE)
            .catch((error_) => console.warn("Web-App: halber Speicher nicht gelöscht", error_));
        }
        throw err;
      }
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      // Die Aufzählung und das Löschen eines Speichers dürfen die Aktivierung nicht aufhalten
      const keys = await caches.keys().catch((error_) => {
        console.warn("Web-App: Speicher nicht aufzählbar", error_);
        return [];
      });
      const old = keys.filter((key) => key.startsWith(PREFIX) && key !== CACHE);
      await Promise.all(
        old.map((key) =>
          caches.delete(key).catch((error_) => console.warn("Web-App: alter Speicher bleibt", key, error_)),
        ),
      );
      await self.clients.claim();
    })(),
  );
});

// Teil der Oberfläche: aus dem Speicher, sonst einmal vom Server holen und merken
function partOfShell(request, url) {
  return (
    request.method === "GET" &&
    url.origin === self.location.origin &&
    !NETWORK_ONLY.some((path) => url.pathname.startsWith(path))
  );
}

// Treffer aus dem Speicher; ist er nicht zu öffnen, gilt das wie „nicht da“ und die Datei kommt
// vom Server
async function fromCache(key) {
  try {
    const cache = await caches.open(CACHE);
    return (await cache.match(key)) ?? null;
  } catch (err) {
    console.warn("Web-App: Speicher nicht lesbar", key, err);
    return null;
  }
}

// Die Startseite liegt unter „/“, auch wenn sie als /index.html aufgerufen wird
async function cached(url) {
  const key = url.pathname === "/index.html" ? "/" : url.pathname;
  const hit = await fromCache(key);
  if (hit) return hit;
  const response = await fetch(key, { cache: "no-cache" });
  if (response.ok) {
    try {
      const cache = await caches.open(CACHE);
      await cache.put(key, response.clone());
    } catch (err) {
      // Speicher voll oder geräumt: die Datei kommt trotzdem an, nur nicht gemerkt
      console.warn("Web-App: nicht gespeichert", key, err);
    }
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (partOfShell(event.request, url)) event.respondWith(cached(url));
});
