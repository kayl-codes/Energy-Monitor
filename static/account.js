// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Einstellungs-Reiter „Konto“: eigenes Passwort und Abmelden; für Admins Benutzer und Notfall-Token.
import { $, el, api, setMsg, t, userText } from "./util.js";
import { ROLE_NAMES, onSubmit, repeated, tokenNodes } from "./auth.js";

const USERS_URL = "/api/auth/users";

export class AccountTab {
  constructor(user) {
    this.user = user;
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

  // isCurrent: überholte Nachladungen dürfen weder Liste noch Meldung ändern.
  // Ohne Vorgabe (Öffnen des Reiters) gilt: seit dem Start kam weder eine Änderung noch ein neueres Laden.
  async load(isCurrent) {
    if (isCurrent && !isCurrent()) return; // überholte Änderung: nichts nachladen und kein späteres Laden verdrängen
    const { changes: started, settled } = this;
    // Jedes Laden zählt mit: ein späteres Laden macht jede ältere Antwort überholt
    const seq = (this.loadSeq = (this.loadSeq ?? 0) + 1);
    const current = () =>
      (isCurrent ? isCurrent() : this.changes === started && this.settled === settled) && this.loadSeq === seq;
    if (!isCurrent) $("account-token-value").replaceChildren(); // beim Öffnen: ein Token bleibt nicht stehen
    if (!this.isAdmin) return;
    try {
      const { users } = await api(USERS_URL);
      if (current()) this.showUsers(users);
    } catch (err) {
      if (current()) setMsg($("account-users-msg"), err.message, true);
    }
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
    const data = { name: form.account.value, role: form.role.value, password: form.password.value };
    const mine = this.nextChange();
    let users;
    try {
      ({ users } = await api(USERS_URL, data));
    } catch (err) {
      await this.load(() => mine === this.changes); // eine überholte Änderung zeigt sonst den alten Stand
      throw err;
    }
    this.markSettled();
    if (mine === this.changes) this.showUsers(users); // nur die letzte Antwort zeigen
    form.reset();
    form.role.value = "user";
    return "Konto angelegt.";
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
    if (!window.confirm(t("Konto „{}“ löschen?", name))) return;
    await this.change(`${USERS_URL}/delete`, { name });
  }

  // Nummer der Änderung an der Benutzerliste: angezeigt wird nur die Antwort der letzten
  nextChange() {
    this.changes = (this.changes || 0) + 1;
    return this.changes;
  }

  // Erfolgreich gespeicherte Änderung: Ladevorgänge, die während ihr liefen, können veraltete Daten bringen.
  // Fehlgeschlagene Änderungen verändern den Server nicht und zählen nicht.
  markSettled() {
    this.settled = (this.settled ?? 0) + 1;
  }

  // Änderung an der Benutzerliste; bei Fehler den gespeicherten Stand wieder zeigen
  async change(url, data) {
    const mine = this.nextChange();
    const latest = () => mine === this.changes; // nur die letzte Änderung zeigt Liste und Meldung
    try {
      const { users } = await api(url, data);
      this.markSettled();
      if (latest()) {
        this.showUsers(users);
        setMsg($("account-users-msg"), "Gespeichert.");
      }
      return true;
    } catch (err) {
      await this.load(latest);
      if (latest()) setMsg($("account-users-msg"), err.message, true);
      return false;
    }
  }
}

function roleOptions() {
  return Object.entries(ROLE_NAMES).map(([value, label]) => el("option", label, { value }));
}
