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
  nach Fehlern anfangs schon nach etwa 5 Minuten erneut.
- Projektunterlagen: CI, Pull-Request-Vorlage, Review-Checkliste, Roadmap, Backlog.

### Changed

- Sichtbarer Produktname ist „Energy Monitor“.
- Alle Adressen unter `/api/` außer Anmeldung, Gesundheitscheck und Push-Empfang verlangen eine
  Anmeldung. Skripte, die bisher direkt abfragten, bekommen jetzt „401“.
- Anfragen, die der Browser von einer fremden Seite aus schickt, werden abgelehnt.
- Datensicherungen enthalten keine Sitzungen: nach dem Zurückspielen ist neu anzumelden.

### Fixed

- Auto-Update: Wird während einer Prüfung gespeichert, installiert sie nicht mehr mit den alten
  Einstellungen (letzte Abfrage direkt vor dem Dateitausch) und meldet deren Abruffehler nicht.
- Auto-Update: Ein gescheitertes Release sperrt seinen Tag nur für das Repo, aus dem es kam;
  nach einem Repo-Wechsel wird derselbe Tag im neuen Repo wieder versucht.
- Auto-Update: „Speichern“ überträgt nur geänderte Felder; ein länger offenes Formular setzt
  inzwischen gespeicherte Einstellungen nicht mehr zurück.

## [0.9.0] - 2026-12-02

Erste Fassung im Repo.

### Added

- Weboberfläche mit Zeiträumen, Verlauf, Gruppen, Kreisen, Preisen und Energiefluss.
- Konnektoren für SMA Energy Meter, sonnenBatterie, Emporia Vue (ESPHome), Home Assistant,
  HTTP/JSON und Deye (Solarman-Logger oder RS485-Gateway).
- Alarme, ntfy-Push, Berichte, CSV-Export, Datensicherung.
- Rechnername im Netz (mDNS) mit Selbstschutz und Warnung.
- Auto-Update aus GitHub-Releases mit Rückfall auf die vorherige Version.
