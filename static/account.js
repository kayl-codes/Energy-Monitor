// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Einstellungs-Reiter „Konto“: eigenes Passwort und Abmelden für alle; für Administratoren und
// Manager die Konten (Rolle, Zugriff der Benutzer auf Kreise und Gruppen, Freigaben, Passwort,
// Löschen); für Administratoren zusätzlich der Notfall-Token.
import { $, el, api, setMsg, t, userText } from "./util.js";
import { ROLE_NAMES, ROLE_ORDER, onSubmit, repeated, tokenNodes } from "./auth.js";

const USERS_URL = "/api/auth/users";
const DEFAULT_FLAGS = { totals: false, alarms: true, export: false };
const LIST_TIMEOUT_MS = 20000; // Anfragen der Warteschlange: ein hängender Aufruf darf die folgenden nicht aufhalten
// Freigaben über Kreise hinaus: Schlüssel, Überschrift und Erklärung
const FLAG_TEXTS = [
  ["totals", "Gesamtwerte des Hauses", "Verbrauch gesamt, Netz und PV. Ohne Freigabe nur die Kreise."],
  ["alarms", "Alarme", "Nur Alarme zu freigegebenen Kreisen und Gruppen."],
  ["export", "CSV-Export", "Exportiert nur die freigegebenen Werte."],
];
// Unterseiten des Reiters: Schlüssel und Bereich
const PANELS = [
  ["users", "acc-users"],
  ["new", "acc-new"],
  ["own", "acc-own"],
  ["token", "acc-token"],
];

// Element mit Attributen und Kindern (Texte oder Knoten); el() selbst nimmt keine Kinder
function h(tag, attrs = {}, ...children) {
  const node = el(tag, null, attrs);
  node.append(...children);
  return node;
}

// Zugriff eines Kreises oder einer Gruppe ein- oder ausschalten; liefert eine neue Menge
function toggled(granted, keys, on) {
  const next = new Set(granted);
  for (const key of keys) {
    if (on) next.add(key);
    else next.delete(key);
  }
  return next;
}

export class AccountTab {
  // circuits(): letzte Auswertung mit Kreisen und Gruppen für die Zugriffsliste
  constructor(user, circuits) {
    this.user = user;
    this.circuits = circuits;
    this.deleting = new Set(); // Konten, deren Löschung gerade läuft
    this.saving = new Set(); // Konten, deren Zugriff gerade gespeichert wird: Schalter sind gesperrt
    this.drafts = new Map(); // Passwort-Entwürfe je Konto, bis sie gespeichert sind
    this.tail = Promise.resolve(); // Laden und Änderungen der Benutzerliste laufen nacheinander
    this.accounts = [];
    this.selected = null;
    $("account-who").textContent = `${user.name} · ${t(ROLE_NAMES[user.role])}`; // Rolle einzeln übersetzen
    $("account-logout").addEventListener("click", () => void this.logout());
    onSubmit($("account-password"), (form) => this.changePassword(form));
    onSubmit($("account-add"), (form) => this.addUser(form));
    onSubmit($("account-token"), (form) => this.renewToken(form));
    $("account-search").addEventListener("input", () => this.renderList());
    $("account-role-filter").addEventListener("change", () => this.renderList());
    $("account-role-filter").value = ""; // „Alle Rollen“ ist die Vorgabe
    for (const button of $("account-subtabs").querySelectorAll("[data-acc-sub]")) {
      button.addEventListener("click", () => this.showSub(button.dataset.accSub));
    }
    $("account-add").role.replaceChildren(...this.roleOptions());
    $("account-add").role.value = "user";
    this.showSub(this.canManage ? "users" : "own");
  }

  get isAdmin() {
    return this.user.role === "admin";
  }

  get canManage() {
    return this.user.role !== "user";
  }

  // Rollen, die dieses Konto vergeben darf; ein Manager vergibt keine Administrator-Rolle
  roleOptions(current = "user") {
    return ROLE_ORDER.filter((role) => role !== "admin" || this.isAdmin || current === "admin").map(
      (role) => el("option", t(ROLE_NAMES[role]), { value: role }),
    );
  }

  showSub(name) {
    for (const [key, id] of PANELS) $(id).hidden = key !== name;
    for (const button of $("account-subtabs").querySelectorAll("[data-acc-sub]")) {
      button.setAttribute("aria-pressed", String(button.dataset.accSub === name));
    }
    $("account-token-value").replaceChildren(); // ein Token bleibt nicht stehen
  }

  async load() {
    $("account-token-value").replaceChildren();
    if (!this.canManage) return;
    await this.queued(() => this.fetchUsers()).catch((err) => setMsg($("account-users-msg"), err.message, true));
  }

  // Ohne Warteschlange: nur aufrufen, wenn die Aufgabe schon in der Schlange läuft
  async fetchUsers() {
    const { users } = await api(USERS_URL, undefined, LIST_TIMEOUT_MS);
    this.accounts = users;
    this.renderAll();
  }

  // Erst die Detailansicht: sie wählt das Konto, das die Liste hervorhebt
  renderAll() {
    this.renderDetail();
    this.renderList();
  }

  async logout() {
    try {
      await api("/api/auth/logout", {});
      window.location.reload();
    } catch (err) {
      setMsg($("account-logout-msg"), err.message, true);
    }
  }

  async changePassword(form) {
    await api("/api/auth/password", { old: form.old.value, new: repeated(form) });
    form.reset();
    return "Passwort geändert. Andere Geräte wurden abgemeldet.";
  }

  async addUser(form) {
    const name = form.account.value;
    const data = { name, role: form.role.value, password: form.password.value };
    await this.change(USERS_URL, data);
    this.selected = name;
    clearSubmitted(form, data);
    this.showSub("users");
    this.renderList();
    this.renderDetail();
    return "Konto angelegt. Den Zugriff legst du unter „Konten“ fest.";
  }

  async renewToken(form) {
    const res = await api("/api/auth/token", { password: form.password.value });
    form.reset();
    $("account-token-value").replaceChildren(...tokenNodes(res.emergency_token));
    return "Neuer Token. Er wird nur jetzt angezeigt, der alte ist ungültig.";
  }

  // ------------------------------------------------------------------ Liste

  renderList() {
    const query = $("account-search").value.trim().toLowerCase();
    const role = $("account-role-filter").value;
    const shown = this.accounts.filter(
      (a) => a.name.toLowerCase().includes(query) && (!role || a.role === role),
    );
    if (!shown.length) {
      $("account-users").replaceChildren(h("li", { class: "muted small" }, t("Kein Konto passt zur Suche.")));
      return;
    }
    $("account-users").replaceChildren(...shown.map((a) => this.listItem(a)));
  }

  listItem(a) {
    const label = h("div", {}, userText(a.name, "strong"), h("small", { class: "muted" }, this.summary(a)));
    const button = h(
      "button",
      { type: "button", class: "group-item account-item", "aria-current": String(a.name === this.selected) },
      label,
      el("span", t(ROLE_NAMES[a.role]), { class: `badge ${a.role}` }),
    );
    button.addEventListener("click", () => {
      this.selected = a.name;
      this.renderList();
      this.renderDetail();
    });
    return h("li", {}, button);
  }

  // Kurzfassung für die Liste: alle, oder Anzahl der freigegebenen Kreise und vollen Gruppen
  summary(a) {
    if (a.role !== "user" || a.access === null) return t("alle Kreise und Gruppen");
    const { groups } = this.catalogue();
    const granted = new Set(a.access);
    const full = groups.filter((g) => !g.blocked && g.members.every((m) => granted.has(m)));
    return t("{} Kreise · {} Gruppen", granted.size, full.length);
  }

  // ------------------------------------------------------------------ Details

  renderDetail() {
    const box = $("account-detail");
    const a = this.accounts.find((x) => x.name === this.selected) ?? this.accounts[0];
    if (!a) {
      box.replaceChildren();
      return;
    }
    this.selected = a.name;
    const parts = [this.header(a)];
    if (a.role !== "user") {
      parts.push(h("p", { class: "muted small" }, t("Administratoren und Manager sehen alle Kreise und Gruppen.")));
    } else if (!this.circuits()) {
      // ohne die Kreisliste ließe sich nichts sicher speichern: erst zeigen, wenn die Auswertung da ist
      parts.push(h("p", { class: "muted small" }, t("Die Kreise werden noch geladen.")));
    } else {
      parts.push(this.accessBlock(a), this.flagsBlock(a));
    }
    parts.push(this.resetForm(a), this.deleteBlock(a));
    box.replaceChildren(...parts);
  }

  header(a) {
    const admins = this.accounts.filter((x) => x.role === "admin");
    const lastAdmin = a.role === "admin" && admins.length <= 1;
    // Ein Manager fasst Administratoren nicht an; der letzte Administrator bleibt
    const frozen = (a.role === "admin" && !this.isAdmin) || lastAdmin;
    const select = el("select", null, { "aria-label": t("Rolle von {}", a.name), disabled: frozen });
    select.append(...this.roleOptions(a.role));
    select.value = a.role;
    select.addEventListener("change", () => void this.setRole(a.name, select.value));
    const nodes = [
      h(
        "div",
        { class: "actions" },
        userText(a.name, "h3"),
        el("span", t(ROLE_NAMES[a.role]), { class: `badge ${a.role}` }),
        h("label", { class: "inline" }, t("Rolle"), " ", select),
        a.name === this.user.name ? h("small", { class: "muted" }, t("das bist du")) : "",
      ),
    ];
    if (lastAdmin) {
      nodes.push(h("p", { class: "hint" }, t("Mindestens ein Administrator muss bleiben: Dieses Konto lässt sich nicht herabstufen oder löschen.")));
    }
    return h("div", { class: "stack" }, ...nodes);
  }

  // Alle Kreise und Gruppen, die es gibt; nur Gruppenmitglieder, die es als Kreis gibt
  catalogue() {
    const data = this.circuits() || {};
    const channels = (data.channels || []).filter((c) => c.kind === "circuit");
    const known = new Set(channels.map((c) => c.key));
    // Eine Gruppe mit Hauptphase oder entferntem Kreis bleibt verborgen und ist nicht freigebbar
    const groups = (data.groups || []).map((g) => ({
      id: g.id,
      name: g.name,
      members: g.members.filter((m) => known.has(m)),
      blocked: g.members.length === 0 || g.members.some((m) => !known.has(m)),
    }));
    return { channels, groups };
  }

  accessBlock(a) {
    const { channels, groups } = this.catalogue();
    const locked = this.saving.has(a.name);
    const granted = new Set(this.grantedOf(a));
    const nameOf = new Map(channels.map((c) => [c.key, c.name]));
    const save = (next) => void this.setAccess(a.name, [...next], this.flagsOf(a));
    const everything = channels.map((c) => c.key);
    const allButton = h("button", { type: "button" }, t("Alle"));
    const noneButton = h("button", { type: "button" }, t("Keine"));
    allButton.addEventListener("click", () => save(everything));
    noneButton.addEventListener("click", () => save([]));
    const nodes = [
      h("legend", {}, t("Zugriff auf Kreise und Gruppen")),
      h("p", { class: "muted small" }, t("Eine Gruppe erscheint nur, wenn alle ihre Kreise freigegeben sind.")),
      h("div", { class: "actions" }, allButton, noneButton),
    ];
    const grouped = new Set(groups.filter((g) => !g.blocked).flatMap((g) => g.members));
    for (const g of groups) {
      if (g.blocked) {
        nodes.push(h("p", { class: "hint" }, t("{} enthält eine Hauptphase oder einen fehlenden Kreis: Gruppe wird nie angezeigt", g.name)));
        continue;
      }
      const count = g.members.filter((m) => granted.has(m)).length;
      const full = count === g.members.length;
      const groupBox = this.checkbox(t("Gruppe {}", g.name), full, (on) => save(toggled(granted, g.members, on)), {
        indeterminate: count > 0 && !full,
      });
      const members = h("div", { class: "access-group" });
      for (const m of g.members) {
        members.append(this.checkbox(nameOf.get(m), granted.has(m), (on) => save(toggled(granted, [m], on))));
      }
      if (count > 0 && !full) {
        members.append(h("p", { class: "hint" }, t("{} von {} Kreisen: Gruppe wird nicht angezeigt", count, g.members.length)));
      }
      nodes.push(groupBox, members);
    }
    for (const c of channels.filter((x) => !grouped.has(x.key))) {
      nodes.push(this.checkbox(c.name, granted.has(c.key), (on) => save(toggled(granted, [c.key], on))));
    }
    return h("fieldset", { class: "stack", disabled: locked }, ...nodes);
  }

  // Kreise, die dieses Konto sehen darf; ohne Liste (alles freigegeben) alle Kreise.
  // Veraltete Schlüssel (Kreis ist entfernt) fallen weg, sonst lehnt der Server das Speichern ab.
  grantedOf(a) {
    const known = new Set(this.catalogue().channels.map((c) => c.key));
    return a.access === null ? [...known] : a.access.filter((key) => known.has(key));
  }

  flagsOf(a) {
    return { ...DEFAULT_FLAGS, ...a.flags };
  }

  flagsBlock(a) {
    const flags = this.flagsOf(a);
    const locked = this.saving.has(a.name);
    const nodes = [h("legend", {}, t("Mehr als Kreise"))];
    for (const [key, label, hint] of FLAG_TEXTS) {
      const input = el("input", null, { type: "checkbox", checked: flags[key], disabled: locked });
      input.addEventListener("change", () => void this.setAccess(a.name, this.grantedOf(a), { ...this.flagsOf(a), [key]: input.checked }));
      nodes.push(
        h(
          "label",
          { class: "switch" },
          h("span", {}, userText(label, "strong"), h("br"), h("small", { class: "muted" }, t(hint))),
          input,
        ),
      );
    }
    return h("fieldset", { class: "stack", disabled: locked }, ...nodes);
  }

  checkbox(text, checked, onChange, { indeterminate = false } = {}) {
    const input = el("input", null, { type: "checkbox", checked });
    input.indeterminate = indeterminate;
    input.addEventListener("change", () => onChange(input.checked));
    return h("label", { class: "row" }, input, userText(text, "span"));
  }

  resetForm(a) {
    // Das Passwort eines Administrators setzt nur ein Administrator (der Server lehnt es sonst ab)
    if (a.role === "admin" && !this.isAdmin) {
      return h("p", { class: "muted small" }, t("Das Passwort eines Administrators setzt nur ein Administrator zurück."));
    }
    const input = el("input", null, {
      type: "password",
      name: "password",
      required: true,
      minlength: "8",
      maxlength: "128",
      autocomplete: "new-password",
    });
    // Ein Neuaufbau der Detailansicht (etwa durch eine Änderung in der Liste) soll den Entwurf behalten
    input.value = this.drafts.get(a.name) ?? "";
    input.addEventListener("input", () => this.drafts.set(a.name, input.value));
    const form = h(
      "form",
      { class: "stack" },
      h(
        "fieldset",
        { class: "stack" },
        h("legend", {}, t("Neues Passwort setzen")),
        h("label", {}, t("Neues Passwort (mindestens 8 Zeichen)"), " ", input),
        h("div", { class: "actions" }, h("button", { type: "submit" }, t("Passwort setzen")), h("output", { class: "msg" })),
      ),
    );
    onSubmit(form, (f) => this.resetPassword(a.name, f));
    return form;
  }

  deleteBlock(a) {
    const admins = this.accounts.filter((x) => x.role === "admin");
    const own = a.name === this.user.name;
    const frozen = own || (a.role === "admin" && (admins.length <= 1 || !this.isAdmin));
    const button = h("button", { type: "button", class: "danger", disabled: frozen }, t("Konto löschen"));
    button.addEventListener("click", () => void this.deleteUser(a.name));
    return h("div", { class: "actions" }, button);
  }

  // ------------------------------------------------------------------ Änderungen

  // Alle Zugriffe auf die Benutzerliste laufen nacheinander: die letzte Antwort zeigt den neuesten Stand
  queued(task) {
    const run = this.tail.then(task);
    this.tail = run.catch(() => {}); // ein Fehler hält die Schlange nicht an; der Aufrufer bekommt ihn trotzdem
    return run;
  }

  // Liste vom Server übernehmen; der gespeicherte Stand gilt, nicht der gezeigte
  change(url, data) {
    return this.queued(async () => {
      let users;
      try {
        ({ users } = await api(url, data, LIST_TIMEOUT_MS));
      } catch (err) {
        // gespeicherten Stand zeigen; der Fehler der Änderung bleibt. Scheitert auch das Nachladen, bleibt
        // die Liste veraltet: das steht nur in der Konsole, die Meldung nennt den eigentlichen Fehler
        await this.fetchUsers().catch((error_) => console.warn("Kontenliste nach Fehler nicht neu geladen", error_));
        throw err;
      }
      this.accounts = users;
      this.renderAll();
    });
  }

  async run(action, okText) {
    try {
      await action();
      setMsg($("account-users-msg"), okText);
    } catch (err) {
      setMsg($("account-users-msg"), err.message, true);
    }
  }

  async setRole(name, role) {
    await this.run(async () => {
      await this.change(`${USERS_URL}/role`, { name, role });
      if (name === this.user.name) window.location.reload(); // eigene Rechte neu laden
    }, "Gespeichert.");
  }

  // Während des Speicherns sind die Schalter gesperrt: Eine zweite Änderung würde sonst den alten Stand schicken
  async setAccess(name, access, flags) {
    try {
      this.saving.add(name);
      this.renderDetail();
      await this.run(() => this.change(`${USERS_URL}/access`, { name, access, flags }), "Zugriff gespeichert.");
    } finally {
      this.saving.delete(name);
      this.renderDetail();
    }
  }

  // Nur die Liste neu holen; die Detailansicht wird nur neu gebaut, wenn das gewählte Konto verschwunden ist
  refreshList() {
    return this.queued(async () => {
      const { users } = await api(USERS_URL, undefined, LIST_TIMEOUT_MS);
      this.accounts = users;
      this.renderList();
      if (!users.some((u) => u.name === this.selected)) this.renderDetail();
    });
  }

  async deleteUser(name) {
    if (this.deleting.has(name)) return; // ein zweiter Klick löscht nicht noch einmal
    this.deleting.add(name);
    try {
      if (!window.confirm(t("Konto „{}“ löschen?", name))) return;
      await this.run(async () => {
        // nach dem Löschen zeigt die Ansicht das erste verbleibende Konto (change rendert)
        await this.change(`${USERS_URL}/delete`, { name });
      }, "Konto gelöscht.");
    } finally {
      this.deleting.delete(name);
    }
  }

  async resetPassword(name, form) {
    // Kein Nachladen bei Erfolg: ein Neuaufbau der Detailansicht würde das Formular mit der Meldung entfernen
    try {
      await api(`${USERS_URL}/password`, { name, password: form.password.value });
    } catch (err) {
      // nur die Liste nachladen: die Detailansicht bliebe sonst nicht mit dem Formular und der Meldung stehen
      await this.refreshList().catch((error_) => console.warn("Kontenliste nach Fehler nicht neu geladen", error_));
      throw err;
    }
    this.drafts.delete(name);
    form.reset();
    return `Neues Passwort für ${name} gespeichert.`;
  }
}

// Das abgesendete Passwort wird nicht stehen gelassen; was der Nutzer während des Wartens neu getippt hat, bleibt
function clearSubmitted(form, data) {
  if (form.password.value === data.password) form.password.value = "";
  if (form.account.value === data.name && form.role.value === data.role) {
    form.account.value = "";
    form.role.value = "user";
  }
}
