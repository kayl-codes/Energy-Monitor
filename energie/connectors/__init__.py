# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Konnektoren: Anschlüsse für Messquellen (siehe base.py). Weitere Typen hier einbinden."""

from . import (  # noqa: F401  (melden sich per @register an)
    deye,
    esphome_vue,
    homeassistant,
    http_json,
    sma_em,
    sonnen,
)
from .base import CATEGORIES, TYPES, Connector, ConnectorError, register, type_infos
from .manager import MASK, ConnectorManager

__all__ = [
    "CATEGORIES",
    "MASK",
    "TYPES",
    "Connector",
    "ConnectorError",
    "ConnectorManager",
    "register",
    "type_infos",
]
