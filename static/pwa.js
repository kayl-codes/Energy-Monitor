// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Web-App: Service Worker anmelden und nach einem Server-Update die neue Oberfläche laden.
// Eigenes Modul, damit es auch vor der Anmeldung läuft (main.js wartet dort).
// Browser erlauben Service Worker nur über https oder localhost; über http bleibt alles wie bisher.
const sw = window.isSecureContext && "serviceWorker" in navigator ? navigator.serviceWorker : null;

// Neu laden, aber keinen offenen Dialog (z. B. Einstellungen mit Eingaben) wegwerfen
function reloadWhenIdle() {
  // Anmeldung und Ersteinrichtung enden immer mit einem Neuladen: eine halbe Eingabe oder der nur
  // einmal gezeigte Notfall-Token ginge sonst verloren
  if (document.getElementById("gate")?.hidden === false) return;
  const open = document.querySelector("dialog[open]");
  if (open) open.addEventListener("close", reloadWhenIdle, { once: true });
  else window.location.reload();
}

// Scheitert die Installation einer neuen Oberfläche, bleibt die alte: im Protokoll sichtbar machen
function watchInstall(registration) {
  const worker = registration.installing;
  worker?.addEventListener("statechange", () => {
    if (worker.state === "redundant") console.warn("Web-App: neue Oberfläche nicht installiert");
  });
}

if (sw) {
  // Der erste Worker übernimmt die Seite nur; erst ein späterer bringt eine neue Oberfläche
  let controlled = Boolean(sw.controller);
  sw.addEventListener("controllerchange", () => {
    if (controlled) reloadWhenIdle();
    controlled = true;
  });
  try {
    const registration = await sw.register("/sw.js");
    registration.addEventListener("updatefound", () => watchInstall(registration));
    // Das Handy lässt die App im Hintergrund offen: beim Zurückholen nach einem Update fragen
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      registration.update().catch((err) => console.info("Web-App: keine Update-Prüfung", err));
    });
  } catch (err) {
    console.warn("Web-App: Service Worker nicht angemeldet", err);
  }
}
