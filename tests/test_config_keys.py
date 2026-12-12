# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Kanal-Schlüssel: eindeutig und nie wie Quellen oder Gruppen benannt."""

import json
import os
import tempfile
import unittest

from energie.config import check_channel_keys, default_channels, load_config


def channels(*keys):
    return [{"key": key, "name": key, "kind": "circuit"} for key in keys]


class ChannelKeyTest(unittest.TestCase):
    def test_default_channels_pass(self):
        check_channel_keys(default_channels())

    def test_duplicate_key_is_refused(self):
        with self.assertRaisesRegex(ValueError, "doppelt"):
            check_channel_keys(channels("kueche", "kueche"))

    def test_source_names_are_reserved(self):
        for key in ("pv", "grid_import", "house", "bat_charge"):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "reserviert"),
            ):
                check_channel_keys(channels(key))

    def test_group_shaped_keys_are_reserved(self):
        for key in ("g1", "g12"):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "reserviert"),
            ):
                check_channel_keys(channels(key))

    def test_superscript_digits_are_not_group_shaped(self):
        check_channel_keys(channels("g²"))  # nur ASCII-Ziffern zählen als Gruppe

    def test_load_config_refuses_a_bad_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"channels": channels("pv")}, fh)
            with self.assertRaises(ValueError):
                load_config(path, tmp)


if __name__ == "__main__":
    unittest.main()
