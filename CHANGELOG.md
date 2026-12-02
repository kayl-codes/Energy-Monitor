# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

### Added

- Anmeldung mit zwei Berechtigungsstufen (Administrator, Benutzer) und Kontenverwaltung unter
  Einstellungen → Konto. Beim ersten Aufruf nach dem Update wird das Admin-Konto angelegt.
- Notfall-Token (einmal bei der Ersteinrichtung angezeigt) zum Zurücksetzen eines Admin-Passworts,
  zusätzlich `python app.py --reset-password NAME` auf dem Server.
- `/api/health` für den Gesundheitscheck ohne Anmeldung.
- Logo, Icons und Banner; Favicon, Apple-Touch-Icon und Web-Manifest.
- Auto-Update: Prüfintervall wählbar (1× täglich bis jede Minute, Standard stündlich);
  nach Fehlern anfangs schon nach 5 Minuten erneut.
- Projektunterlagen: CI, Pull-Request-Vorlage, Review-Checkliste, Roadmap, Backlog.
- Zweisprachigkeit Deutsch/Englisch: Oberfläche, Hilfe, Meldungen des Servers, Push-Nachrichten,
  Berichte und CSV-Export. Die Sprache gilt für den ganzen Server und wird unter
  Einstellungen → System gewählt (Standard Deutsch). Texte stehen in `energie/lang_en.py` und
  `static/lang/en.js`, die englische Hilfe in `static/help.en.html`.

### Changed

- Sichtbarer Produktname ist „Energy Monitor“.
- Alle Adressen unter `/api/` außer Anmeldung, Gesundheitscheck und Push-Empfang verlangen eine
  Anmeldung. Skripte, die bisher direkt abfragten, bekommen jetzt „401“.
- Anfragen, die der Browser von einer fremden Seite aus schickt, werden abgelehnt.

## [0.9.0] - 2026-12-02

Erste Fassung im Repo.

### Added

- Weboberfläche mit Zeiträumen, Verlauf, Gruppen, Kreisen, Preisen und Energiefluss.
- Konnektoren für SMA Energy Meter, sonnenBatterie, Emporia Vue (ESPHome), Home Assistant,
  HTTP/JSON und Deye (Solarman-Logger oder RS485-Gateway).
- Alarme, ntfy-Push, Berichte, CSV-Export, Datensicherung.
- Rechnername im Netz (mDNS) mit Selbstschutz und Warnung.
- Auto-Update aus GitHub-Releases mit Rückfall auf die vorherige Version.
