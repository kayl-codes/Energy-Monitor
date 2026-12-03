# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

### Added

- Logo, Icons und Banner; Favicon, Apple-Touch-Icon und Web-Manifest.
- Auto-Update: Prüfintervall wählbar (1× täglich bis jede Minute, Standard stündlich);
  nach Fehlern anfangs schon nach etwa 5 Minuten erneut.
- Projektunterlagen: CI, Pull-Request-Vorlage, Review-Checkliste, Roadmap, Backlog.

### Changed

- Sichtbarer Produktname ist „Energy Monitor“.

### Fixed

- Auto-Update: Das Update und der Rückfall lassen die Datenbank jetzt liegen, wo immer sie im
  Programmordner steht (Standard `energie.db` neben `app.py`, samt `-wal`, `-shm`, `*.db.*`,
  `backups/` und den in der Konfiguration eingestellten Pfaden). Bisher schützte es nur
  `data/`; ein Update verschob die Datenbank in `.update/backup/` und der Server startete
  leer. Gilt für Updates, die von dieser Fassung aus laufen: Wer von 0.9.1-rc1 aktualisiert,
  legt die Datenbank vorher nach `data/` (siehe README, Abschnitt Auto-Update). Der Schutz
  folgt auch Links im Programmordner und dem Sicherungsordner, wie er zum Zeitpunkt des Updates
  eingestellt ist. Liegt ein Datenpfad im Ordner `.update` oder in einem Ordner, den das
  Release selbst mitbringt (etwa `energie/`), meldet das Update einen Fehler, statt Daten zu
  verschieben oder den Programmordner zu mischen; der Pfad gehört außerhalb des Programms.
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
