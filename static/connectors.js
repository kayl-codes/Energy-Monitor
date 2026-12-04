// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Einstellungen → Konnektoren: Geräte und APIs als Messquellen anbinden, testen, speichern.
import { $, el, api, setMsg, locale, t } from "./util.js";

const NUMBER = new Intl.NumberFormat(locale(), { maximumFractionDigits: 2 });
const withUnit = (value, unit) => `${NUMBER.format(value)}${unit ? ` ${unit}` : ""}`;
const DEFAULT_INTERVAL = 5;
const REFRESH_MS = 2000;
const MAX_REFRESHES = 10; // höchstens 20 s auf den ersten Abruf warten
const ALL_CATEGORIES = "";
const STATE_TEXT = { ok: "verbunden", error: "Fehler", off: "ausgeschaltet", wait: "wird abgefragt …" };

const newSignal = () => ({ name: "", path: "", factor: "1", unit: "" });

function labelled(text, input, help) {
  const label = el("label", text);
  label.append(input);
  if (help) label.append(el("small", help, { class: "muted" }));
  return label;
}

function textInput(name, value, attrs = {}) {
  return el("input", null, { type: "text", name, value: value ?? "", autocomplete: "off", ...attrs });
}

// Zeilen „Name | Pfad | Faktor“ für Typen mit frei wählbaren Werten
class SignalEditor {
  constructor(signals, field = {}) {
    this.field = field;
    this.box = el("div", null, { class: "sig-editor" });
    this.rows = el("div", null, { class: "stack" });
    const add = el("button", "Wert hinzufügen", { type: "button" });
    add.addEventListener("click", () => this.add(newSignal()));
    this.box.append(this.rows, add);
    for (const s of signals.length ? signals : [newSignal()]) this.add(s);
  }

  add(signal) {
    const row = el("div", null, { class: "sig-row" });
    const remove = el("button", "✕", { type: "button", class: "icon", "aria-label": "Wert entfernen" });
    remove.addEventListener("click", () => row.remove());
    row.append(
      textInput("sig_name", signal.name, { placeholder: "Name, z. B. leistung", "aria-label": "Wertname", maxlength: "32" }),
      textInput("sig_path", signal.path, { placeholder: this.field.path_placeholder ?? "Pfad, z. B. apower", "aria-label": this.field.path_label ?? "Pfad in der Antwort" }),
      textInput("sig_factor", String(signal.factor).replace(".", ","), { placeholder: "Faktor", "aria-label": "Faktor", inputmode: "decimal" }),
      textInput("sig_unit", signal.unit ?? "", { placeholder: "Einheit", "aria-label": "Einheit (optional)", maxlength: "8" }),
      remove,
    );
    this.rows.append(row);
  }

  value() {
    return [...this.rows.children].map((row) => ({
      name: row.querySelector("[name=sig_name]").value,
      path: row.querySelector("[name=sig_path]").value,
      factor: row.querySelector("[name=sig_factor]").value,
      unit: row.querySelector("[name=sig_unit]").value,
    }));
  }
}

export class ConnectorsTab {
  constructor() {
    this.types = [];
    this.categories = {};
    this.category = ALL_CATEGORIES; // Vorfilter der Typliste im Formular
    this.items = [];
    this.current = null; // bearbeiteter Konnektor oder null (neu)
    this.inputs = {};
    this.editor = null;
    this.timer = null;
    $("conn-add").addEventListener("click", () => this.edit(null));
  }

  async load(keepMessage = false) {
    try {
      const data = await api("/api/connectors");
      this.types = data.types;
      this.categories = data.categories;
      this.items = data.items;
      this.renderList();
      if (!keepMessage) setMsg($("conn-msg"), "");
    } catch (err) {
      setMsg($("conn-msg"), err.message, true);
    }
  }

  typeLabel(type) {
    return this.types.find((t) => t.type === type)?.label ?? type;
  }

  renderList() {
    const list = $("conn-list");
    if (!this.items.length) {
      list.replaceChildren(el("li", "Noch kein Konnektor eingerichtet.", { class: "muted" }));
      return;
    }
    list.replaceChildren(...this.items.map((item) => this.listItem(item)));
  }

  listItem(item) {
    const st = item.status;
    const detail =
      st.state === "error"
        ? st.error
        : st.signals.map((s) => `${s.name} ${s.value == null ? "–" : withUnit(s.value, s.unit)}`).join(" · ");
    const text = el("div");
    text.append(el("strong", `${item.name} (${item.id})`), el("small", `${this.typeLabel(item.type)} · ${t(STATE_TEXT[st.state])}${detail ? ` · ${detail}` : ""}`));
    const edit = el("button", "Bearbeiten", { type: "button" });
    edit.addEventListener("click", () => this.edit(item));
    const li = el("li", null, { class: "group-item" });
    li.append(el("span", null, { class: `conn-dot ${st.state}`, "aria-hidden": "true" }), text, edit);
    return li;
  }

  // ------------------------------------------------------------------ Formular

  edit(item) {
    this.current = item;
    const type = item?.type ?? this.types.find((t) => !this.category || t.category === this.category)?.type;
    this.buildForm(type, item);
    $("conn-form").hidden = false;
    $("conn-form").scrollIntoView({ block: "nearest" });
  }

  buildForm(type, item) {
    const info = this.types.find((t) => t.type === type);
    const form = $("conn-form");
    const keep = this.inputs.name?.value;
    this.inputs = {};
    const parts = [];
    parts.push(this.typeRow(type, item));
    if (info?.description) parts.push(el("p", info.description, { class: "muted small" }));
    this.inputs.name = textInput("name", item?.name ?? keep ?? "", { required: true, maxlength: "40", placeholder: "z. B. Shelly Büro" });
    parts.push(labelled("Name", this.inputs.name, item ? `Die Werte heißen ${item.id}:<Wert>.` : "Daraus entsteht die Kennung, unter der die Werte in den Quellen erscheinen."));
    this.inputs.interval = textInput("interval", item?.interval ?? DEFAULT_INTERVAL, { inputmode: "numeric", size: "5" });
    parts.push(labelled("Abfrage alle … Sekunden", this.inputs.interval));
    const config = item?.config ?? {};
    for (const field of info?.fields ?? []) parts.push(this.fieldRow(field, config));
    this.inputs.enabled = el("input", null, { type: "checkbox", name: "enabled" });
    this.inputs.enabled.checked = item?.enabled ?? true;
    const enabled = el("label", null, { class: "choice" });
    enabled.append(this.inputs.enabled, " Aktiv");
    parts.push(enabled, this.actions(item), el("div", null, { id: "conn-result" }));
    form.replaceChildren(...parts);
  }

  typeRow(type, item) {
    if (item) return el("p", `Typ: ${this.typeLabel(type)}`, { class: "muted" });
    const info = this.types.find((t) => t.type === type);
    this.category = this.category || ALL_CATEGORIES;
    const filter = el("select", null, { name: "category" });
    filter.replaceChildren(
      el("option", "Alle", { value: ALL_CATEGORIES }),
      ...Object.entries(this.categories).map(([key, label]) => el("option", label, { value: key })),
    );
    filter.value = this.category;
    const shown = this.types.filter((t) => !this.category || t.category === this.category);
    const select = el("select", null, { name: "type" });
    select.replaceChildren(...shown.map((t) => el("option", t.label, { value: t.type })));
    select.value = shown.some((t) => t.type === info?.type) ? info.type : shown[0]?.type;
    filter.addEventListener("change", () => {
      this.category = filter.value;
      const first = this.types.find((t) => !this.category || t.category === this.category);
      this.buildForm(first?.type ?? type, null);
    });
    select.addEventListener("change", () => this.buildForm(select.value, null));
    this.inputs.type = select;
    const box = el("div", null, { class: "stack" });
    box.append(labelled("Kategorie", filter), labelled("Typ", select));
    return box;
  }

  fieldRow(field, config) {
    if (field.kind === "signals") {
      this.editor = new SignalEditor(config.signals ?? [], field);
      const box = el("div", null, { class: "stack" });
      box.append(el("strong", field.label), this.editor.box);
      if (field.help) box.append(el("small", field.help, { class: "muted" }));
      return box;
    }
    if (field.kind === "select") {
      const select = el("select", null, { name: field.key });
      select.replaceChildren(...field.options.map((o) => el("option", o.label, { value: o.value })));
      select.value = config[field.key] || field.options[0].value;
      this.inputs[field.key] = select;
      return labelled(field.label, select, field.help);
    }
    const input = textInput(field.key, config[field.key] ?? "", { type: field.kind === "password" ? "password" : "text", placeholder: field.placeholder ?? "" });
    if (field.required) input.required = true;
    this.inputs[field.key] = input;
    return labelled(field.label, input, field.help);
  }

  actions(item) {
    const box = el("div", null, { class: "actions" });
    const test = el("button", "Verbindung testen", { type: "button" });
    test.addEventListener("click", () => void this.test());
    const save = el("button", "Speichern", { type: "button", class: "primary" });
    save.addEventListener("click", () => void this.save());
    const cancel = el("button", "Abbrechen", { type: "button" });
    cancel.addEventListener("click", () => {
      $("conn-form").hidden = true;
    });
    box.append(test, save, cancel);
    if (item) {
      const del = el("button", "Löschen", { type: "button" });
      del.addEventListener("click", () => void this.remove(item));
      box.append(del);
    }
    box.append(el("output", null, { id: "conn-form-msg", class: "msg" }));
    return box;
  }

  collect() {
    const info = this.types.find((t) => t.type === (this.current?.type ?? this.inputs.type.value));
    const config = {};
    for (const field of info.fields) {
      config[field.key] = field.kind === "signals" ? this.editor.value() : this.inputs[field.key].value;
    }
    return {
      id: this.current?.id,
      type: info.type,
      name: this.inputs.name.value,
      enabled: this.inputs.enabled.checked,
      interval: this.inputs.interval.value,
      config,
    };
  }

  async test() {
    const msg = $("conn-form-msg");
    setMsg(msg, "Teste …");
    try {
      const res = await api("/api/connectors/test", this.collect());
      this.showResult(res);
      setMsg(msg, res.ok ? "Verbindung steht." : "Keine Werte.", !res.ok);
    } catch (err) {
      setMsg(msg, err.message, true);
    }
  }

  showResult(res) {
    const box = $("conn-result");
    if (!res.ok) {
      box.replaceChildren(el("p", res.error, { class: "msg error" }));
      return;
    }
    const rows = res.values.map((v) => {
      const value = v.value == null ? `– (${v.problem})` : withUnit(v.value, v.unit);
      return el("li", `${v.entity} = ${value}`, { class: v.value == null ? "msg error" : null });
    });
    box.replaceChildren(el("p", "Gelesene Werte:", { class: "muted small" }), el("ul", null, { class: "plain" }));
    box.querySelector("ul").append(...rows);
  }

  async save() {
    const msg = $("conn-form-msg");
    try {
      await api("/api/connectors", this.collect());
    } catch (err) {
      setMsg(msg, err.message, true);
      return;
    }
    $("conn-form").hidden = true;
    await this.load();
    setMsg($("conn-msg"), "Gespeichert.");
    this.watchPending();
  }

  // Lädt die Liste nach, bis kein Konnektor mehr auf seinen ersten Abruf wartet
  watchPending(left = MAX_REFRESHES) {
    clearTimeout(this.timer);
    if (left <= 0) return;
    this.timer = setTimeout(async () => {
      await this.load(true);
      if (this.items.some((item) => item.status.state === "wait")) this.watchPending(left - 1);
    }, REFRESH_MS);
  }

  async remove(item) {
    if (!window.confirm(t("Konnektor „{}“ löschen?", item.name))) return;
    try {
      await api("/api/connectors/delete", { id: item.id });
    } catch (err) {
      setMsg($("conn-form-msg"), err.message, true);
      return;
    }
    $("conn-form").hidden = true;
    await this.load();
    setMsg($("conn-msg"), "Gelöscht.");
  }
}
