# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

### Added

- Logo, Icons und Banner; Favicon, Apple-Touch-Icon und Web-Manifest.
- Auto-Update: Prüfintervall wählbar (1× täglich bis jede Minute, Standard stündlich);
  nach Fehlern anfangs spätestens nach 5 Minuten erneut.
- Projektunterlagen: CI, Pull-Request-Vorlage, Review-Checkliste, Roadmap, Backlog.

### Changed

- Sichtbarer Produktname ist „Energy Monitor“.

## [0.9.0] - 2026-12-02

Erste Fassung im Repo.

### Added

- Weboberfläche mit Zeiträumen, Verlauf, Gruppen, Kreisen, Preisen und Energiefluss.
- Konnektoren für SMA Energy Meter, sonnenBatterie, Emporia Vue (ESPHome), Home Assistant,
  HTTP/JSON und Deye (Solarman-Logger oder RS485-Gateway).
- Alarme, ntfy-Push, Berichte, CSV-Export, Datensicherung.
- Rechnername im Netz (mDNS) mit Selbstschutz und Warnung.
- Auto-Update aus GitHub-Releases mit Rückfall auf die vorherige Version.
