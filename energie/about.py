# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Programminformationen für „Info“: Version, letzte Änderung, Autor, Lizenz."""

import os
import time

NAME = "Energy Monitor"
VERSION = "0.9.1-rc3"
AUTHOR = "kayl-codes"
LICENSE = "Alle Rechte vorbehalten (proprietär)"

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_SUFFIXES = (".py", ".js", ".css", ".html")
SKIP_DIRS = {"__pycache__", "vendor", "tests", "data", ".ruff_cache"}


def last_change():
    """Datum (JJJJ-MM-TT) der zuletzt geänderten Quelldatei (ohne Tests und Fremdcode)."""
    newest = 0.0
    for folder, dirs, files in os.walk(BASE_DIR):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(SOURCE_SUFFIXES):
                newest = max(newest, os.path.getmtime(os.path.join(folder, name)))
    return time.strftime("%Y-%m-%d", time.localtime(newest)) if newest else None


def about_info(extra=None):
    return {
        "name": NAME,
        "version": VERSION,
        "last_change": last_change(),
        "author": AUTHOR,
        "license": LICENSE,
        **(extra or {}),
    }
