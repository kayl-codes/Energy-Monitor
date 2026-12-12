// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Anmeldung: Ersteinrichtung, Login und Notfall-Zugang. Ohne Anmeldung bleibt die Seite gesperrt.
import { $, el, api, setMsg, t } from "./util.js";
import { adoptLanguage } from "./i18n.js";

export const ROLE_NAMES = { user: "Benutzer", manager: "Manager", admin: "Administrator" };
// Reihenfolge der Auswahl: vom wenigsten zum meisten Recht
export const ROLE_ORDER = ["user", "manager", "admin"];
const MISMATCH = "Die Passwörter stimmen nicht überein.";
const STEPS = ["gate-setup", "gate-token", "gate-login", "gate-emergency", "gate-error"];
const TOKEN_FILE = "energy-monitor-notfall-token.txt";

function downloadToken(token) {
  const text = `${t("Energy Monitor – Notfall-Token ({})", location.host)}\r\n\r\n${token}\r\n`;
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const link = el("a", null, { href: url, download: TOKEN_FILE });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Token zum Markieren und als Datei: die Zwischenablage gibt es ohne https nicht
export function tokenNodes(token) {
  const save = el("button", "Als Textdatei speichern", { type: "button" });
  save.addEventListener("click", () => downloadToken(token));
  return [el("code", token, { class: "token" }), save];
}

// Neues Passwort aus zwei gleichen Eingaben
export function repeated(form) {
  if (form.password.value !== form.repeat.value) throw new Error(MISMATCH);
  return form.password.value;
}

// Formular absenden: Knopf sperren, Fehler im Formular anzeigen
export function onSubmit(form, action) {
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const out = form.querySelector(".msg");
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    setMsg(out, "Bitte warten …");
    try {
      setMsg(out, (await action(form)) ?? "");
    } catch (err) {
      setMsg(out, err.message, true);
    } finally {
      button.disabled = false;
    }
  });
}

function showStep(name) {
  for (const id of STEPS) $(id).hidden = id !== name;
  $("gate").hidden = false;
  $(name).querySelector("input")?.focus();
}

function showToken(token) {
  $("gate-token-value").replaceChildren(...tokenNodes(token));
  showStep("gate-token");
}

// Nach der Anmeldung prüfen, ob der Browser das Cookie behalten hat, sonst käme still wieder
// die Anmeldung
async function enter() {
  const { user } = await api("/api/auth");
  if (!user) throw new Error("Anmeldung nicht übernommen. Bitte Cookies für diese Seite erlauben.");
  window.location.reload();
}

function bindGate() {
  onSubmit($("gate-setup"), async (form) => {
    const data = { name: form.account.value, password: repeated(form), code: form.code.value };
    showToken((await api("/api/auth/setup", data)).emergency_token);
  });
  onSubmit($("gate-login"), async (form) => {
    await api("/api/auth/login", { name: form.account.value, password: form.password.value });
    await enter();
  });
  onSubmit($("gate-emergency"), async (form) => {
    const data = { token: form.token.value, name: form.account.value, password: repeated(form) };
    await api("/api/auth/emergency", data);
    await enter();
  });
  $("gate-forgot").addEventListener("click", () => showStep("gate-emergency"));
  $("gate-back").addEventListener("click", () => showStep("gate-login"));
  $("gate-token-saved").addEventListener("change", (ev) => {
    $("gate-token-done").disabled = !ev.target.checked;
  });
  $("gate-token-done").addEventListener("click", () => window.location.reload());
  $("gate-retry").addEventListener("click", () => window.location.reload());
}

const never = () => new Promise(() => {}); // nach der Anmeldung wird die Seite neu geladen

// Liefert das angemeldete Konto. Ohne Anmeldung bleibt der Aufrufer stehen.
export async function requireLogin() {
  bindGate();
  let state;
  try {
    state = await api("/api/auth");
  } catch (err) {
    showStep("gate-error");
    setMsg($("gate-error-msg"), `Der Server antwortet nicht: ${err.message}`, true);
    return never();
  }
  if (adoptLanguage(state.language)) return never(); // Server-Sprache weicht ab: Seite lädt neu
  if (!state.user) {
    showStep(state.setup_required ? "gate-setup" : "gate-login");
    return never();
  }
  $("gate").hidden = true;
  document.body.dataset.role = state.user.role;
  document.body.classList.remove("locked");
  return state.user;
}
