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
        self.assertIn(rule, code("style.css"))

    def test_start_tab_of_plain_accounts_is_open_to_them(self):
        match = re.search(r'USER_FIRST_TAB = "(\w+)"', code("settings.js"))
        self.assertIsNotNone(match)
        name = match[1]
        self.assertIn((name, "settings"), self.page.tabs)
        self.assertNotIn(name, self.page.admin_tabs)
        self.assertIn(f"tab-{name}", self.page.panels)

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
        tabs = page.tabs
        result = subprocess.run(
            [
                node,
                str(Path(__file__).resolve().parent / "js" / "settings_scopes.mjs"),
                (Path(STATIC) / "settings.js").as_uri(),
                json.dumps(tabs),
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
            ("user/settings", EXPECTED["settings"]),
        ):
            self.assertEqual(self.opened[key]["visibleTabs"], names, key)

    def test_admin_starts_on_the_first_tab_of_the_entry(self):
        for scope, names in EXPECTED.items():
            opened = self.opened[f"admin/{scope}"]
            self.assertEqual(opened["selected"], names[:1], scope)
            self.assertEqual(opened["visiblePanels"], [f"tab-{names[0]}"], scope)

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
        self.assertEqual(self.roles, {"admin": "admin", "user": "user"})

    def test_every_entry_opens_the_dialog(self):
        for key, opened in self.opened.items():
            self.assertTrue(opened["shown"], key)

    def test_dialog_title_names_the_entry(self):
        self.assertEqual(self.opened["admin/setup"]["title"], "Einrichtung")
        self.assertEqual(self.opened["admin/settings"]["title"], "Einstellungen")


if __name__ == "__main__":
    unittest.main()
