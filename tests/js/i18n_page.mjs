// Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
// Prüfhelfer für tests/test_i18n.py: Führt das echte static/i18n.js in Node aus und meldet als JSON,
// was t() und adoptLanguage() tun (Texte mit Werten, Muster, Fehlerpfade des Speichers, Neuladen).
// Aufruf: node i18n_page.mjs <i18n.js-URL>
// Kein Browser, keine Pakete: `document`, `localStorage` und `window` sind nachgebaut. Das DOM ist
// ein kleiner, funktionierender Baum (Elemente, Textknoten, Tree-Walker, Beobachter), damit der
// echte Übersetzungspfad (translateTree, Attribute, Teilbäume mit translate="no") läuft.

const [i18nUrl] = process.argv.slice(2);

let reloads = 0;

class FakeText {
  nodeType = 3;
  parentElement = null;
  parentNode = null;

  constructor(value) {
    this.nodeValue = value;
  }
}

class FakeElement {
  nodeType = 1;
  childNodes = [];
  parentElement = null;
  parentNode = null;

  constructor(tagName, attributes = {}, children = []) {
    this.tagName = tagName;
    this.attributes = new Map(Object.entries(attributes));
    children.forEach((child) => this.append(child));
  }

  append(child) {
    child.parentElement = this;
    child.parentNode = this;
    this.childNodes.push(child);
  }

  get lastChild() {
    return this.childNodes.at(-1) ?? null;
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  setAttribute(name, value) {
    this.attributes.set(name, value);
  }

  closest(selector) {
    if (selector !== "[translate=no]") throw new Error(`Selektor nicht nachgebaut: ${selector}`);
    if (this.getAttribute("translate") === "no") return this;
    return this.parentElement?.closest(selector) ?? null;
  }
}

// Tree-Walker über Elemente und Text in Dokumentreihenfolge; currentNode ist setzbar wie im Browser
const walkerOver = (root) => ({
  currentNode: root,
  nextNode() {
    let node = this.currentNode;
    if (node.childNodes?.length) {
      this.currentNode = node.childNodes[0];
      return this.currentNode;
    }
    while (node !== root) {
      const siblings = node.parentNode.childNodes;
      const next = siblings[siblings.indexOf(node) + 1];
      if (next) {
        this.currentNode = next;
        return next;
      }
      node = node.parentNode;
    }
    return null;
  },
});

let observed = null; // der zuletzt eingerichtete Beobachter: { callback, target, options }
globalThis.Node = { TEXT_NODE: 3, ELEMENT_NODE: 1 };
globalThis.NodeFilter = { SHOW_ELEMENT: 1, SHOW_TEXT: 4 };
globalThis.MutationObserver = class {
  constructor(callback) {
    this.callback = callback;
  }

  observe(target, options) {
    observed = { callback: this.callback, target, options };
  }
};
globalThis.document = {
  documentElement: new FakeElement("HTML"),
  createTreeWalker: (root) => walkerOver(root),
};
globalThis.window = { location: { reload: () => reloads++ } };

// Speicher in drei Ausprägungen: normal, gesperrt (setItem wirft), verwirft still
function useStorage(kind, start) {
  const data = new Map(start ? [["em_lang", start]] : []);
  globalThis.localStorage = {
    getItem: (key) => data.get(key) ?? null,
    setItem(key, value) {
      if (kind === "locked") throw new Error("gesperrt");
      if (kind !== "discarding") data.set(key, value);
    },
  };
  return data;
}

let instance = 0;
// frische Instanz je Fall: die Sprache wird beim Laden des Moduls festgelegt
const load = () => import(`${i18nUrl}?case=${instance++}`);

const result = {};

// Jede Vorlage des Katalogs mit eingesetzten Werten durch t() schicken (der Python-Test vergleicht
// das Ergebnis mit dem Algorithmus des Backends und mit der englischen Vorlage)
const catalogue = (await import(new URL("lang/en.js", i18nUrl).href)).default;
const probeValues = ["17", "x y", "3,5"];
useStorage("normal", "en");
const templateTranslator = await load();
result.templates = Object.entries(catalogue)
  .filter(([german]) => german.includes("{}"))
  .map(([german, english]) => {
    const values = Array.from({ length: german.split("{}").length - 1 }, (_, i) => probeValues[i % 3]);
    let n = 0;
    const input = german.replaceAll("{}", () => values[n++]);
    const probe = (probeInput, probeValues) => ({
      input: probeInput,
      values: probeValues,
      output: templateTranslator.t(probeInput),
    });
    const cases = [probe(input, values)];
    // ein leerer Wert passt ebenfalls in die Vorlage, auch mit Leerraum in der Mitte oder am Rand.
    // Nicht prüfbar: Leerraum am Rand, dessen Kern ein ganzer Katalogtext ist (`Einspeisung ` aus
    // `Einspeisung {}`). Die Seite kann ihn nicht von der Einrückung eines Textknotens
    // unterscheiden und übersetzt den Kern (gewollt); das Backend kennt keine Einrückung.
    const emptied = german.replaceAll("{}", "");
    const ambiguous = emptied !== emptied.trim() && emptied.trim() in catalogue;
    if (/[A-Za-zÄÖÜäöüß]{2}/.test(emptied) && !ambiguous) {
      cases.push(probe(emptied, values.map(() => "")));
    }
    return { german, english, cases };
  });

// Vorrang: Die Proben oben bleiben auch ohne die Sortierung grün. Darum zwei nachgebaute Vorlagen,
// die auf denselben Text passen (die allgemeinere zuerst), in das Katalog-Objekt legen, das die neue
// Instanz beim Laden liest, und danach wieder entfernen
const overlapping = { "zzz {}": "short {}", "zzz {} qqq {}": "long {} {}" };
Object.assign(catalogue, overlapping);
useStorage("normal", "en");
const ordered = await load();
Object.keys(overlapping).forEach((key) => delete catalogue[key]);
result.precedence = [ordered.t("zzz 1 qqq 2"), ordered.t("zzz 1")];

useStorage("normal", "en");
const en = await load();
result.english = {
  language: en.language(),
  plain: en.t("Keine neuere Version gefunden."),
  values: en.t("Version {} installiert, Server startet neu …", "1.2.3"),
  fullSentence: en.t("Neue Version installiert, Server startet neu …"), // ohne Versionsangabe (settings.js)
  groupSuffix: en.t("{} (Gruppe)", "Haus"), // der Name bleibt, wie er vergeben wurde
  emptyValue: en.t("Konto „“ löschen?"), // ein leerer Wert passt ebenfalls in die Vorlage
  padded: en.t("\n  Keine neuere Version gefunden.\t "), // Rand bleibt, nur der Kern wird übersetzt
  multiline: en.t("  Keine neuere\n Version gefunden. "), // Leerraum im Kern wird zu einem Leerzeichen
  blank: [en.t(""), en.t("   "), en.t(" 42 ")], // nichts zu übersetzen: unverändert
  unknown: en.t("Gibt es nicht im Katalog"),
  notText: en.t(42),
};

useStorage("normal");
const de = await load();
result.german = {
  language: de.language(),
  plain: de.t("Keine neuere Version gefunden."),
  values: de.t("Version {} installiert, Server startet neu …", "1.2.3"),
};

// Seite mit übersetzbarem Text, geschützten Teilbäumen und Text hinter ihnen aufbauen
const KNOWN = "Keine neuere Version gefunden.";
const text = (value) => new FakeText(value);
const element = (tag, attributes, ...children) => new FakeElement(tag, attributes, children);

function buildPage() {
  const nodes = {
    heading: text(KNOWN),
    field: element("INPUT", {
      title: KNOWN,
      placeholder: KNOWN,
      "aria-label": KNOWN,
      "data-label": KNOWN,
      class: KNOWN, // kein übersetztes Attribut
    }),
    userName: text(KNOWN), // Name aus der Nutzereingabe, geschützt durch translate="no"
    nestedName: text(KNOWN),
    protectedBox: element("SPAN", { translate: "no", title: KNOWN }),
    area: text(KNOWN),
    script: text(KNOWN),
    style: text(KNOWN),
    after: text(KNOWN), // steht hinter den übersprungenen Teilbäumen
    last: text(KNOWN), // geschützter Teilbaum als letztes Kind der Wurzel
  };
  nodes.protectedBox.append(nodes.userName);
  nodes.protectedBox.append(element("B", {}, nodes.nestedName));
  const root = element(
    "HTML",
    {},
    element("H1", {}, nodes.heading),
    nodes.field,
    nodes.protectedBox,
    element("TEXTAREA", {}, nodes.area),
    element("SCRIPT", {}, nodes.script),
    element("STYLE", {}, nodes.style),
    element("P", {}, nodes.after),
    element("DIV", { translate: "no" }, nodes.last),
  );
  return { root, nodes };
}

// "class" ist kein übersetztes Attribut und muss deutsch bleiben
const FIELD_ATTRIBUTES = ["title", "placeholder", "aria-label", "data-label", "class"];

const readPage = ({ nodes }) => ({
  heading: nodes.heading.nodeValue,
  field: Object.fromEntries(FIELD_ATTRIBUTES.map((name) => [name, nodes.field.getAttribute(name)])),
  userName: nodes.userName.nodeValue,
  nestedName: nodes.nestedName.nodeValue,
  protectedTitle: nodes.protectedBox.getAttribute("title"),
  textarea: nodes.area.nodeValue,
  script: nodes.script.nodeValue,
  style: nodes.style.nodeValue,
  after: nodes.after.nodeValue,
  last: nodes.last.nodeValue,
});

async function domCase(start) {
  useStorage("normal", start);
  observed = null;
  const page = buildPage();
  document.documentElement = page.root;
  await load();
  return { page, initial: readPage(page), observer: observed };
}

const englishDom = await domCase("en");
const { page, observer } = englishDom;
// Der Beobachter übersetzt später Eingefügtes, Textänderungen und Attribute (auch geschützte nicht)
const added = element("P", { title: KNOWN }, text(KNOWN));
const addedProtected = element("P", { translate: "no", title: KNOWN }, text(KNOWN));
page.root.append(added);
page.root.append(addedProtected);
observer.callback([{ type: "childList", addedNodes: [added, addedProtected] }]);
page.nodes.heading.nodeValue = KNOWN;
observer.callback([{ type: "characterData", target: page.nodes.heading }]);
page.nodes.field.setAttribute("title", KNOWN);
observer.callback([{ type: "attributes", target: page.nodes.field }]);
page.nodes.protectedBox.setAttribute("title", KNOWN);
observer.callback([{ type: "attributes", target: page.nodes.protectedBox }]);
page.nodes.userName.nodeValue = KNOWN;
observer.callback([{ type: "characterData", target: page.nodes.userName }]);
const germanDom = await domCase(undefined);
result.dom = {
  english: englishDom.initial,
  observes: {
    target: observer.target === page.root,
    subtree: observer.options.subtree,
    characterData: observer.options.characterData,
    attributeFilter: observer.options.attributeFilter,
  },
  afterMutations: {
    added: [added.getAttribute("title"), added.childNodes[0].nodeValue],
    addedProtected: [addedProtected.getAttribute("title"), addedProtected.childNodes[0].nodeValue],
    retyped: page.nodes.heading.nodeValue,
    retitled: page.nodes.field.getAttribute("title"),
    protectedTitle: page.nodes.protectedBox.getAttribute("title"),
    protectedText: page.nodes.userName.nodeValue,
  },
  german: germanDom.initial,
  germanObserver: germanDom.observer,
};

const adopt = async (kind, start, code) => {
  reloads = 0;
  const data = useStorage(kind, start);
  const page = await load();
  const returned = page.adoptLanguage(code);
  return { returned, reloads, stored: data.get("em_lang") ?? null };
};
result.adopt = {
  invalidCode: await adopt("normal", undefined, "fr"),
  noCode: await adopt("normal", undefined, undefined),
  sameLanguage: await adopt("normal", "en", "en"),
  germanIsDefault: await adopt("normal", undefined, "de"),
  switchToEnglish: await adopt("normal", undefined, "en"),
  switchToGerman: await adopt("normal", "en", "de"),
  lockedStorage: await adopt("locked", undefined, "en"),
  discardingStorage: await adopt("discarding", undefined, "en"),
};

console.log(JSON.stringify(result));
