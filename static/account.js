// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Einstellungs-Reiter „Konto“: eigenes Passwort und Abmelden; für Admins Benutzer und Notfall-Token.
import { $, el, api, setMsg, t, userText } from "./util.js";
import { ROLE_NAMES, onSubmit, repeated, tokenNodes } from "./auth.js";

const USERS_URL = "/api/auth/users";
const LIST_TIMEOUT_MS = 20000; // Anfragen der Warteschlange: ein hängender Aufruf darf die folgenden nicht aufhalten

export class AccountTab {
  constructor(user) {
    this.user = user;
    this.deleting = new Set(); // Konten, deren Löschung gerade läuft
    this.tail = Promise.resolve(); // Warteschlange: Laden und Änderungen der Benutzerliste laufen nacheinander
    $("account-who").textContent = `${user.name} · ${t(ROLE_NAMES[user.role])}`; // Rolle einzeln übersetzen
    $("account-logout").addEventListener("click", () => void this.logout());
    onSubmit($("account-password"), (form) => this.changePassword(form));
    onSubmit($("account-add"), (form) => this.addUser(form));
    onSubmit($("account-reset"), (form) => this.resetPassword(form));
    onSubmit($("account-token"), (form) => this.renewToken(form));
    for (const select of [$("account-add").role]) {
      select.replaceChildren(...roleOptions());
      select.value = "user";
    }
  }

  get isAdmin() {
    return this.user.role === "admin";
  }

  // Öffnen des Reiters: ein Token bleibt nicht stehen, die Liste kommt vom Server
  async load() {
    $("account-token-value").replaceChildren();
    if (this.isAdmin) await this.queued(() => this.refresh());
  }

  // Liste erneuern; der Fehler steht bei der Liste. Die Meldung der letzten Änderung bleibt stehen.
  async refresh() {
    try {
      const { users } = await api(USERS_URL, undefined, LIST_TIMEOUT_MS);
      this.showUsers(users);
    } catch (err) {
      setMsg($("account-users-msg"), err.message, true);
    }
  }

  // Alle Zugriffe auf die Benutzerliste laufen nacheinander: Die Antwort der zuletzt gestellten Anfrage
  // bildet auch den letzten Stand des Servers ab, und jede Nachladung nach einem Fehler sieht ihn schon.
  queued(task) {
    const run = this.tail.then(task);
    this.tail = run.catch(() => {}); // ein Fehler hält die Schlange nicht an; der Aufrufer bekommt ihn trotzdem
    return run;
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

  addUser(form) {
    const data = { name: form.account.value, role: form.role.value, password: form.password.value };
    return this.queued(async () => {
      let users;
      try {
        ({ users } = await api(USERS_URL, data, LIST_TIMEOUT_MS));
      } catch (err) {
        await this.refresh(); // gespeicherten Stand wieder zeigen (nach einer Frist kann die Anlage dennoch gespeichert sein)
        throw err;
      }
      this.showUsers(users);
      clearSubmitted(form, data);
      return "Konto angelegt.";
    });
  }

  async resetPassword(form) {
    const name = form.account.value;
    await api(`${USERS_URL}/password`, { name, password: form.password.value });
    form.password.value = "";
    return `Neues Passwort für ${name} gespeichert.`;
  }

  async renewToken(form) {
    const res = await api("/api/auth/token", { password: form.password.value });
    form.reset();
    $("account-token-value").replaceChildren(...tokenNodes(res.emergency_token));
    return "Neuer Token. Er wird nur jetzt angezeigt, der alte ist ungültig.";
  }

  showUsers(users) {
    $("account-users").replaceChildren(...users.map((u) => this.userItem(u)));
    const others = users.filter((u) => u.name !== this.user.name);
    $("account-reset").hidden = !others.length;
    $("account-reset").account.replaceChildren(...others.map((u) => el("option", u.name, { value: u.name, translate: "no" })));
  }

  userItem(account) {
    const own = account.name === this.user.name;
    const item = el("li", null, { class: "group-item" });
    const label = el("div");
    label.append(userText(account.name, "strong"));
    if (own) label.append(el("small", "das bist du", { class: "muted" }));
    const role = el("select", null, { "aria-label": t("Berechtigung von {}", account.name) });
    role.append(...roleOptions());
    role.value = account.role;
    role.addEventListener("change", () => void this.setRole(account.name, role.value));
    const remove = el("button", "Löschen", { type: "button", class: "danger", disabled: own });
    remove.addEventListener("click", () => void this.deleteUser(account.name));
    item.append(label, role, remove);
    return item;
  }

  async setRole(name, role) {
    const saved = await this.change(`${USERS_URL}/role`, { name, role });
    if (saved && name === this.user.name) window.location.reload(); // eigene Rechte neu laden
  }

  async deleteUser(name) {
    if (this.deleting.has(name)) return; // ein zweiter Klick löscht nicht noch einmal und meldet keinen Fehlschlag
    this.deleting.add(name);
    try {
      if (window.confirm(t("Konto „{}“ löschen?", name))) await this.change(`${USERS_URL}/delete`, { name });
    } finally {
      this.deleting.delete(name);
    }
  }

  // Änderung an der Benutzerliste; bei Fehler den gespeicherten Stand wieder zeigen
  change(url, data) {
    return this.queued(async () => {
      try {
        const { users } = await api(url, data, LIST_TIMEOUT_MS);
        this.showUsers(users);
        setMsg($("account-users-msg"), "Gespeichert.");
        return true;
      } catch (err) {
        await this.refresh();
        setMsg($("account-users-msg"), err.message, true);
        return false;
      }
    });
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

function roleOptions() {
  return Object.entries(ROLE_NAMES).map(([value, label]) => el("option", label, { value }));
}
