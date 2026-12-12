# Energy Monitor

Lokale Web-App für Strommessung (Emporia Vue 3, Netz, PV, Batterie): Verbrauch und Kosten,
Gruppen, Alarme, Konnektoren, Auto-Update. Ziel ist der Betrieb **ohne Home Assistant**.
Backend nur Python-Standardbibliothek, Frontend ES-Module ohne Build. Privates Repo
`kayl-codes/Energy-Monitor`, proprietär (siehe `LICENSE`).

Offene Punkte: `docs/BACKLOG.md` (nur dort pflegen). Stand und Entscheidungen: `docs/ROADMAP.md`.
Änderungen: `CHANGELOG.md`. Bedienung und Betrieb: `README.md` und `static/help.html`.

## Befehle

```
python app.py                                   # Server starten
python -m unittest discover -s tests -t .       # alle Tests
ruff check . && ruff format .                   # Konfiguration in ruff.toml
node --check --input-type=module < static/<datei>.js   # jedes geänderte JS-Modul
```

## Live-Server und Testinstanz

- Port **8097** ist der Live-Server des Users. Er läuft aus einem eigenen Installationsordner
  (nicht aus diesem Repo, Pfad steht im Projekt-Memory). Nur der User startet ihn neu.
- Port **8098** ist die Testinstanz: eigene `config.json` im Scratchpad (`ENERGIE_CONFIG`),
  eigene Datenbank und Backup-Ordner, `source: sim`. Nach der Prüfung immer beenden.
- Die Testinstanz meldet sich sonst unter demselben mDNS-Namen: vorher die Einstellung
  `system.hostname` in ihrer Datenbank auf einen anderen Namen setzen.

## Aufbau

| Datei | Aufgabe |
|---|---|
| `run.py` | Starter: Fassung aus `releases/` laut `state.json`, Rückfall, Neustart (Code 75–79) |
| `app.py` | Start, Verdrahtung, Neustart, Rückfall-Wächter beim Start |
| `energie/server.py` | HTTP: JSON-API und statische Dateien (`CONTENT_TYPES`, ETag/304) |
| `energie/pwa.py`, `static/sw.js`, `static/pwa.js` | Web-App: Service Worker mit Dateiliste und Version aus den Dateiständen |
| `energie/auth.py`, `auth_http.py` | Konten, Sitzungen, Notfall-Token; Rechte je Adresse |
| `energie/i18n.py`, `lang_en.py` | Sprache, `tr()`/`fmt()`; englische Texte des Backends |
| `energie/collector.py` | liest zyklisch, integriert Leistung zu Wh, speichert |
| `energie/store.py` | SQLite: Zählerstände, Kanäle, Gruppen, Einstellungen |
| `energie/periods.py`, `analysis.py`, `flows.py` | Zeiträume, Auswertung, Netz/PV/Batterie |
| `energie/sources.py`, `units.py` | Messquellen (sim, ha, push), Einheitenfilter der Quellen |
| `energie/connectors/` | `base.py` + `manager.py`; Typen: deye, esphome_vue, homeassistant, http_json, sma_em, sonnen |
| `energie/alarms.py`, `notify.py`, `reports.py` | Schwellwerte, ntfy-Push, Berichte |
| `energie/backup.py`, `export.py`, `ha_import.py` | Datensicherung, CSV, Import aus HA |
| `energie/mdns.py` | `<name>.local` und Selbstschutz (Prüfung je Minute, max. 3 Neustarts) |
| `energie/updater.py` | Auto-Update aus GitHub-Releases mit Rückfall |
| `energie/about.py` | `VERSION`, Name, Autor |
| `static/` | Oberfläche; `main.js`, `settings.js` (Einstellungs-Popup), Chart.js lokal in `vendor/` |
| `static/i18n.js`, `lang/en.js`, `help.en.html` | Sprache der Oberfläche, englische Texte, englische Hilfe |

## Regeln

- Keine Fremdpakete im Backend, kein Build im Frontend, alles muss offline laufen.
- Mindestens **Python 3.10** (CI prüft 3.10 und 3.14 unter Linux, 3.14 unter Windows). Zielsysteme: Windows und Linux-VM (systemd).
- Oberfläche, Meldungen, Doku und Kommentare im Quelltext auf Deutsch; der deutsche Text ist der
  Schlüssel für Englisch. Jeder neue Text braucht seinen Eintrag in `energie/lang_en.py` (Backend)
  bzw. `static/lang/en.js` (Oberfläche), neue Hilfe auch in `static/help.en.html`; `tests/test_i18n.py`
  prüft das. Selbst gebaute Backend-Meldungen mit `fmt("…{}…", wert)`, nicht mit f-String. Texte
  außerhalb des DOM im Frontend mit `t()`.
  Quelldateien beginnen mit der Copyright-Zeile.
- PR-Titel, PR-Beschreibungen und GitHub-Release-Notes auf **Englisch**.
- Neuer Konnektor: Klasse mit `@register` in eigener Datei, Import in `connectors/__init__.py`,
  `unit(name)` liefern, Test gegen eine nachgebaute Gegenstelle. Ungetestete Hardware so benennen.
- Geheimnisse (Tokens, Passwörter) gibt die API nie zurück; leeres Feld behält den gespeicherten Wert.
  Ausnahme: der Notfall-Token genau einmal beim Erzeugen.
- Jede neue Adresse unter `/api/` ist ohne Zutun nur für Administratoren. Für Benutzer oder ohne
  Anmeldung nur nach Eintrag in den Listen in `energie/auth_http.py`.
- Datenbank-Änderungen nur ergänzend (`ADDED_COLUMNS` in `store.py`): Nach einem Rückfall des
  Updaters muss die **alte** Version die geänderte Datenbank weiter öffnen können.
- Neue Funktion: Test, `README.md`, `static/help.html` und `CHANGELOG.md` mitziehen.
- Keine persönlichen Daten (Namen, Heimnetz-Adressen, Pfade) ins Repo: Das Auto-Update verteilt
  jeden Eintrag im Hauptordner ohne führenden Punkt auf jede Installation, Ordner samt allem darin
  (auch versteckte Dateien in `docs/` oder `static/`). Draußen bleiben nur versteckte Einträge
  direkt im Hauptordner, die Einträge aus `KEEP` in `energie/updater.py` (`data`, `config.json`,
  `__pycache__`, `venv`, `releases`, `state.json`), die Treffer von `KEEP_PATTERNS` (Datenbanken, `backups`) und die Namen
  der eingestellten Pfade aus `protected_names()`: Die verteilt das Update nicht, es lässt die
  vorhandenen unverändert. Eine Release-Datei mit so einem Namen würde also nicht installiert.
  Darum liegt diese Datei unter `.claude/` und nicht im Hauptordner: Sie nennt Ports und
  Testaufbau des Entwicklers.

## Ablauf: Änderung und Release

1. Branch vom `master`, Pull Request (Vorlage in `.github/`), Prüfpunkte in `.github/review-checklist.md`.
2. Eintrag unter `[Unreleased]` in `CHANGELOG.md`.
3. Release: `VERSION` in `energie/about.py` erhöhen, GitHub-Release mit passendem Tag
   (`0.9.1` ↔ `v0.9.1`; Vorabversion als „Pre-release“). Passt beides nicht zusammen, lehnt der
   Updater das Release ab.
4. Installationen mit eingeschaltetem Auto-Update holen das Release selbst. Ein Release geht also
   ohne weiteren Schritt auf laufende Server: nur auf ausdrücklichen Wunsch anlegen.
5. Sourcery prüft in diesem privaten Repo neue Pull Requests nicht von selbst. Nach dem Öffnen eines
   PR mit Logik (Doku-PRs ausgenommen) deshalb gleich `@sourcery-ai review` als eigenen Kommentar
   posten, sofern noch keine Sourcery-Prüfung da ist (zählt als Auslöser 1 von 5). Danach gilt die
   Schleife der globalen Regeln.
