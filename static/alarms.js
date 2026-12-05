// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Alarme: Hinweis oben und im Tab-Titel bei laufenden Alarmen, Verlauf als Tabelle,
// Browser-Benachrichtigung bei neuen Alarmen (nur über https oder localhost möglich).
import { $, el, api, fmt, t, userText } from "./util.js";

const REFRESH_MS = 15_000;
const BASE_TITLE = document.title;
const PUSH_HINT = "Aufs Handy, auch bei geschlossener Seite: ⚙ Einstellungen → Push.";

const canNotify = () => "Notification" in window && window.isSecureContext;

function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function overText(a) {
  const diff = a.max_value - a.threshold;
  return `+${fmt.w(diff)} (${fmt.pct(diff / a.threshold)})`;
}

// ✓ gesendet, ✗ Fehler, - noch nicht (oder nicht gesendet, z. B. in der Ruhezeit)
const pushMark = (state) => (state == null ? "-" : state ? "✓" : "✗");

function alarmRow(a) {
  const running = a.end_ts == null;
  const end = running ? "läuft" : `${fmt.dateTime(a.end_ts)} (${duration(a.end_ts - a.start_ts)})`;
  const tr = el("tr", null, { class: running ? "alarm-active" : null });
  const who = el("td");
  // der Name bleibt, wie er vergeben wurde; t() setzt ihn unübersetzt in die Vorlage ein
  who.append(a.kind === "group" ? t("{} (Gruppe)", a.name) : userText(a.name));
  tr.append(who);
  const cells = [
    [fmt.dateTime(a.start_ts), null],
    [end, running ? "alarm-state" : null],
    [fmt.w(a.threshold), "num"],
    [fmt.w(a.value), "num"],
    [fmt.w(a.max_value), "num"],
    [overText(a), "num"],
    [`${pushMark(a.push_start)} / ${pushMark(a.push_end)}`, "num"],
  ];
  for (const [text, cls] of cells) tr.append(el("td", text, { class: cls }));
  return tr;
}

export class AlarmView {
  constructor(onError) {
    this.onError = onError;
    this.known = null; // IDs der laufenden Alarme beim letzten Abruf; null = noch keiner
    $("alarm-clear").addEventListener("click", () => void this.clear());
    $("alarm-notify").addEventListener("click", () => void this.askPermission());
    this.renderNotifyHint();
  }

  start() {
    void this.refresh();
    setInterval(() => void this.refresh(), REFRESH_MS);
  }

  async refresh() {
    try {
      const { log, warnings } = await api("/api/alarms");
      this.render(log, warnings ?? []);
    } catch (err) {
      this.onError(err);
    }
  }

  render(log, warnings = []) {
    const active = log.filter((a) => a.end_ts == null);
    this.renderBanner(active, warnings);
    const body = $("alarm-log");
    if (log.length) {
      body.replaceChildren(...log.map(alarmRow));
    } else {
      const empty = el("tr");
      empty.append(el("td", "Noch kein Alarm.", { colspan: "8", class: "muted" }));
      body.replaceChildren(empty);
    }
    this.notifyNew(active);
  }

  renderBanner(active, warnings) {
    const count = active.length;
    document.title = count ? `⚠ ${count} · ${BASE_TITLE}` : BASE_TITLE;
    const badge = $("alarm-badge");
    badge.hidden = !count;
    badge.textContent = String(count);
    const banner = $("alarm-banner");
    banner.hidden = !count && !warnings.length;
    banner.replaceChildren(
      ...warnings.map((text) => {
        const line = el("span");
        line.append(el("strong", "⚠ Warnung:"), ` ${text}`);
        return line;
      }),
      ...active.map((a) => {
        const line = el("span");
        line.append(
          el("strong", `⚠ Alarm ${a.name}:`),
          ` jetzt ${fmt.w(a.current_w)}, Schwelle ${fmt.w(a.threshold)}, seit ${fmt.dateTime(a.start_ts)}, max ${fmt.w(a.max_value)}`,
        );
        return line;
      }),
    );
  }

  // Neue Alarme seit dem letzten Abruf melden; beim ersten Abruf nur merken
  notifyNew(active) {
    const fresh = this.known ? active.filter((a) => !this.known.has(a.id)) : [];
    this.known = new Set(active.map((a) => a.id));
    if (!canNotify() || Notification.permission !== "granted") return;
    for (const a of fresh) {
      try {
        const note = new Notification(t("Alarm: {}", a.name), {
          body: t("{}, Schwelle {}", fmt.w(a.value), fmt.w(a.threshold)),
          tag: `alarm-${a.id}`,
        });
        note.onclick = () => {
          window.focus();
          note.close();
        };
      } catch (err) {
        // manche Handy-Browser erlauben Benachrichtigungen nur über einen Service Worker
        this.onError(err);
      }
    }
  }

  renderNotifyHint() {
    const hint = $("alarm-notify-hint");
    const btn = $("alarm-notify");
    btn.hidden = true;
    hint.hidden = false;
    if (!("Notification" in window)) {
      hint.textContent = `Laufende Alarme stehen oben auf der Seite. ${PUSH_HINT}`;
    } else if (!window.isSecureContext) {
      hint.textContent = `Laufende Alarme stehen oben auf der Seite und im Tab-Titel. ${PUSH_HINT}`;
    } else if (Notification.permission === "default") {
      hint.hidden = true;
      btn.hidden = false;
    } else if (Notification.permission === "denied") {
      hint.textContent = "Benachrichtigungen sind für diese Seite im Browser blockiert.";
    } else {
      hint.textContent = "Neue Alarme erscheinen auch als Benachrichtigung, solange die Seite offen ist.";
    }
  }

  async askPermission() {
    await Notification.requestPermission();
    this.renderNotifyHint();
  }

  async clear() {
    if (!window.confirm(t("Alle abgeschlossenen Alarme löschen? Laufende bleiben."))) return;
    try {
      await api("/api/alarms/clear", {});
      await this.refresh();
    } catch (err) {
      this.onError(err);
    }
  }
}
