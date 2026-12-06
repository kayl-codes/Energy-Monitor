# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Einrichtung und Einstellungen teilen sich ein Popup: Die Tabs und ihre Zugänge festnageln."""

import os
import re
import unittest
from html.parser import HTMLParser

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
        if attrs.get("role") == "tabpanel":
            self.panels.add(attrs["id"])

    def handle_endtag(self, tag):
        if tag == "dialog":
            self.in_dialog = False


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

    def test_admin_marker_is_hidden_by_the_stylesheet(self):
        rule = 'body[data-role="user"] [data-admin] { display: none !important; }'
        # auskommentiert gilt die Regel nicht: Kommentare vor der Suche entfernen
        css = re.sub(r"/\*.*?\*/", "", read("style.css"), flags=re.DOTALL)
        self.assertIn(rule, css)

    def test_start_tab_of_plain_accounts_is_open_to_them(self):
        match = re.search(r'USER_FIRST_TAB = "(\w+)"', read("settings.js"))
        self.assertIsNotNone(match)
        name = match[1]
        self.assertIn((name, "settings"), self.page.tabs)
        self.assertNotIn(name, self.page.admin_tabs)
        self.assertIn(f"tab-{name}", self.page.panels)
        # open() muss den Startreiter selbst verwenden (nicht irgendwo in der Datei),
        # sonst landet ein Konto auf einem verborgenen Tab
        body = re.search(
            r'open\(scope = "settings"\) \{(.*?)\n  \}', read("settings.js"), re.DOTALL
        )
        self.assertIsNotNone(body)
        code = re.sub(r"//[^\n]*", "", body[1])  # auskommentiert zählt nicht
        self.assertIn("this.showTab(this.isAdmin ? first : USER_FIRST_TAB)", code)

    def test_script_scopes_match_the_page(self):
        script = read("settings.js")
        block = re.search(r"const SCOPES = \{(.*?)\n\};", script, re.DOTALL)
        self.assertIsNotNone(block)
        firsts = dict(
            re.findall(r"(\w+): \{ title: \"[^\"]+\", first: \"(\w+)\"", block[1])
        )
        self.assertEqual(set(firsts), set(EXPECTED))
        for scope, first in firsts.items():
            self.assertEqual(first, EXPECTED[scope][0], scope)


if __name__ == "__main__":
    unittest.main()
