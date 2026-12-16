import ast
import datetime as dt
import glob
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from unittest import mock

from energie import export, i18n, lang_en, reports
from energie.collector import Collector
from energie.config import load_config
from energie.connectors import ConnectorManager
from energie.connectors.base import TYPES
from energie.flows import clean_meters
from energie.lang_en import EN
from energie.notify import Notifier, digest
from energie.server import App, make_handler
from energie.sources import make_reader
from energie.store import Store

# Anfragen an 127.0.0.1 gehen nie über einen Proxy aus der Umgebung
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "static")
GERMAN = re.compile(
    r"[äöüÄÖÜß]|\b(der|die|das|und|nicht|kein|keine|ist|wird|bei|für|mit|oder|ein|eine|zu|"
    r"von|im|auf|wurde|gültig|fehlt|Fehler|bitte|mehr|nur|mindestens|höchstens|erwartet|"
    r"Wert|Eingang|Konto|Kreis|Gerät|Zugriff)\b"
)
LOG_CALLS = {"info", "warning", "error", "exception", "debug", "critical"}
# Deutsch bleibt: Muster, Beispielwerte und Namen aus der Voreinstellung (Nutzereingaben)
NOT_TEXT = {
    "^[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß ._-]{0,31}$",
    "kein-konto",
    "#03 Wäscheraum",
    "#04 Büro",
    "#07.1 Küche SD",
}


def backend_texts():
    """Alle Textkonstanten im Backend (ohne Logs, Docstrings, Teilstücke von f-Strings).

    Rückgabe: (alle Texte, Texte, die direkt an tr()/fmt() gehen) je mit Dateiname.
    """
    found, translated = {}, {}
    # run.py schreibt Gründe nach state.json, die die Oberfläche anzeigt
    sources = glob.glob(os.path.join(ROOT, "energie", "**", "*.py"), recursive=True)
    for path in sorted([*sources, os.path.join(ROOT, "run.py")]):
        if os.path.basename(path) == "lang_en.py":
            continue
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        name = os.path.relpath(path, ROOT)
        skip = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
                skip.add(id(body[0].value))  # Docstring
            is_log = (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LOG_CALLS
            )
            if is_log:
                skip.update(id(child) for child in ast.walk(node))
            if isinstance(node, ast.JoinedStr):
                skip.update(id(v) for v in node.values if isinstance(v, ast.Constant))
        for node in ast.walk(tree):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            elif isinstance(node, ast.JoinedStr):
                parts = (
                    v.value if isinstance(v, ast.Constant) else "{}"
                    for v in node.values
                )
                text = "".join(parts)
            else:
                continue
            found.setdefault(text, name)
            if is_translated_call(tree, node) or is_raised(tree, node):
                translated.setdefault(text, name)
    return found, translated


def is_translated_call(tree, node):
    """Steht der Text als erstes Argument von tr() oder fmt()?"""
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id in {"tr", "fmt"}
        and call.args
        and call.args[0] is node
        for call in ast.walk(tree)
    )


def is_raised(tree, node):
    """Steht der Text als erstes Argument eines `raise …Error(...)`? Das sieht der Nutzer."""
    return any(
        isinstance(call, ast.Raise)
        and isinstance(call.exc, ast.Call)
        and call.exc.args
        and call.exc.args[0] is node
        for call in ast.walk(tree)
    )


def german_texts():
    found, translated = backend_texts()
    texts = {
        t: p
        for t, p in found.items()
        if len(t) > 3
        and GERMAN.search(t)
        and t not in NOT_TEXT
        and p != os.path.join("energie", "i18n.py")  # Monats- und Wochentagsnamen
    }
    return texts | translated


class EnglishCase(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, "de")


class CatalogueTest(unittest.TestCase):
    def test_every_german_text_of_the_backend_has_an_english_one(self):
        missing = {t: p for t, p in german_texts().items() if t not in EN}
        self.assertEqual(missing, {})

    def test_placeholders_match_and_nothing_is_left_untranslated(self):
        for german, english in EN.items():
            self.assertEqual(german.count("{}"), english.count("{}"), german)
            self.assertTrue(english.strip(), german)

    def test_every_input_label_of_the_validators_has_an_english_one(self):
        # Die Bezeichnung eines Eingabefelds läuft in auth.py durch tr(): ohne Eintrag
        # mischt die Fehlermeldung "Einrichtungscode: Text erwartet" Deutsch und Englisch
        source = pathlib.Path("energie", "auth.py").read_text(encoding="utf-8")
        labels = set(
            re.findall(
                r'(?:_expect_text|normalize_token)\([^,()]+,\s*"([^"]+)"', source
            )
        )
        labels |= set(re.findall(r'label="([^"]+)"', source))
        self.assertIn("Einrichtungscode", labels)  # sonst prüft der Test nichts
        self.assertEqual([label for label in sorted(labels) if label not in EN], [])

    def test_no_english_text_is_just_the_german_one(self):
        # Wörter, die in beiden Sprachen gleich lauten; sonst fiele ein kopierter deutscher Text nie auf
        same_word = {"Alarm {}", "Name"}
        copied = [k for k, v in EN.items() if k == v and k not in same_word]
        self.assertEqual(copied, [])

    def test_catalogue_has_no_dead_entries(self):
        used = set(backend_texts()[0])
        dead = [k for k in EN if k not in used]
        self.assertEqual(dead, [], "Einträge ohne Verwendung im Code")


class TranslateTest(EnglishCase):
    def test_exact_and_pattern_texts(self):
        self.assertEqual(i18n.tr("Konto nicht gefunden"), "Account not found")
        self.assertEqual(
            i18n.tr("Zu viele Fehlversuche, bitte 3 min warten"),
            "Too many failed attempts, please wait 3 min",
        )
        self.assertEqual(i18n.tr("Wert 'x': Pfad fehlt"), "Value 'x': path is missing")

    def test_unknown_text_and_non_text_stay(self):
        self.assertEqual(i18n.tr("Etwas ganz anderes"), "Etwas ganz anderes")
        self.assertEqual(i18n.tr(5), 5)

    def test_german_is_untouched(self):
        i18n.set_language("de")
        self.assertEqual(i18n.tr("Konto nicht gefunden"), "Konto nicht gefunden")
        self.assertEqual(i18n.fmt("Kosten: {}", "1 €"), "Kosten: 1 €")

    def test_backup_folders_are_never_translated(self):
        # ein Ordnername, der zufällig einem Katalogtext gleicht, darf beim Speichern nicht wechseln
        folder = "Konto nicht gefunden"
        payload = {"dir": folder, "directory": folder, "default_directory": folder}
        self.assertEqual(i18n.translate(payload), payload)

    def test_language_is_read_once_per_response(self):
        # wechselt die Sprache mitten in der Übersetzung, bleibt die Antwort einsprachig
        class SwitchingList(list):
            def __iter__(self):
                for number, item in enumerate(super().__iter__()):
                    yield item
                    if number == 0:
                        i18n.set_language("de")  # ein anderer Aufruf stellt zurück

        shown = i18n.translate(
            SwitchingList(["Konto nicht gefunden", "Anmeldung erforderlich"])
        )
        self.assertEqual(shown, ["Account not found", "Login required"])

    def test_payload_translates_texts_but_not_user_fields(self):
        payload = {
            "error": "Konto nicht gefunden",
            "list": [{"label": "Gerät", "name": "Gerät", "key": "Batterie"}],
            "n": 3,
        }
        self.assertEqual(
            i18n.translate(payload),
            {
                "error": "Account not found",
                "list": [{"label": "Device", "name": "Gerät", "key": "Batterie"}],
                "n": 3,
            },
        )

    def test_connector_username_is_never_translated(self):
        # "Passwort" steht im Katalog: der Benutzername käme sonst auf Englisch zurück
        # und würde beim Speichern des Konnektors so abgelegt
        payload = {"config": {"username": "Passwort", "label": "Passwort"}}
        self.assertEqual(
            i18n.translate(payload),
            {"config": {"username": "Passwort", "label": "Password"}},
        )

    def test_meter_inputs_come_back_unchanged_in_english(self):
        # "Kreis" und "Passwort" stehen im Katalog: Die Eingänge der Netzzähler gehen über
        # die Einstellungsseite zurück in die Einstellung und dürfen nicht übersetzt werden
        self.assertIn("Kreis", EN)  # sonst prüft der Test nichts
        meters = clean_meters({"import": "Kreis", "export": "Passwort"})
        self.assertEqual(i18n.translate({"meters": meters}), {"meters": meters})

    def test_unknown_language_is_refused_and_falls_back(self):
        with self.assertRaisesRegex(ValueError, "language"):
            i18n.clean_language("fr")
        i18n.set_language("fr")
        self.assertEqual(i18n.language(), "de")


class OutputTest(EnglishCase):
    def test_report_titles_and_lines(self):
        day = dt.date(2026, 3, 4)  # Mittwoch
        self.assertEqual(
            reports.title("day", day, day), "Daily report Wed 4 March 2026"
        )
        self.assertEqual(reports.title("month", day, day), "Monthly report March 2026")
        self.assertEqual(
            reports.title("now", day, day, "12:30"),
            "Current status Wed 4 March 2026 12:30",
        )
        self.assertEqual(
            reports.title("week", dt.date(2026, 2, 23), day),
            "Weekly report 23 February–4 March 2026",
        )
        i18n.set_language("de")
        self.assertEqual(
            reports.title("week", dt.date(2026, 2, 23), day),
            "Wochenbericht 23.02.–04.03.2026",
        )
        i18n.set_language("en")
        self.assertEqual(reports.de(1234.5), "1,234.5")
        summary = {
            "energy": None,
            "totals": {"mains_kwh": 12.5, "mains_cost": 3.0},
            "groups": [],
            "channels": [],
        }
        self.assertEqual(
            reports.lines(summary),
            ["Consumption (sum of the main phases): 12.5 kWh", "Cost: 3.00 €"],
        )

    def test_csv_headers(self):
        summary = {
            "groups": [],
            "channels": [
                {
                    "key": "c1",
                    "kind": "circuit",
                    "name": "Küche",
                    "kwh": 1.0,
                    "cost": 0.3,
                }
            ],
            "energy": {
                "kwh": {"house": 2.0},
                "import_cost": 0.0,
                "export_revenue": 0.0,
                "net_cost": 0.6,
            },
        }
        options = {"parts": ["circuits", "energy"], "costs": True, "price": True}
        rows = export.summary_rows(summary, options)
        self.assertEqual(
            rows[0], ["Section", "Name", "kWh", "Cost (€)", "Price (€/kWh)"]
        )
        self.assertEqual(
            [r[:2] for r in rows[1:]],
            [["Circuit", "Küche"], ["Energy", "House consumption"]],
        )


class ServerCase(unittest.TestCase):
    """Server mit eigener Datenbank im Ordner `folder` auf einem freien Port."""

    def start(self, folder):
        cfg = load_config(os.path.join(folder, "none.json"), folder)
        store = Store(cfg["db_path"], cfg["channels"], cfg["default_price"])
        self.addCleanup(store._db.close)
        collector = Collector(
            store,
            make_reader(cfg),
            cfg["channels"],
            cfg["poll_seconds"],
            cfg["retention_days"],
            ConnectorManager(store),
        )
        app = App(store, collector, cfg)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, STATIC))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return app, server.server_address[1]

    def get(self, port, path):
        with OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=10) as resp:
            return json.loads(resp.read())


class SettingTest(ServerCase):
    """Die Sprache wird gespeichert, gilt nach einem Neustart und kommt vor der Anmeldung an."""

    def test_connector_inputs_come_back_unchanged_in_english(self):
        # Texte, die der Nutzer eingibt und die einem Katalogtext gleichen, bleiben beim
        # Lesen unverändert: Die Seite sendet sie beim Speichern zurück
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.save_connector(
            {
                "type": "http_json",
                "name": "Passwort",
                "enabled": False,
                "config": {
                    "url": "http://127.0.0.1:9/x",
                    "username": "Passwort",
                    "signals": [{"name": "p", "path": "apower", "factor": 1}],
                },
            }
        )
        app.save_system({"language": "en"})
        # die JSON-Antwort der Route läuft durch dieselbe Übersetzung (_send_json)
        item = i18n.translate(app.connector_list({}))["items"][0]
        self.assertEqual(item["name"], "Passwort")
        self.assertEqual(item["config"]["username"], "Passwort")

    def test_language_is_saved_and_restored(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, port = self.start(folder)
        self.assertEqual(self.get(port, "/api/auth")["language"], "de")
        result = app.save_system({"language": "en"})
        self.assertEqual(result["language"], "en")
        self.assertEqual(self.get(port, "/api/auth")["language"], "en")
        with self.assertRaises(ValueError):
            app.save_system({"language": "fr"})
        self.assertEqual(i18n.language(), "en")
        i18n.set_language("de")
        # eigener Schlüssel: eine ältere Version schreibt "system" ohne Sprache neu
        self.assertEqual(app.store.json_setting(i18n.SETTING_KEY, None), "en")
        self.assertNotIn("language", app.store.json_setting("system", {}))
        again, port2 = self.start(folder)  # neuer Start liest die Einstellung
        self.assertEqual(again.system_config({})["language"], "en")
        self.assertEqual(self.get(port2, "/api/auth")["language"], "en")
        self.assertEqual(i18n.tr("Konto nicht gefunden"), "Account not found")


# Texte, die auf Englisch genauso lauten (Namen, Einheiten, Beispiele) und darum nicht im Katalog stehen
SAME_IN_ENGLISH = {
    "Energy Monitor", "Energy", "Monitor", "Live", "Phase", "Max", "Push", "FAQ", "Export",
    "System", "Info", "ntfy", "Server", "Name", "Python", "Version", "Sprache / Language",
    "python app.py --reset-password NAME", "https://ntfy.sh/energie-…", "kayl-codes/Energy-Monitor",
    "-wal", "-shm", "kennung:wert", "Alarm: {}",
}  # fmt: skip


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def frontend_catalogue():
    """lang/en.js: eine Zeile je Eintrag, jede Zeile ist ein JSON-Paar."""
    pairs = {}
    for line in read("static", "lang", "en.js").splitlines():
        line = re.sub(
            r"\s*// NOSONAR.*$", "", line.strip()
        )  # Hinweis für Sonar am Zeilenende
        if line.startswith('"'):
            key, value = json.loads("{" + line.rstrip(",") + "}").popitem()
            pairs[key] = value
    return pairs


class PageTexts(HTMLParser):
    """Sichtbare Textknoten und Attribute einer HTML-Datei, Leerraum zusammengezogen."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texts = set()
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in {"script", "style"}
        for name, value in attrs:
            if name in {"title", "placeholder", "aria-label", "alt"} and value:
                self.texts.add(" ".join(value.split()))

    def handle_endtag(self, tag):
        self.skip -= tag in {"script", "style"}

    def handle_data(self, data):
        text = " ".join(data.split())
        if not self.skip and re.search(r"[A-Za-zÄÖÜäöü]{2}", text):
            self.texts.add(text)


T_CALL = re.compile(r"""\bt\(\s*(["'`])((?:\\.|(?!\1).)*?)\1""")
SCRIPT_LITERAL = re.compile(
    r'"((?:\\.|[^"\\\n])*)"|\'((?:\\.|[^\'\\\n])*)\'|`((?:\\.|[^`\\])*)`'
)
# Deutsch bleibt, weil es nie als Text der Seite erscheint: Konsolenmeldungen, Namen der
# Bundesländer (Nutzereingabe), Monatsnamen (util.js wählt sie je Sprache selbst)
NOT_SHOWN = {
    "Baden-Württemberg",
    "März",
    "Englischer Katalog nicht ladbar, die Oberfläche bleibt deutsch",
    "Sprache lässt sich in diesem Browser nicht merken",
    # Warnungen der Web-App in der Konsole; der Service Worker kennt den Katalog der Seite nicht
    "Web-App: Service Worker nicht angemeldet",
    "Web-App: Speicher nicht aufzählbar",
    "Web-App: Speicher nicht lesbar",
    "Web-App: halber Speicher nicht gelöscht",
    "Web-App: keine Update-Prüfung",
    "Web-App: neue Oberfläche nicht installiert",
    "Web-App: nicht gespeichert",
}


class FrontendCatalogueTest(unittest.TestCase):
    def test_every_text_of_the_page_has_an_english_one(self):
        page = PageTexts()
        page.feed(read("static", "index.html"))
        catalogue = frontend_catalogue()
        missing = sorted(
            t for t in page.texts if t not in catalogue and t not in SAME_IN_ENGLISH
        )
        self.assertEqual(missing, [])

    def test_every_t_call_has_an_english_text(self):
        catalogue = frontend_catalogue()
        missing = {}
        for path in sorted(glob.glob(os.path.join(STATIC, "*.js"))):
            for match in re.finditer(
                T_CALL,
                read("static", os.path.basename(path)),
            ):
                text = " ".join(match.group(2).replace("${", "{").split())
                text = re.sub(r"\{[^}]*\}", "{}", text)
                if text not in catalogue and text not in SAME_IN_ENGLISH:
                    missing[text] = os.path.basename(path)
        self.assertEqual(missing, {})

    def test_script_literal_scanner_finds_all_three_quote_styles(self):
        # der Scanner selbst: ohne diesen Test fiele ein kaputter Umbau nicht auf, solange
        # die Skripte keinen deutschen Text in Einfachquotes tragen
        source = "a = 'Das ist ein Fehler'; b = \"Das ist ein Hinweis\"; c = `Das ist ${x} Text`;"
        found = [
            next(group for group in match.groups() if group is not None)
            for match in SCRIPT_LITERAL.finditer(source)
        ]
        self.assertEqual(
            found, ["Das ist ein Fehler", "Das ist ein Hinweis", "Das ist ${x} Text"]
        )

    def test_every_german_literal_of_the_scripts_has_an_english_text(self):
        # Texte, die per setMsg/el/Ternary ins DOM gehen, trägt kein t() ein: der Beobachter
        # übersetzt sie nur, wenn der Katalog sie kennt
        catalogue = frontend_catalogue()
        missing = {}
        for path in sorted(glob.glob(os.path.join(STATIC, "*.js"))):
            source = re.sub(
                r"^\s*//.*$",
                "",
                read("static", os.path.basename(path)),
                flags=re.MULTILINE,
            )
            for match in SCRIPT_LITERAL.finditer(source):
                text = next(group for group in match.groups() if group is not None)
                text = re.sub(r"\$\{[^}]*\}", "{}", " ".join(text.split()))
                if (
                    len(text) > 3
                    and GERMAN.search(text)
                    and text not in catalogue
                    and text not in SAME_IN_ENGLISH
                    and text not in NOT_SHOWN
                ):
                    missing[text] = os.path.basename(path)
        self.assertEqual(missing, {})

    def test_no_english_text_is_just_the_german_one(self):
        copied = [
            k
            for k, v in frontend_catalogue().items()
            if k == v and k not in SAME_IN_ENGLISH
        ]
        self.assertEqual(copied, [])

    def test_placeholders_match_and_no_entry_is_empty(self):
        for german, english in frontend_catalogue().items():
            self.assertEqual(german.count("{}"), english.count("{}"), german)
            self.assertTrue(english.strip(), german)

    def test_attributes_the_css_shows_are_translated(self):
        # Texte, die das Stylesheet per attr() einblendet, stehen in einem Attribut
        shown = set(re.findall(r"attr\(([\w-]+)\)", read("static", "style.css")))
        listed = re.search(r"const ATTRIBUTES = \[(.*?)\]", read("static", "i18n.js"))
        translated = set(re.findall(r'"([\w-]+)"', listed.group(1)))
        self.assertTrue(shown)  # sonst fand das Muster nichts
        self.assertEqual(sorted(shown - translated), [])

    def test_every_holiday_name_has_an_english_text(self):
        # der Kalender übersetzt den Namen vor dem Zusammensetzen mit der Tageszahl
        source = read("static", "holidays.js")
        names = set(re.findall(r'add\([^;]*?, "([^"]+)"\)', source))  # bundesweite
        names |= set(re.findall(r'\[[A-Z0-9_]+, "([^"]+)"\]', source))  # je Bundesland
        self.assertGreater(len(names), 15)  # sonst fand das Muster nichts
        self.assertEqual(sorted(names - set(frontend_catalogue())), [])

    def test_english_help_has_the_same_structure(self):
        # Reihenfolge und Verschachtelung der Elemente, nicht nur ihre Anzahl: Die Reiter
        # zeigen sonst Abschnitte an der falschen Stelle
        german = help_outline(read("static", "help.html"))
        english = help_outline(read("static", "help.en.html"))
        self.assertGreater(len(german), 50)  # sonst fand der Parser nichts
        self.assertEqual(german, english)


class HelpOutline(HTMLParser):
    """Öffnende und schließende Tags in der Reihenfolge, mit id und data-Attributen."""

    def __init__(self):
        super().__init__()
        self.outline = []

    def handle_starttag(self, tag, attrs):
        marks = sorted(
            (name, value)
            for name, value in attrs
            if name == "id" or name.startswith("data-")
        )
        self.outline.append((tag, tuple(marks)))

    def handle_endtag(self, tag):
        self.outline.append(("/" + tag, ()))


def help_outline(source):
    parser = HelpOutline()
    parser.feed(source)
    return parser.outline


class TemplateTest(unittest.TestCase):
    def test_every_template_survives_a_round_trip(self):
        """Mit eingesetzten Werten muss die richtige Vorlage greifen, nicht eine allgemeinere."""
        self.addCleanup(i18n.set_language, "de")
        i18n.set_language("en")
        values = ("17", "x y", "3,5")
        for german, english in EN.items():
            if "{}" not in german:
                continue
            count = german.count("{}")
            args = [values[i % 3] for i in range(count)]
            self.assertEqual(
                i18n.tr(german.format(*args)), english.format(*args), german
            )

    def test_the_most_specific_template_wins(self):
        # Beide Vorlagen passen auf den Text; die längere (genauere) muss zuerst greifen.
        # Der echte Katalog hat kein solches Paar, ohne den Test bliebe die Reihenfolge ungeprüft.
        self.addCleanup(setattr, i18n, "_patterns", None)
        i18n._patterns = None
        catalogue = {"ab {}": "short {}", "ab {} cd {}": "long {} {}"}
        with mock.patch.object(lang_en, "EN", catalogue):
            self.assertEqual(i18n._tr("ab 1 cd 2", i18n.EN), "long 1 2")
            self.assertEqual(i18n._tr("ab 1", i18n.EN), "short 1")

    def test_user_text_with_a_catalogue_ending_stays(self):
        self.addCleanup(i18n.set_language, "de")
        i18n.set_language("en")
        payload = {"name": "Garage, Schwelle 5", "msg": "Konto nicht gefunden"}
        self.assertEqual(
            i18n.translate(payload),
            {"name": "Garage, Schwelle 5", "msg": "Account not found"},
        )


class UserFieldsTest(unittest.TestCase):
    """Felder, die der Nutzer ausfüllt, kommen unübersetzt zurück (sonst speichert die Seite Englisch)."""

    @staticmethod
    def fields(kind):
        """(Konnektor, Feld) aller Felder einer Art. Nicht geprüft: Passwörter (die API gibt sie nie
        zurück) und `signals` (ihre Unterfelder name, path, entity, unit stehen in USER_FIELDS)."""
        return [
            (name, field)
            for name, cls in TYPES.items()
            for field in cls.fields
            if field.get("kind") == kind
        ]

    def test_every_text_field_of_a_connector_is_a_user_field(self):
        # Eine Kennung, die einem Katalogtext gleicht, käme auf Englisch zurück und würde so
        # gespeichert. Neue Textfelder eines Konnektors gehören darum in i18n.USER_FIELDS.
        fields = self.fields("text")
        self.assertTrue(
            fields
        )  # sonst prüft der Test nichts (z. B. nach einer Umbenennung)
        missing = [
            f"{n}.{f['key']}" for n, f in fields if f["key"] not in i18n.USER_FIELDS
        ]
        self.assertEqual(missing, [])

    @staticmethod
    def choice_clashes(fields):
        """Auswahlwerte, die auf Englisch anders zurückkämen: Katalogtext oder gefüllte Vorlage."""
        return [
            f"{n}.{f['key']}={option['value']}"
            for n, f in fields
            for option in f["options"]
            if i18n._tr(option["value"], i18n.EN) != option["value"]
        ]

    def test_no_choice_value_of_a_connector_is_a_catalogue_text(self):
        # Auswahlfelder (select) stehen nicht in USER_FIELDS: Ihre Werte dürfen darum nie einem
        # Katalogtext gleichen, sonst käme ein anderer Wert zurück, als die Seite gesendet hat.
        # Das Backend übersetzt auch gefüllte Vorlagen, also nicht nur die Schlüssel vergleichen.
        fields = self.fields("select")
        self.assertTrue(fields)
        # eine leere Liste prüfte sonst nichts, eine fehlende bräche mit KeyError statt klarer Meldung
        # (z. B. nach einer Umbenennung von "options")
        empty = [f"{n}.{f['key']}" for n, f in fields if not f.get("options")]
        self.assertEqual(empty, [])
        self.assertEqual(self.choice_clashes(fields), [])

    def test_the_choice_check_sees_filled_templates_too(self):
        # Ohne diesen Fall bliebe unbemerkt, dass die Prüfung nur exakte Schlüssel erkennt.
        templates = [g for g, e in EN.items() if "{}" in g and e != g]
        self.assertTrue(templates)
        filled = max(templates, key=len).replace("{}", "17")
        self.assertNotIn(filled, EN)
        field = {"key": "mode", "options": [{"value": filled}, {"value": "auto"}]}
        self.assertEqual(
            self.choice_clashes([("demo", field)]), [f"demo.mode={filled}"]
        )


class PushTest(EnglishCase):
    def notifier(self):
        sent = []
        push = Notifier.__new__(Notifier)
        push.notify = lambda title, message, **kw: sent.append((title, message))
        push.config = lambda: {"clear": True, "replace": False}
        return push, sent

    def test_alarm_and_all_clear_in_english(self):
        push, sent = self.notifier()
        push.alarm("Küche", 2500, 2000)
        push.cleared("Küche", 2000, 2500, 90)
        self.assertEqual(
            sent,
            [
                ("Alarm Küche", "2,500 W, threshold 2,000 W"),
                ("All clear Küche", "Back below 2,000 W after 1 min, peak 2,500 W"),
            ],
        )

    def test_digest_plural_in_both_languages(self):
        queue = [{"ts": 0, "title": "t", "message": "m"}] * 5
        self.assertEqual(digest(queue[:1])[0], "1 message from quiet hours")
        self.assertEqual(digest(queue)[0], "5 messages from quiet hours")
        i18n.set_language("de")
        self.assertEqual(digest(queue[:1])[0], "1 Meldung aus der Ruhezeit")
        self.assertEqual(digest(queue)[0], "5 Meldungen aus der Ruhezeit")

    def test_german_push_text_is_unchanged(self):
        i18n.set_language("de")
        push, sent = self.notifier()
        push.alarm("Küche", 2500, 2000)
        self.assertEqual(sent, [("Alarm Küche", "2.500 W, Schwelle 2.000 W")])


class HttpErrorTest(ServerCase):
    def post(self, port, path, body):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with OPENER.open(request, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, json.loads(err.read())

    def test_errors_follow_the_language(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        _app, port = self.start(folder)
        status, body = self.post(port, "/api/auth/login", b"{kaputt")
        self.assertEqual((status, body["error"]), (400, "ungültiges JSON"))
        i18n.set_language("en")
        status, body = self.post(port, "/api/auth/login", b"{kaputt")
        self.assertEqual((status, body["error"]), (400, "invalid JSON"))

    def test_system_settings_are_saved_under_the_lock(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        seen = []
        save = app.store.set_json_settings

        written = []

        def spy(*args):
            seen.append(
                app._system_lock.locked()
            )  # das Schreiben von "system" und Sprache geschieht unter der Sperre
            written.append(set(args[0]))
            return save(*args)

        with mock.patch.object(app.store, "set_json_settings", spy):
            app.save_system({"language": "en"})
        self.assertEqual(
            seen, [True]
        )  # "system" und Sprache in einem Schritt unter der Sperre
        self.assertEqual(
            written, [{"system", i18n.SETTING_KEY}]
        )  # beide im selben Aufruf

        self.assertFalse(app._system_lock.locked())

    def test_an_older_version_rewriting_system_keeps_the_language(self):
        # eine Version vor der Sprachwahl schreibt "system" ohne Sprache neu (Rückfall)
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.save_system({"language": "en"})
        app.store.set_json_setting("system", {"hostname": "alt", "holiday_state": "BY"})
        self.assertEqual(app.store.json_setting(i18n.SETTING_KEY, None), "en")

    def test_a_failing_write_leaves_language_and_mdns_untouched(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.mdns = mock.Mock(hostname="alt", address=None)
        before = app.store.json_setting("system", {})
        with (
            mock.patch.object(
                app.store,
                "set_json_settings",
                side_effect=sqlite3.OperationalError("gesperrt"),
            ) as write,
            self.assertRaises(sqlite3.OperationalError),
        ):
            app.save_system({"hostname": "neu", "language": "en"})
        # ein Aufruf mit beiden Einstellungen; nichts wurde einzeln vorher geschrieben
        write.assert_called_once()
        self.assertEqual(set(write.call_args.args[0]), {"system", i18n.SETTING_KEY})
        self.assertEqual(app.store.json_setting("system", {}), before)
        self.assertIsNone(app.store.json_setting(i18n.SETTING_KEY, None))
        self.assertEqual(i18n.language(), "de")
        app.mdns.rename.assert_not_called()

    def test_settings_are_written_together_or_not_at_all(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        with self.assertRaises(TypeError):  # schon beim Umwandeln: nichts geschrieben
            app.store.set_json_settings({"erste": 1, "zweite": object()})
        self.assertIsNone(app.store.json_setting("erste", None))
        # erst beim Schreiben der zweiten Zeile: die erste wird zurückgenommen
        with self.assertRaises(sqlite3.Error):
            app.store.set_json_settings({"erste": 1, object(): 2})
        self.assertIsNone(app.store.json_setting("erste", None))
        app.store.set_json_settings({"erste": 1, "zweite": 2})
        self.assertEqual(
            (
                app.store.json_setting("erste", None),
                app.store.json_setting("zweite", None),
            ),
            (1, 2),
        )

    def test_a_stopped_responder_is_started_again_even_with_the_same_name(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.mdns = mock.Mock(hostname="gleich", address=None)  # Start war gescheitert
        app.save_system({"hostname": "gleich"})
        app.mdns.rename.assert_called_once_with("gleich")
        app.mdns.reset_mock()
        app.mdns.address = "192.0.2.1"  # läuft: kein unnötiger Neustart
        app.save_system({"hostname": "gleich"})
        app.mdns.rename.assert_not_called()

    def test_entity_ids_are_never_translated(self):
        self.addCleanup(i18n.set_language, "de")
        i18n.set_language("en")
        payload = {"sources": {"pv": {"entities": ["Kreis", "Batterie"]}}}
        self.assertEqual(i18n.translate(payload), payload)

    def test_a_failing_mdns_rename_keeps_the_saved_settings(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.mdns = mock.Mock(hostname="alt", address="192.0.2.1")
        app.mdns.rename.side_effect = OSError("kein Netz")
        with self.assertLogs("energie", "ERROR"):
            result = app.save_system({"hostname": "neu", "language": "en"})
        # gespeichert und gemeldet, der Responder läuft nur unter dem alten Namen weiter
        self.assertEqual((result["hostname"], result["language"]), ("neu", "en"))
        self.assertFalse(result["running"])
        self.assertEqual(i18n.language(), "en")
        self.assertFalse(app._system_lock.locked())

    def test_a_hostname_equal_to_a_catalogue_text_is_not_translated(self):
        self.addCleanup(i18n.set_language, "de")
        i18n.set_language("en")
        self.assertIn("Kreis", EN)  # sonst prüft der Test nichts
        self.assertEqual(i18n.translate({"hostname": "Kreis"}), {"hostname": "Kreis"})

    def test_a_second_save_waits_for_the_whole_first_one(self):
        # sonst können zwei Speichern den Namen in der Datenbank und im Responder vertauschen
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        in_rename, release = threading.Event(), threading.Event()
        renamed = []

        def slow_rename(name):
            renamed.append(name)
            app.mdns.hostname = name  # wie der echte Responder
            in_rename.set()
            release.wait(10)

        app.mdns = mock.Mock(hostname="alt", address=None)
        app.mdns.rename.side_effect = slow_rename
        first = threading.Thread(
            target=app.save_system, args=({"hostname": "a"},), daemon=True
        )
        second = threading.Thread(
            target=app.save_system, args=({"hostname": "b"},), daemon=True
        )
        # LIFO: erst freigeben, dann auf die Threads warten, dann den Ordner löschen
        self.addCleanup(first.join, 10)
        self.addCleanup(second.join, 10)
        self.addCleanup(release.set)
        attempting = threading.Event()
        held_on_attempt = []

        class Probe:
            """Sperre, die meldet, wann der zweite Thread sie anfordert."""

            def __init__(self, lock):
                self.lock = lock

            def __enter__(self):
                if threading.current_thread() is second:
                    # das erste Speichern hält die Sperre schon: das Warten ist erzwungen
                    held_on_attempt.append(self.lock.locked())
                    attempting.set()
                return self.lock.__enter__()

            def __exit__(self, *exc):
                return self.lock.__exit__(*exc)

            def locked(self):
                return self.lock.locked()

        app._system_lock = Probe(app._system_lock)
        first.start()
        self.assertTrue(in_rename.wait(10))
        second.start()
        # erst wenn der zweite Thread an der Sperre steht, sagt sein Warten etwas aus
        self.assertTrue(attempting.wait(10))
        self.assertEqual(held_on_attempt, [True])
        second.join(0.5)
        # das erste Speichern steckt im Umbenennen: das zweite hat nichts gespeichert
        self.assertTrue(second.is_alive())
        self.assertEqual(renamed, ["a"])
        self.assertEqual(app.store.json_setting("system", {})["hostname"], "a")
        release.set()
        first.join(10)
        second.join(10)
        self.assertEqual(renamed, ["a", "b"])
        self.assertEqual(app.store.json_setting("system", {})["hostname"], "b")
        self.assertFalse(app._system_lock.locked())

    def test_fields_missing_from_the_request_keep_their_stored_value(self):
        # Vertrag, auf den sich die Seite verlässt: sie sendet nur Geändertes
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.save_system({"hostname": "haus", "holiday_state": "BY", "language": "en"})
        app.save_system({"hostname": "keller"})
        config = app.save_system({})
        self.assertEqual(
            (config["hostname"], config["holiday_state"], config["language"]),
            ("keller", "BY", "en"),
        )

    def test_language_is_kept_when_the_request_has_none(self):
        self.addCleanup(i18n.set_language, "de")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        app, _port = self.start(folder)
        app.save_system({"language": "en"})
        self.assertEqual(app.save_system({"hostname": "neuer-name"})["language"], "en")
        with self.assertRaises(ValueError):
            app.save_system({"language": ["en"]})
        self.assertEqual(i18n.language(), "en")


class FrontendRuntimeTest(unittest.TestCase):
    """static/i18n.js im echten Node ausführen (ohne DOM und Pakete)."""

    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):  # dort ist ein Überspringen ein verstecktes Loch
                raise AssertionError("node fehlt in der CI")
            raise unittest.SkipTest("node fehlt (die CI führt den Test aus)")
        result = subprocess.run(
            [
                node,
                os.path.join(ROOT, "tests", "js", "i18n_page.mjs"),
                pathlib.Path(STATIC, "i18n.js").as_uri(),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        cls.page = json.loads(result.stdout)

    def settings_page(self):
        """Ergebnis des nachgebauten Einstellungsdialogs (tests/js/settings_page.mjs)."""
        result = subprocess.run(
            [
                shutil.which("node"),
                os.path.join(ROOT, "tests", "js", "settings_page.mjs"),
                pathlib.Path(STATIC, "settings.js").as_uri(),
                "86400",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_proxy_switch_sends_what_it_shows_and_needs_a_loaded_state(self):
        proxy = self.settings_page()["proxy"]
        self.assertTrue(proxy["lockedWhileLoading"])
        self.assertTrue(proxy["lockedAfterFailedLoad"])
        self.assertEqual(proxy["loaded"], [True, False])  # angehakt und bedienbar
        self.assertEqual(
            proxy["sent"],
            [{"trust_proxy": on} for on in (False, False, False, True, True)],
        )
        self.assertEqual(proxy["lockedDuring"], [True] * 5)
        self.assertEqual(proxy["messageDuring"], [""] * 5)  # keine alte Meldung
        self.assertEqual(proxy["loadError"], "kaputt")
        self.assertFalse(proxy["lockedWithoutBackup"])
        self.assertEqual(proxy["afterSave"], ["Gespeichert.", False])
        self.assertEqual(proxy["messageAfterReload"], "")
        self.assertEqual(proxy["reopenedWhileSaving"], [False, True])
        self.assertEqual(proxy["saveError"], "kaputt")
        self.assertFalse(proxy["afterOlderLoad"])
        self.assertEqual(proxy["afterLoadFromBeforeSave"], [True, False])
        self.assertTrue(proxy["lockedUntilNewest"])
        self.assertTrue(proxy["openAfterNewest"])
        self.assertTrue(proxy["keptAfterSystemSave"])
        self.assertEqual(proxy["afterFailure"], [True, False])  # wieder bedienbar
        self.assertFalse(proxy["followsServer"])
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('<fieldset id="proxy-fields" class="stack" disabled>', page)

    def test_system_settings_send_only_what_changed(self):
        # eine ältere Seite darf nicht überschreiben, was ein anderes Gerät gespeichert hat
        page = self.settings_page()
        self.assertEqual(page["overlap"], 1)  # zweimal abgesendet, einmal gesendet
        # während des Speicherns sind die Felder gesperrt, danach wieder frei
        self.assertEqual(page["lockedDuring"], [True, True, True])
        self.assertEqual(page["lockedAfter"], [False, False, False])
        self.assertEqual(page["lockedAfterFailure"], [False, False, False])
        self.assertEqual(
            page["afterFailure"], 2
        )  # nach einem Fehler geht der nächste raus
        self.assertEqual(
            page["system"],
            [
                {"language": "en"},  # nur die Sprache wurde gewählt
                {},  # danach nichts mehr geändert (der Server antwortet mit Deutsch)
                {"hostname": "neu", "holiday_state": "NW"},
                # frische Seite ohne Ausgangsstand: alle Felder des Formulars
                {"hostname": "alt", "holiday_state": "BY", "language": "de"},
            ],
        )

    def test_english_t_calls_translate_texts_and_fill_values(self):
        english = self.page["english"]
        self.assertEqual(english["language"], "en")
        self.assertEqual(english["plain"], "No newer version found.")
        self.assertEqual(
            english["values"], "Version 1.2.3 installed, server restarting …"
        )
        self.assertEqual(english["groupSuffix"], "Haus (group)")  # Name bleibt deutsch
        self.assertEqual(english["emptyValue"], "Delete account “”?")
        self.assertEqual(
            english["fullSentence"], "New version installed, server restarting …"
        )
        self.assertEqual(english["padded"], "\n  No newer version found.\t ")
        self.assertEqual(english["multiline"], "  No newer version found. ")
        self.assertEqual(english["blank"], ["", "   ", " 42 "])
        self.assertEqual(english["unknown"], "Gibt es nicht im Katalog")
        self.assertEqual(english["notText"], 42)

    def test_every_frontend_template_matches_like_the_backend_algorithm(self):
        """Dieselbe Vorlage, dieselben Werte: static/i18n.js und energie/i18n.py liefern dasselbe.

        Das Backend baut seine Muster in Python, die Seite in JS (Regex-Syntax, Reihenfolge,
        leere Werte). Weicht eine Seite ab, übersetzt sie eine Vorlage anders als die andere."""
        templates = self.page["templates"]
        self.assertTrue(templates)  # sonst prüft der Test nichts
        catalogue = {case["german"]: case["english"] for case in templates}
        self.addCleanup(setattr, i18n, "_patterns", None)
        i18n._patterns = None  # die Muster aus dem Katalog der Seite neu bauen
        with mock.patch.object(lang_en, "EN", catalogue):
            for template in templates:
                for case in template["cases"]:
                    expected = template["english"].format(*case["values"])
                    label = (template["german"], case["input"])
                    self.assertEqual(case["output"], expected, label)
                    self.assertEqual(i18n._tr(case["input"], i18n.EN), expected, label)

    def test_the_most_specific_frontend_template_wins(self):
        # Gegenstück zu test_the_most_specific_template_wins: auf den ersten Text passen beide
        self.assertEqual(self.page["precedence"], ["long 1 2", "short 1"])

    def test_templates_without_edge_placeholder_have_no_edge_whitespace(self):
        # static/i18n.js gleicht den Rohtext (mit Rand-Leerraum) nur gegen Vorlagen mit Platzhalter
        # am Anfang oder Ende ab. Das ist nur gleichwertig, solange keine andere Vorlage selbst
        # mit Leerraum beginnt oder endet.
        templates = [case["german"] for case in self.page["templates"]]
        self.assertTrue(templates)  # sonst prüft der Test nichts
        odd = [
            german
            for german in templates
            if not german.startswith("{}")
            and not german.endswith("{}")
            and german != german.strip()
        ]
        self.assertEqual(odd, [])

    def test_german_page_keeps_texts_but_fills_values(self):
        german = self.page["german"]
        self.assertEqual(german["language"], "de")
        self.assertEqual(german["plain"], "Keine neuere Version gefunden.")
        self.assertEqual(
            german["values"], "Version 1.2.3 installiert, Server startet neu …"
        )

    def test_english_page_translates_text_and_attributes_but_not_protected_parts(self):
        # echter Übersetzungspfad auf einem kleinen DOM: Textknoten, Attribute, Teilbäume
        known, english = "Keine neuere Version gefunden.", "No newer version found."
        dom = self.page["dom"]
        self.assertEqual(
            dom["english"],
            {
                "heading": english,
                "field": {
                    "title": english,
                    "placeholder": english,
                    "aria-label": english,
                    "data-label": english,
                    "class": known,  # kein übersetztes Attribut
                },
                "userName": known,  # translate="no": Nutzername bleibt, wie er vergeben wurde
                "nestedName": known,  # auch tiefer im geschützten Teilbaum
                "protectedTitle": known,  # Attribute des geschützten Elements ebenso
                "textarea": known,
                "script": known,
                "style": known,
                "after": english,  # hinter den übersprungenen Teilbäumen geht es weiter
                "last": known,  # geschützter Teilbaum ganz am Ende der Seite
            },
        )

    def test_observer_translates_later_changes_but_not_protected_ones(self):
        known, english = "Keine neuere Version gefunden.", "No newer version found."
        dom = self.page["dom"]
        self.assertEqual(
            dom["observes"],
            {
                "target": True,  # beobachtet wird die ganze Seite
                "subtree": True,
                "characterData": True,
                "attributeFilter": [
                    "title",
                    "placeholder",
                    "aria-label",
                    "alt",
                    "data-label",
                ],
            },
        )
        self.assertEqual(
            dom["afterMutations"],
            {
                "added": [english, english],  # später eingefügtes Element samt Attribut
                "addedProtected": [
                    known,
                    known,
                ],  # eingefügt mit translate="no": bleibt
                "retyped": english,  # geänderter Text
                "retitled": english,  # geändertes Attribut
                "protectedTitle": known,  # geschütztes Element: Attribut bleibt
                "protectedText": known,  # geschützter Text bleibt
            },
        )

    def test_german_page_is_left_alone_and_not_observed(self):
        known = "Keine neuere Version gefunden."
        german = self.page["dom"]["german"]
        self.assertEqual(sorted(set(self._texts(german))), [known])  # nichts übersetzt
        self.assertIsNone(self.page["dom"]["germanObserver"])

    @staticmethod
    def _texts(page):
        for value in page.values():
            yield from (value.values() if isinstance(value, dict) else [value])

    def test_page_reloads_only_when_the_new_language_was_really_saved(self):
        def case(returned, reloads, stored):
            return {"returned": returned, "reloads": reloads, "stored": stored}

        self.assertEqual(
            self.page["adopt"],
            {
                "invalidCode": case(False, 0, None),  # Antwort ohne gültige Sprache
                "noCode": case(False, 0, None),
                "sameLanguage": case(False, 0, "en"),
                "germanIsDefault": case(False, 0, None),
                "switchToEnglish": case(True, 1, "en"),
                "switchToGerman": case(True, 1, "de"),
                "lockedStorage": case(False, 0, None),  # sonst Neuladen ohne Ende
                "discardingStorage": case(False, 0, None),
            },
        )


class CsvNumberTest(EnglishCase):
    def test_csv_keeps_the_decimal_comma_for_excel(self):
        self.assertEqual(export.number(1234.5, "kwh"), "1234,500")
