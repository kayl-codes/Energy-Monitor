# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Einrichtung und Einstellungen teilen sich ein Popup: Die Tabs und ihre Zugänge festnageln."""

import json
import os
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

STATIC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)
# Feste Aufteilung: Einrichtung betrifft die Auswertung, Einstellungen die Technik.
EXPECTED = {
    "setup": ["groups", "channels", "prices"],
    "settings": [
        "connectors",
        "sources",
        "alarm",
        "push",
        "export",
        "system",
        "about",
        "account",
    ],
}


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


def code(name):
    """Quelltext ohne Kommentare (/* */ und //): Auskommentiertes gilt nicht."""
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", read(name), flags=re.DOTALL)


class SettingsPage(HTMLParser):
    """Tabs, Panels und Knöpfe des Einstellungs-Dialogs."""

    def __init__(self):
        super().__init__()
        self.in_dialog = False
        self.tabs = []  # (name, scope) in Reihenfolge
        self.panels = set()
        self.ids = set()
        self.visible_buttons = set()  # ids echter <button>-Elemente ohne hidden
        self.admin_ids = set()  # Knöpfe mit data-admin
        self.admin_tabs = set()
        self.tab_roles = {}  # Tab → (nur Administrator?, auch Manager?)
        self.feed(read("index.html"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
            if tag == "button" and "hidden" not in attrs:
                self.visible_buttons.add(attrs["id"])
            if "data-admin" in attrs:
                self.admin_ids.add(attrs["id"])
        if tag == "dialog":
            self.in_dialog = attrs.get("id") == "settings"
        if not self.in_dialog:
            return
        if attrs.get("role") == "tab":
            self.tabs.append((attrs["data-tab"], attrs.get("data-scope")))
            if "data-admin" in attrs:
                self.admin_tabs.add(attrs["data-tab"])
            self.tab_roles[attrs["data-tab"]] = (
                "data-admin" in attrs,
                "data-manager" in attrs,
            )
        if attrs.get("role") == "tabpanel":
            self.panels.add(attrs["id"])

    def handle_endtag(self, tag):
        if tag == "dialog":
            self.in_dialog = False

    def node_tabs(self):
        """Tabs für den Test im Node-Harness: (Name, Einstieg, nur Admin, auch Manager)."""
        return [[n, s, *self.tab_roles[n]] for n, s in self.tabs]


class SettingsScopesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = SettingsPage()

    def test_every_tab_belongs_to_exactly_one_scope(self):
        for name, scope in self.page.tabs:
            self.assertIn(scope, EXPECTED, f"Tab {name} ohne gültigen data-scope")
        for scope, names in EXPECTED.items():
            self.assertEqual([n for n, s in self.page.tabs if s == scope], names, scope)

    def test_every_tab_has_a_panel(self):
        for name, _ in self.page.tabs:
            self.assertIn(f"tab-{name}", self.page.panels)

    def test_entry_buttons_exist(self):
        self.assertLessEqual({"open-setup", "open-settings"}, self.page.visible_buttons)

    def test_accounts_without_admin_rights_see_no_setup(self):
        self.assertIn("open-setup", self.page.admin_ids)
        self.assertNotIn("open-settings", self.page.admin_ids)
        setup = EXPECTED["setup"]
        self.assertLessEqual(set(setup), self.page.admin_tabs)
        open_to_all = {
            n
            for n, s in self.page.tabs
            if s == "settings" and n not in self.page.admin_tabs
        }
        self.assertEqual(open_to_all, {"export", "about", "account"})

    def test_manager_tabs_are_marked_for_managers_too(self):
        # Manager: Einrichtung, Alarme und Push; nicht Konnektoren, Quellen, System
        manager = {n for n, (_admin, mgr) in self.page.tab_roles.items() if mgr}
        self.assertEqual(manager, {"groups", "channels", "prices", "alarm", "push"})
        self.assertIn("open-setup", self.page.admin_ids)

    def test_admin_marker_is_hidden_by_the_stylesheet(self):
        # Benutzer sehen keine Admin- oder Manager-Bedienelemente, Manager keine Admin-Ausnahmen
        rules = (
            'body[data-role="user"] [data-admin], body[data-role="user"] [data-manager] { display: none !important; }',
            'body[data-role="manager"] [data-admin]:not([data-manager]) { display: none !important; }',
        )
        for rule in rules:
            self.assertIn(rule, code("style.css"))

    def test_first_tab_is_chosen_by_role_not_by_a_fixed_name(self):
        script = read("settings.js")
        self.assertNotIn("USER_FIRST_TAB", script)
        self.assertIn("tab.dataset", script)

    def test_script_scopes_have_titles_only(self):
        script = read("settings.js")
        block = re.search(r"const SCOPES = \{(.*?)\n\};", script, re.DOTALL)
        self.assertIsNotNone(block)
        scopes = re.findall(r"(\w+): \{ title: \"[^\"]+\" \}", block[1])
        self.assertEqual(set(scopes), set(EXPECTED))


class OpenedDialogTest(unittest.TestCase):
    """Führt das echte Settings.open() in Node aus (tests/js/settings_scopes.mjs)."""

    @classmethod
    def setUpClass(cls):
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):  # dort ist ein Überspringen ein verstecktes Loch
                raise AssertionError("node fehlt in der CI")
            raise unittest.SkipTest("node fehlt (die CI führt den Test aus)")
        page = SettingsPage()
        result = subprocess.run(
            [
                node,
                str(Path(__file__).resolve().parent / "js" / "settings_scopes.mjs"),
                (Path(STATIC) / "settings.js").as_uri(),
                json.dumps(page.node_tabs()),
                json.dumps(sorted(page.ids)),
                (Path(STATIC) / "auth.js").as_uri(),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)
        cls.opened = output["report"]
        cls.roles = output["roles"]

    def test_each_entry_shows_only_its_own_tabs(self):
        # open() filtert nach Einstieg, nicht nach Rolle: Admin-Tabs verbirgt für Konten das CSS
        for key, names in (
            ("admin/setup", EXPECTED["setup"]),
            ("admin/settings", EXPECTED["settings"]),
            ("manager/setup", EXPECTED["setup"]),
            ("manager/settings", EXPECTED["settings"]),
            ("user/settings", EXPECTED["settings"]),
        ):
            self.assertEqual(self.opened[key]["visibleTabs"], names, key)

    def test_admin_starts_on_the_first_tab_of_the_entry(self):
        for scope, names in EXPECTED.items():
            opened = self.opened[f"admin/{scope}"]
            self.assertEqual(opened["selected"], names[:1], scope)
            self.assertEqual(opened["visiblePanels"], [f"tab-{names[0]}"], scope)

    def test_manager_starts_on_the_first_tab_he_may_see(self):
        # Einrichtung: Gruppen; Einstellungen: Konnektoren sind ihm verwehrt, also Alarme
        self.assertEqual(self.opened["manager/setup"]["selected"], ["groups"])
        opened = self.opened["manager/settings"]
        self.assertEqual(opened["selected"], ["alarm"])
        self.assertEqual(opened["visiblePanels"], ["tab-alarm"])

    def test_plain_account_starts_on_a_visible_tab_open_to_it(self):
        # ein Konto ohne Admin-Rechte erreicht nur „Einstellungen“ (Knopf der Einrichtung verborgen)
        self.assertNotIn("user/setup", self.opened)
        opened = self.opened["user/settings"]
        self.assertEqual(opened["selected"], ["export"])
        self.assertEqual(opened["visiblePanels"], ["tab-export"])
        self.assertLessEqual(set(opened["selected"]), set(opened["visibleTabs"]))
        self.assertNotIn("export", SettingsPage().admin_tabs)

    def test_login_puts_the_role_on_the_body_for_the_stylesheet(self):
        # body[data-role="user"] [data-admin] verbirgt die Einrichtung nur mit dieser Rolle
        self.assertEqual(
            self.roles, {"admin": "admin", "manager": "manager", "user": "user"}
        )

    def test_every_entry_opens_the_dialog(self):
        for key, opened in self.opened.items():
            self.assertTrue(opened["shown"], key)

    def test_dialog_title_names_the_entry(self):
        self.assertEqual(self.opened["admin/setup"]["title"], "Einrichtung")
        self.assertEqual(self.opened["admin/settings"]["title"], "Einstellungen")


if __name__ == "__main__":
    unittest.main()
