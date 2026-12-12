// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Ein Popup, zwei Zugänge (data-scope der Tabs):
//   Einrichtung:   Gruppen | Kreise | Preise
//   Einstellungen: Konnektoren | Quellen | Alarme | Push | Export | System | Info | Konto
// Konten ohne Admin-Rechte sehen nur Export, Info und Konto (und keine Einrichtung).
import { $, el, api, fmt, setMsg, parseIso, locale, t, userText } from "./util.js";
import { adoptLanguage } from "./i18n.js";
import { STATES } from "./holidays.js";
import { ConnectorsTab } from "./connectors.js";
import { AccountTab } from "./account.js";

const UPDATE_INTERVALS = [
  [86400, "1 mal am Tag"],
  [43200, "2 mal am Tag"],
  [3600, "jede Stunde"],
  [1800, "alle 30 Minuten"],
  [900, "alle 15 Minuten"],
  [600, "alle 10 Minuten"],
  [300, "alle 5 Minuten"],
  [60, "jede Minute"],
];
const DEFAULT_INTERVAL_S = 3600; // gilt, bis die gespeicherte Einstellung geladen ist
const RESTART_POLL_MS = 1500;
const RESTART_WAIT_MS = 60_000;
const SCOPES = {
  setup: { title: "Einrichtung" },
  settings: { title: "Einstellungen" },
};
const PRICE = new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const SIZE_MB = new Intl.NumberFormat(locale(), { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const priceText = (v) => PRICE.format(v);
const dateText = (iso) => parseIso(iso).toLocaleDateString(locale());

const PRICE_KINDS = [
  ["import", "Bezugspreis", "Was du je kWh aus dem Netz bezahlst."],
  ["export", "Einspeisevergütung", "Was du je eingespeister kWh bekommst."],
];

// Letztes Feld: Art des Eingangs, bestimmt die Vorschlagsliste (SUGGEST_UNITS)
const ROLES = [
  ["grid", "Netz", "positiv = Bezug, negativ = Einspeisung", true, "power"],
  ["pv", "PV", "positiv = Erzeugung", true, "power"],
  ["battery", "Batterie", "positiv = Entladen, negativ = Laden", true, "power"],
  ["soc", "Ladestand", "in %", false, "percent"],
];

// Einheiten (klein geschrieben), die in der Vorschlagsliste einer Eingangsart stehen.
// Eingänge ohne bekannte Einheit stehen in jeder Liste, Kreise des Vue in keiner.
const SUGGEST_UNITS = { power: ["w", "kw"], percent: ["%"], energy: ["kwh"] };

// Eingabe der Alarmschwelle in W; leer = keine Alarmierung
function alarmInput(value) {
  const input = el("input", null, {
    type: "text",
    inputmode: "numeric",
    size: "6",
    "aria-label": "Alarm ab W",
    placeholder: "aus",
  });
  input.value = value == null ? "" : String(value).replace(".", ",");
  return input;
}

// Nur gegenüber der Anzeige geänderte Felder: So setzt ein älteres Formular nicht zurück,
// was inzwischen woanders gespeichert wurde.
function changedUpdate(form, shown) {
  const values = {
    enabled: form.update_enabled.checked,
    repo: form.update_repo.value,
    interval_s: Number(form.update_interval.value),
    rc: form.update_rc.checked,
  };
  const data = Object.fromEntries(Object.entries(values).filter(([key, value]) => value !== shown[key]));
  if (form.update_token.value) data.token = form.update_token.value;
  if (form.update_clear.checked) data.clear_token = true;
  return data;
}

// Schlüssel der Kreise und Gruppen: ändern sie sich, müssen die Kontenfreigaben neu gezeigt werden
function circuitSignature(data) {
  const circuits = (data?.channels || []).filter((c) => c.kind === "circuit").map((c) => c.key);
  return JSON.stringify([circuits, data?.groups ?? null]);
}

export class Settings {
  // onSaved: Seite neu laden; getPeriod: {query, label} des gewählten Zeitraums für den Export
  constructor(onSaved, getPeriod, user) {
    this.onSaved = onSaved;
    this.role = user.role;
    this.account = new AccountTab(user, () => this.data); // Kreise und Gruppen aus der Auswertung
    this.getPeriod = getPeriod;
    this.proxyTurn = 0; // zählt Laden und Speichern: nur die jüngste Antwort setzt den Schalter
    this.data = null;
    this.src = null;
    this.dialog = $("settings");
    this.rows = new Map();
    this.connectors = new ConnectorsTab();
    $("open-setup").addEventListener("click", () => this.open("setup"));
    $("open-settings").addEventListener("click", () => this.open("settings"));
    $("close-settings").addEventListener("click", () => this.dialog.close());
    for (const tab of this.dialog.querySelectorAll("[role=tab]")) {
      tab.addEventListener("click", () => this.showTab(tab.dataset.tab));
    }
    $("group-form").addEventListener("submit", (ev) => this.saveGroup(ev));
    $("group-reset").addEventListener("click", () => this.resetGroupForm());
    $("save-sources").addEventListener("click", () => this.saveSources());
    $("alarm-form").addEventListener("change", () => this.saveAlarm());
    $("export-form").addEventListener("submit", (ev) => this.exportCsv(ev));
    $("system-form").addEventListener("submit", (ev) => this.saveSystem(ev));
    $("proxy-form").addEventListener("submit", (ev) => this.saveProxy(ev));
    $("backup-form").addEventListener("submit", (ev) => this.saveBackup(ev));
    $("backup-run").addEventListener("click", () => this.runBackup());
    $("server-restart").addEventListener("click", () => void this.restartServer());
    $("update-form").update_interval.replaceChildren(
      ...UPDATE_INTERVALS.map(([sec, label]) => el("option", label, { value: String(sec) })),
    );
    $("update-form").update_interval.value = String(DEFAULT_INTERVAL_S);
    this.updateShown = { enabled: false, repo: "", interval_s: DEFAULT_INTERVAL_S, rc: false }; // leeres Formular
    $("update-form").addEventListener("submit", (ev) => void this.saveUpdate(ev));
    $("update-run").addEventListener("click", () => void this.runUpdate());
    $("system-form").holiday_state.replaceChildren(...STATES.map(([code, name]) => el("option", name, { value: code })));
    $("push-form").addEventListener("submit", (ev) => this.savePush(ev));
    $("push-test").addEventListener("click", () => this.testPush());
    $("push-random").addEventListener("click", () => this.randomTopic());
    $("push-token-clear").addEventListener("click", () => this.savePush(null, ""));
    for (const radio of this.dialog.querySelectorAll('input[name="mains_position"]')) {
      radio.addEventListener("change", () => {
        this.src.mains_position = radio.value;
        this.buildRoles();
      });
    }
  }

  update(data) {
    const before = circuitSignature(this.data);
    this.data = data;
    // Kreise oder Gruppen geändert (auch bei offenem Dialog): Freigaben neu zeigen, solange nichts gespeichert wird
    if (this.account.canManage && before !== circuitSignature(data) && !this.account.saving.size) {
      this.account.renderDetail();
    }
    if (this.dialog.open) return; // Eingaben im offenen Dialog nicht überschreiben
    this.build();
  }

  // Tab darf diese Rolle sehen: data-admin nur für Administratoren, data-manager auch für Manager.
  // Verborgen wird über das CSS (body[data-role]); hier geht es nur um den Tab, der sich öffnet.
  allowed(tab) {
    if (this.role === "admin") return true;
    if ("manager" in tab.dataset) return this.role === "manager";
    return !("admin" in tab.dataset);
  }

  // scope: "setup" (Gruppen, Kreise, Preise) oder "settings" (Technik, System, Konto)
  open(scope = "settings") {
    const { title } = SCOPES[scope];
    $("settings-title").textContent = title;
    const tabs = [...this.dialog.querySelectorAll("[role=tab]")];
    for (const tab of tabs) tab.hidden = tab.dataset.scope !== scope;
    this.build();
    const first = tabs.find((tab) => tab.dataset.scope === scope && this.allowed(tab));
    if (first) this.showTab(first.dataset.tab);
    this.dialog.showModal();
  }

  showTab(name) {
    for (const tab of this.dialog.querySelectorAll("[role=tab]")) {
      const on = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(on));
      $(`tab-${tab.dataset.tab}`).hidden = !on;
    }
    if (name === "sources") void this.loadSources();
    if (name === "connectors") void this.connectors.load();
    if (name === "push") void this.loadPush();
    if (name === "alarm") void this.loadAlarm();
    if (name === "system") void this.loadSystem();
    if (name === "about") void this.loadAbout();
    if (name === "account") void this.account.load();
    if (name === "export") $("export-period").textContent = this.getPeriod().label;
  }

  build() {
    if (!this.data) return;
    this.buildGroups();
    this.buildChannels();
    for (const [kind, title, hint] of PRICE_KINDS) this.buildPriceBlock(kind, title, hint);
  }

  circuits() {
    return this.data.channels.filter((c) => c.kind === "circuit");
  }

  async afterSave() {
    await this.onSaved();
    this.build();
  }

  // ---------------------------------------------------------------- Gruppen

  buildGroups() {
    const list = $("group-list");
    list.replaceChildren();
    const names = Object.fromEntries(this.data.channels.map((c) => [c.key, c.name]));
    if (!this.data.groups.length) list.append(el("li", "Noch keine Gruppe angelegt.", { class: "muted" }));
    for (const g of this.data.groups) {
      const li = el("li", null, { class: "group-item" });
      const text = el("div");
      text.append(userText(g.name, "strong"), el("small", g.members.map((k) => names[k] || k).join(", "), { class: "muted", translate: "no" }));
      const edit = el("button", "Bearbeiten", { type: "button" });
      edit.addEventListener("click", () => this.fillGroupForm(g));
      const del = el("button", "Löschen", { type: "button", class: "danger" });
      del.addEventListener("click", () => this.deleteGroup(g));
      li.append(text, edit, del);
      list.append(li);
    }
    const box = $("group-choices");
    const checked = new Set([...box.querySelectorAll("input:checked")].map((b) => b.value));
    box.replaceChildren();
    for (const c of this.circuits()) {
      const label = el("label", null, { class: "choice", translate: "no" }); // Kreisname
      const cb = el("input", null, { type: "checkbox", name: "member", value: c.key, checked: checked.has(c.key) });
      label.append(cb, document.createTextNode(` ${c.name}`));
      box.append(label);
    }
  }

  fillGroupForm(group) {
    const form = $("group-form");
    form.group_id.value = group.id;
    form.group_name.value = group.name;
    form.group_alarm.value = group.alarm_w == null ? "" : String(group.alarm_w).replace(".", ",");
    for (const cb of form.querySelectorAll('input[name="member"]')) cb.checked = group.members.includes(cb.value);
    setMsg($("group-msg"), t("Bearbeite „{}“.", group.name)); // der Name bleibt unübersetzt
  }

  resetGroupForm() {
    const form = $("group-form");
    form.reset();
    form.group_id.value = "";
    setMsg($("group-msg"), "");
  }

  async saveGroup(ev) {
    ev.preventDefault();
    const form = ev.currentTarget;
    const members = [...form.querySelectorAll('input[name="member"]:checked')].map((b) => b.value);
    try {
      await api("/api/group", {
        id: form.group_id.value ? Number(form.group_id.value) : null,
        name: form.group_name.value,
        alarm_w: form.group_alarm.value,
        members,
      });
      this.resetGroupForm();
      setMsg($("group-msg"), "Gespeichert.");
      await this.afterSave();
    } catch (err) {
      setMsg($("group-msg"), err.message, true);
    }
  }

  async deleteGroup(group) {
    if (!window.confirm(t("Gruppe „{}“ löschen?", group.name))) return;
    try {
      await api("/api/group/delete", { id: group.id });
      await this.afterSave();
    } catch (err) {
      setMsg($("group-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- Kreise

  buildChannels() {
    const body = $("channel-rows");
    body.replaceChildren();
    this.rows = new Map();
    for (const c of this.circuits()) {
      const name = el("input", null, { type: "text", maxlength: "60", "aria-label": "Name" });
      name.value = c.name;
      const phase = el("select", null, { "aria-label": "Phase" });
      for (const p of ["", "L1", "L2", "L3"]) phase.append(el("option", p || "–", { value: p }));
      phase.value = c.phase || "";
      const price = el("input", null, {
        type: "text",
        inputmode: "decimal",
        size: "6",
        "aria-label": "Preis €/kWh",
        placeholder: "Standard",
      });
      price.value = c.price_custom ? String(c.price).replace(".", ",") : "";
      const alarm = alarmInput(c.alarm_w);
      const tr = el("tr");
      for (const [input, label] of [
        [name, "Name"],
        [phase, "Phase"],
        [price, "€/kWh"],
        [alarm, "Alarm ab W"],
      ]) {
        const td = el("td", null, { "data-label": label });
        td.append(input);
        tr.append(td);
        // Beim Verlassen des Feldes (Auswahl: sofort) speichern, kein Knopf nötig
        input.addEventListener("change", () => void this.saveChannel(c.key));
      }
      body.append(tr);
      this.rows.set(c.key, { name, phase, price, alarm });
    }
  }

  async saveChannel(key) {
    const r = this.rows.get(key);
    const inputs = [r.name, r.phase, r.price, r.alarm];
    try {
      await api("/api/channel", {
        channels: [{ key, name: r.name.value, phase: r.phase.value, price: r.price.value, alarm_w: r.alarm.value }],
      });
      for (const input of inputs) input.removeAttribute("aria-invalid");
      setMsg($("channel-msg"), t("„{}“ gespeichert.", r.name.value));
      await this.onSaved(); // Liste nicht neu aufbauen, sonst springt der Fokus
    } catch (err) {
      for (const input of inputs) input.setAttribute("aria-invalid", "true");
      setMsg($("channel-msg"), `${r.name.value}: ${err.message}`, true);
    }
  }

  // ---------------------------------------------------------------- Preise

  buildPriceBlock(kind, title, hint) {
    const box = $(`prices-${kind}`);
    const entries = this.data.prices[kind];
    const tbody = el("tbody");
    const dateIn = el("input", null, { type: "date", "aria-label": "Gültig ab" });
    const valueIn = el("input", null, { type: "text", inputmode: "decimal", required: true, "aria-label": "€/kWh" });
    const msg = el("output", null, { class: "msg" });
    for (const p of entries) {
      const edit = el("button", "Bearbeiten", { type: "button" });
      edit.addEventListener("click", () => {
        dateIn.value = p.from || "";
        valueIn.value = priceText(p.price);
        setMsg(msg, "");
      });
      const del = el("button", "Löschen", { type: "button", class: "danger" });
      del.disabled = entries.length < 2;
      del.addEventListener("click", () => this.deletePrice(kind, p, msg));
      const actions = el("td", null, { class: "row-actions" });
      actions.append(edit, del);
      const tr = el("tr");
      tr.append(
        el("td", p.from ? dateText(p.from) : "Beginn"),
        el("td", p.to ? dateText(p.to) : "heute"),
        el("td", priceText(p.price), { class: "num" }),
        actions,
      );
      tbody.append(tr);
    }
    const table = el("table", null, { class: "data" });
    const head = el("thead");
    const hr = el("tr");
    hr.append(el("th", "Gültig ab"), el("th", "Gültig bis"), el("th", "€/kWh", { class: "num" }), el("th"));
    head.append(hr);
    table.append(head, tbody);
    const wrap = el("div", null, { class: "table-wrap" });
    wrap.append(table);

    const form = el("form", null, { class: "stack" });
    const row = el("div", null, { class: "form-row" });
    const l1 = el("label", "Gültig ab");
    l1.append(dateIn);
    const l2 = el("label", "€/kWh");
    l2.append(valueIn);
    row.append(l1, l2);
    const actions = el("div", null, { class: "actions" });
    const reset = el("button", "Neu", { type: "button", class: "ghost" });
    reset.addEventListener("click", () => {
      form.reset();
      setMsg(msg, "");
    });
    actions.append(el("button", "Speichern", { type: "submit", class: "primary" }), reset, msg);
    form.append(row, actions);
    form.addEventListener("submit", (ev) => this.savePrice(ev, kind, dateIn, valueIn, msg));

    box.replaceChildren(el("h3", title), el("p", hint, { class: "muted small" }), wrap, form);
  }

  async savePrice(ev, kind, dateIn, valueIn, msg) {
    ev.preventDefault();
    try {
      await api("/api/price", { kind, valid_from: dateIn.value, price: valueIn.value });
      await this.afterSave();
      setMsg($(`prices-${kind}`).querySelector("output"), "Gespeichert.");
    } catch (err) {
      setMsg(msg, err.message, true);
    }
  }

  async deletePrice(kind, p, msg) {
    const label = p.from ? t("ab {}", dateText(p.from)) : t("ab Beginn");
    if (!window.confirm(t("Preis {} löschen?", label))) return;
    try {
      await api("/api/price/delete", { kind, valid_from: p.valid_from });
      await this.afterSave();
    } catch (err) {
      setMsg(msg, err.message, true);
    }
  }

  // ---------------------------------------------------------------- Quellen

  async loadSources() {
    try {
      this.src = await api("/api/sources");
    } catch (err) {
      setMsg($("sources-msg"), err.message, true);
      return;
    }
    for (const radio of this.dialog.querySelectorAll('input[name="mains_position"]')) {
      radio.checked = radio.value === this.src.mains_position;
    }
    for (const radio of this.dialog.querySelectorAll('input[name="price_mode"]')) {
      radio.checked = radio.value === this.src.price_mode;
    }
    this.fillSuggestions();
    $("sources-push-hint").hidden = this.src.push;
    const channelSelect = $("channel-connector");
    // Der Push-Eintrag (Wert "") steht nur, solange er gewählt ist; ohne Daten heißt er „Keine Quelle“
    const pushLabel = this.src.push_active ? "Home Assistant (Push)" : "Keine Quelle gewählt";
    channelSelect.replaceChildren(
      ...(this.src.channel_connector === "" ? [el("option", pushLabel, { value: "" })] : []),
      ...this.src.channel_connectors.map((c) => el("option", `${c.name} (${c.id})`, { value: c.id })),
    );
    channelSelect.value = this.src.channel_connector;
    const plantText = (v) => (v == null ? "" : String(v).replace(".", ","));
    this.dialog.querySelector('[name=meter_import]').value = this.src.meters.import;
    this.dialog.querySelector('[name=meter_export]').value = this.src.meters.export;
    this.dialog.querySelector('[name=plant_pv]').value = plantText(this.src.plant.pv_kwp);
    this.dialog.querySelector('[name=plant_bat]').value = plantText(this.src.plant.battery_kwh);
    this.buildRoles();
  }

  // Vorschläge je Eingangsart: nur Eingänge mit passender oder unbekannter Einheit, keine Kreise
  fillSuggestions() {
    const info = this.src.available_info ?? {};
    for (const [kind, units] of Object.entries(SUGGEST_UNITS)) {
      const names = Object.keys(this.src.available).filter((entity) => {
        const { unit = "", channel = false } = info[entity] ?? {};
        return !channel && (unit === "" || units.includes(unit.toLowerCase()));
      });
      $(`entity-list-${kind}`).replaceChildren(...names.map((e) => el("option", null, { value: e })));
    }
  }

  // Aktueller Wert einer Rolle aus den gemeldeten Eingängen, mit Vorzeichen-Umkehr
  roleValue(role) {
    const cfg = this.src.sources[role];
    if (!cfg.entities.length) return null;
    const parts = cfg.entities.map((e) => this.src.available[e]);
    if (parts.some((v) => v == null)) return null;
    const sum = parts.reduce((a, b) => a + b, 0);
    return cfg.invert ? -sum : sum;
  }

  buildRoles() {
    const box = $("source-roles");
    box.replaceChildren();
    for (const spec of ROLES) box.append(this.roleBlock(...spec));
  }

  roleBlock(role, label, sign, signed, kind) {
    const cfg = this.src.sources[role];
    const fromMains = role === "grid" && this.src.mains_position === "grid";
    const block = el("fieldset", null, { class: "role" });
    block.append(el("legend", `${t(label)} (${t(sign)})`));
    const value = this.roleValue(role);
    const socShare = value == null ? null : value / 100;
    const now = role === "soc" ? fmt.pct(socShare) : fmt.w(value);
    if (fromMains) {
      block.append(el("p", "Kommt aus den Vue-Hauptphasen (Summe L1–L3).", { class: "muted small" }));
    } else {
      const chips = el("div", null, { class: "entity-chips" });
      for (const ent of cfg.entities) {
        const chip = el("span", null, { class: "entity-chip" });
        const rm = el("button", "✕", { type: "button", "aria-label": t("{} entfernen", ent) });
        rm.addEventListener("click", () => {
          cfg.entities = cfg.entities.filter((e) => e !== ent);
          this.buildRoles();
        });
        chip.append(document.createTextNode(ent), rm);
        chips.append(chip);
      }
      if (!cfg.entities.length) chips.append(el("span", "kein Eingang", { class: "muted small" }));
      const add = el("div", null, { class: "entity-add" });
      const input = el("input", null, { type: "text", list: `entity-list-${kind}`, placeholder: "Eingang wählen oder eintippen", "aria-label": `${label}: Eingang` });
      const btn = el("button", "Hinzufügen", { type: "button" });
      btn.addEventListener("click", () => {
        const ent = input.value.trim();
        if (!ent || cfg.entities.includes(ent)) return;
        if (role === "soc") cfg.entities = [ent];
        else cfg.entities.push(ent);
        this.buildRoles();
      });
      add.append(input, btn);
      block.append(chips, add);
    }
    if (signed) {
      const inv = el("label", null, { class: "choice" });
      const cb = el("input", null, { type: "checkbox", checked: cfg.invert });
      cb.addEventListener("change", () => {
        cfg.invert = cb.checked;
        this.buildRoles();
      });
      inv.append(cb, document.createTextNode(" Vorzeichen umkehren"));
      block.append(inv);
    }
    if (!fromMains) block.append(el("p", `Aktuell: ${now}`, { class: "small" }));
    return block;
  }

  async saveSources() {
    const pick = (name) => this.dialog.querySelector(`input[name="${name}"]:checked`)?.value;
    try {
      await api("/api/sources", {
        sources: this.src.sources,
        mains_position: pick("mains_position"),
        price_mode: pick("price_mode"),
        channel_connector: $("channel-connector").value,
        meters: {
          import: this.dialog.querySelector('[name=meter_import]').value,
          export: this.dialog.querySelector('[name=meter_export]').value,
        },
        plant: {
          pv_kwp: this.dialog.querySelector('[name=plant_pv]').value,
          battery_kwh: this.dialog.querySelector('[name=plant_bat]').value,
        },
      });
      setMsg($("sources-msg"), "Gespeichert. Neue Zähler beginnen ab jetzt.");
      await this.onSaved();
    } catch (err) {
      setMsg($("sources-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- Push (ntfy)

  showPush(cfg) {
    const form = $("push-form");
    const { clear, replace, quiet, reports } = cfg.options;
    form.push_url.value = cfg.url;
    form.push_token.value = "";
    $("push-token-hint").hidden = !cfg.has_token;
    form.opt_clear.checked = clear;
    form.opt_replace.checked = replace;
    form.quiet_enabled.checked = quiet.enabled;
    form.quiet_start.value = quiet.start;
    form.quiet_end.value = quiet.end;
    form.quiet_resend.checked = quiet.resend;
    form.report_day.checked = reports.day;
    form.report_week.checked = reports.week;
    form.report_month.checked = reports.month;
    form.report_now.checked = reports.now;
    form.report_time.value = reports.time;
  }

  pushOptions() {
    const form = $("push-form");
    return {
      clear: form.opt_clear.checked,
      replace: form.opt_replace.checked,
      quiet: {
        enabled: form.quiet_enabled.checked,
        start: form.quiet_start.value,
        end: form.quiet_end.value,
        resend: form.quiet_resend.checked,
      },
      reports: {
        day: form.report_day.checked,
        week: form.report_week.checked,
        month: form.report_month.checked,
        now: form.report_now.checked,
        time: form.report_time.value,
      },
    };
  }

  async loadPush() {
    try {
      this.showPush(await api("/api/push"));
    } catch (err) {
      setMsg($("push-msg"), err.message, true);
    }
  }

  // token: undefined = Feld übernehmen (leer = behalten), "" = gespeichertes Token löschen
  async savePush(ev, token) {
    ev?.preventDefault();
    const form = $("push-form");
    const typed = form.push_token.value.trim();
    try {
      this.showPush(await api("/api/push", {
          url: form.push_url.value,
          token: token ?? (typed || null),
          options: this.pushOptions(),
        }));
      setMsg($("push-msg"), "Gespeichert.");
      return true;
    } catch (err) {
      setMsg($("push-msg"), err.message, true);
      return false;
    }
  }

  // Erst speichern, damit der Test die Adresse im Feld nutzt
  async testPush() {
    if (!(await this.savePush(null))) return;
    setMsg($("push-msg"), "Sende …");
    try {
      const res = await api("/api/push/test", {});
      setMsg(
        $("push-msg"),
        `Gesendet an ${res.server}, Thema endet auf „${res.topic_end}“. Kommt nichts an? Dann muss das Thema in der App genau so enden.`,
      );
    } catch (err) {
      setMsg($("push-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- Alarme

  async loadAlarm() {
    try {
      $("alarm-form").alarm_delay.value = (await api("/api/alarm-settings")).delay_s;
    } catch (err) {
      setMsg($("alarm-msg"), err.message, true);
    }
  }

  async saveAlarm() {
    const input = $("alarm-form").alarm_delay;
    try {
      const res = await api("/api/alarm-settings", { delay_s: input.value });
      input.value = res.delay_s;
      setMsg($("alarm-msg"), "Gespeichert.");
    } catch (err) {
      setMsg($("alarm-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- System (Name, Backup)

  // eigener Weg neben showSystem: Das Speichern der anderen Felder lässt den Schalter stehen
  showProxy(cfg) {
    if (this.savingProxy) return; // das laufende Speichern zeigt den Stand und gibt frei
    $("proxy-form").trust_proxy.checked = cfg.trust_proxy;
    $("proxy-fields").disabled = false;
    setMsg($("proxy-msg"), "");
  }

  async loadSystem() {
    // bedienbar erst mit dem Stand des Servers, sonst speicherte ein Klick ein falsches "aus"
    $("proxy-fields").disabled = true;
    setMsg($("proxy-msg"), "");
    const turn = ++this.proxyTurn;
    try {
      const cfg = await api("/api/system");
      this.showSystem(cfg);
      if (turn === this.proxyTurn) this.showProxy(cfg);
      this.showBackup(await api("/api/backup"));
      this.showUpdate(await api("/api/update"));
    } catch (err) {
      setMsg($("system-msg"), err.message, true);
      // der gesperrte Schalter braucht seine eigene Erklärung
      if ($("proxy-fields").disabled) setMsg($("proxy-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- Auto-Update

  showUpdate(st) {
    const form = $("update-form");
    this.updateShown = st;
    $("update-version").textContent = st.version;
    form.update_enabled.checked = st.enabled;
    form.update_repo.value = st.repo;
    form.update_interval.value = String(st.interval_s);
    form.update_rc.checked = st.rc;
    form.update_clear.checked = false;
    form.update_token.value = "";
    form.update_token.placeholder = st.token_set ? "gespeichert, leer lassen zum Behalten" : "";
    const parts = [];
    // jedes Stück einzeln durch t(): der Beobachter übersetzt nur ganze Textknoten
    if (st.checked) parts.push(t("Letzte Prüfung: {}", fmt.dateTime(st.checked)));
    if (st.latest) parts.push(t("neuestes Release: {}", st.latest));
    else if (st.checked && !st.error) parts.push(t("aktuell"));
    if (st.pending) parts.push(t("neue Version wird gerade bestätigt"));
    if (st.failed) parts.push(t("{} fehlgeschlagen: {}", st.failed.tag, st.failed.reason));
    $("update-status").textContent = parts.join(" · ");
    setMsg($("update-msg"), st.error || "", Boolean(st.error));
  }

  async saveUpdate(ev) {
    ev.preventDefault();
    const form = $("update-form");
    try {
      this.showUpdate(await api("/api/update", changedUpdate(form, this.updateShown)));
      setMsg($("update-msg"), "Gespeichert.");
    } catch (err) {
      setMsg($("update-msg"), err.message, true);
    }
  }

  async runUpdate() {
    setMsg($("update-msg"), "Prüfe …");
    try {
      const st = await api("/api/update/run", {});
      this.showUpdate(st);
      if (st.pending) {
        const installed = st.latest ? `Version ${st.latest}` : "Neue Version"; // leer nach Speichern während der Installation
        setMsg($("update-msg"), `${installed} installiert, Server startet neu …`);
        await this.waitForServer($("update-msg"));
      } else if (!st.error) {
        // Ohne Zeitstempel hat der Server das Ergebnis verworfen: währenddessen wurde gespeichert
        setMsg(
          $("update-msg"),
          st.checked ? "Keine neuere Version gefunden." : "Einstellungen wurden währenddessen geändert, bitte erneut prüfen.",
        );
      }
    } catch (err) {
      setMsg($("update-msg"), err.message, true);
    }
  }

  showSystem(cfg) {
    this.system = cfg; // Stand, gegen den saveSystem die geänderten Felder erkennt
    $("system-form").hostname.value = cfg.hostname;
    $("system-form").holiday_state.value = cfg.holiday_state;
    const lang = $("system-form").language;
    lang.replaceChildren(...Object.entries(cfg.languages).map(([code, name]) => el("option", name, { value: code })));
    lang.value = cfg.language;
    window.dispatchEvent(new CustomEvent("energie-system", { detail: cfg }));
    $("system-url").textContent = `${cfg.hostname}.local:${location.port || 80}`;
    const note = cfg.running
      ? `Antwortet im Netz mit ${cfg.address}.`
      : "mDNS läuft nicht (Port 5353 belegt oder keine Netzwerkkarte).";
    setMsg($("system-msg"), note, !cfg.running);
  }

  async saveProxy(ev) {
    ev.preventDefault();
    const box = $("proxy-form").trust_proxy;
    const fields = $("proxy-fields");
    this.savingProxy = true;
    fields.disabled = true;
    setMsg($("proxy-msg"), "");
    try {
      // immer den angezeigten Wert senden: "Gespeichert." heißt dann, dass genau er gilt
      const saved = await api("/api/system", { trust_proxy: box.checked });
      box.checked = saved.trust_proxy;
      setMsg($("proxy-msg"), "Gespeichert.");
    } catch (err) {
      setMsg($("proxy-msg"), err.message, true);
    } finally {
      this.savingProxy = false;
      this.proxyTurn += 1; // vorher begonnenes Laden kennt den neuen Stand nicht
      fields.disabled = false;
    }
  }

  async saveSystem(ev) {
    ev.preventDefault();
    if (this.savingSystem) return; // ein zweites Absenden vergliche gegen den Stand vor dem ersten
    this.savingSystem = true;
    const form = $("system-form");
    const button = form.querySelector('[type="submit"]');
    const controls = [form.hostname, form.holiday_state, form.language];
    const fields = {
      hostname: form.hostname.value,
      holiday_state: form.holiday_state.value,
      language: form.language.value,
    };
    // gesperrt, solange das Speichern läuft: Eingaben danach gingen mit der Antwort verloren
    button.disabled = true;
    for (const control of controls) control.disabled = true;
    try {
      // nur Geändertes senden: eine ältere Seite überschreibt sonst, was ein anderes Gerät
      // inzwischen gespeichert hat (der Server behält fehlende Felder)
      const changed = Object.fromEntries(
        Object.entries(fields).filter(([key, value]) => value !== this.system?.[key]),
      );
      const saved = await api("/api/system", changed);
      if (adoptLanguage(saved.language)) return; // Seite lädt in der neuen Sprache neu
      this.showSystem(saved);
    } catch (err) {
      setMsg($("system-msg"), err.message, true);
    } finally {
      this.savingSystem = false;
      button.disabled = false;
      for (const control of controls) control.disabled = false;
    }
  }

  // Neustart: warten, bis der Server wieder antwortet, dann die Seite neu laden
  async restartServer() {
    if (!window.confirm(t("Server jetzt neu starten?"))) return;
    setMsg($("restart-msg"), "Starte neu …");
    try {
      await api("/api/system/restart", {});
    } catch (err) {
      setMsg($("restart-msg"), err.message, true);
      return;
    }
    await this.waitForServer($("restart-msg"));
  }

  // Warten, bis der Server wieder antwortet, dann die Seite neu laden
  async waitForServer(out) {
    const deadline = Date.now() + RESTART_WAIT_MS;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, RESTART_POLL_MS));
      try {
        await fetch("/api/health"); // jede Antwort zählt, auch 404 einer älteren Version nach Rückfall
        window.location.reload();
        return;
      } catch {
        // Server noch nicht wieder da
      }
    }
    setMsg(out, "Der Server antwortet nicht. Bitte nachsehen.", true);
  }

  async loadAbout() {
    const list = $("about-list");
    try {
      const info = await api("/api/about");
      const date = info.last_change ? parseIso(info.last_change).toLocaleDateString(locale()) : "–";
      const rows = [
        ["Programm", info.name],
        ["Version", info.version],
        ["Letzte Änderung", date],
        ["Autor", info.author || "–"],
        ["Lizenz", info.license || "–"],
        ["Python", info.python],
        ["Prozess-Nr. (PID)", String(info.pid)],
      ];
      const license = el("dd", `${info.license || "–"} · `);
      license.append(el("a", "Lizenztext lesen", { href: "/license", target: "_blank", rel: "noopener" }));
      list.replaceChildren(
        ...rows.flatMap(([label, value]) => [el("dt", label), label === "Lizenz" ? license : el("dd", value)]),
      );
    } catch (err) {
      list.replaceChildren(el("dd", err.message));
    }
  }

  showBackup(cfg) {
    const form = $("backup-form");
    form.backup_enabled.checked = cfg.enabled;
    form.backup_time.value = cfg.time;
    form.backup_keep.value = cfg.keep;
    form.backup_dir.value = cfg.dir;
    form.backup_dir.placeholder = cfg.default_directory;
    $("backup-dir").textContent = cfg.directory;
    const last = cfg.last;
    const when = last.ts ? new Date(last.ts * 1000).toLocaleString(locale()) : null;
    let text = "Noch keine Sicherung.";
    if (when) text = last.ok ? `Letzte Sicherung: ${when}` : `Letzte Sicherung fehlgeschlagen (${when}): ${last.error}`;
    $("backup-last").textContent = text;
    $("backup-files").replaceChildren(
      ...cfg.files.map((f) => el("li", `${f.name} · ${SIZE_MB.format(f.size / 1048576)} MB`)),
    );
  }

  async saveBackup(ev) {
    ev?.preventDefault();
    const form = $("backup-form");
    try {
      this.showBackup(
        await api("/api/backup", {
          enabled: form.backup_enabled.checked,
          time: form.backup_time.value,
          keep: form.backup_keep.value,
          dir: form.backup_dir.value,
        }),
      );
      setMsg($("backup-msg"), "Gespeichert.");
      return true;
    } catch (err) {
      setMsg($("backup-msg"), err.message, true);
      return false;
    }
  }

  // Erst speichern, damit die Sicherung den Ordner im Feld nutzt
  async runBackup() {
    if (!(await this.saveBackup())) return;
    setMsg($("backup-msg"), "Sichere …");
    try {
      this.showBackup(await api("/api/backup/run", {}));
      setMsg($("backup-msg"), "Sicherung angelegt.");
    } catch (err) {
      setMsg($("backup-msg"), err.message, true);
    }
  }

  // ---------------------------------------------------------------- Export

  async exportCsv(ev) {
    ev.preventDefault();
    const form = $("export-form");
    const parts = [...form.querySelectorAll('input[name="part"]:checked')].map((i) => i.value);
    if (!parts.length) {
      setMsg($("export-msg"), "Mindestens einen Inhalt wählen.", true);
      return;
    }
    const params = new URLSearchParams(this.getPeriod().query);
    params.set("parts", parts.join(","));
    params.set("costs", form.costs.checked ? "1" : "0");
    params.set("price", form.price.checked ? "1" : "0");
    params.set("mode", form.mode.value);
    // Der Download läuft an api() vorbei: vorher prüfen, ob die Sitzung noch gilt
    try {
      if (!(await api("/api/auth")).user) {
        window.location.reload();
        return;
      }
    } catch (err) {
      setMsg($("export-msg"), err.message, true);
      return;
    }
    const link = el("a", null, { href: `/api/export.csv?${params}`, download: "" });
    document.body.append(link);
    link.click();
    link.remove();
    setMsg($("export-msg"), "Download gestartet.");
  }

  // Langer Zufallsname, damit niemand das Thema errät
  randomTopic() {
    const bytes = crypto.getRandomValues(new Uint8Array(12));
    const id = [...bytes].map((b) => b.toString(36).padStart(2, "0")).join("").slice(0, 20);
    const form = $("push-form");
    const base = form.push_url.value.trim().match(/^(https?:\/\/[^/]+\/(?:.*\/)?)/)?.[1] || "https://ntfy.sh/";
    form.push_url.value = `${base}energie-${id}`;
    setMsg($("push-msg"), "Noch nicht gespeichert.");
  }
}
