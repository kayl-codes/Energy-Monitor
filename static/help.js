// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Hilfe-Dialog (Anleitung, Glossar, FAQ): der Inhalt steht in help.html und wird beim ersten Öffnen geladen.
import { $, el, language } from "./util.js";

export class HelpView {
  constructor() {
    this.dialog = $("help");
    this.loaded = false;
    $("open-help").addEventListener("click", () => void this.open());
    $("close-help").addEventListener("click", () => this.dialog.close());
    for (const tab of this.dialog.querySelectorAll("[role=tab]")) {
      tab.addEventListener("click", () => this.showTab(tab.dataset.tab));
    }
  }

  async open() {
    if (!this.loaded) await this.load();
    this.showTab("guide");
    this.dialog.showModal();
  }

  async load() {
    try {
      const res = await fetch(language() === "en" ? "/help.en.html" : "/help.html");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      // eigene, gleiche Herkunft; DOMParser führt keine Skripte aus
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      this.dialog.append(...doc.body.children);
      this.loaded = true;
    } catch (err) {
      const note = el("section", `Hilfe konnte nicht geladen werden: ${err.message}`, { id: "help-guide", class: "help" });
      this.dialog.append(note);
    }
  }

  showTab(name) {
    for (const tab of this.dialog.querySelectorAll("[role=tab]")) {
      const on = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(on));
      const panel = $(`help-${tab.dataset.tab}`);
      if (panel) panel.hidden = !on;
    }
  }
}
