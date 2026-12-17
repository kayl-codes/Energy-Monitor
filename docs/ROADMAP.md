# Stand und Entscheidungen

Stand: 02.12.2026, Version 0.9.0 (noch kein GitHub-Release).
Offene Punkte, auch noch ausstehende Prüfungen gegen echte Hardware: [BACKLOG.md](BACKLOG.md).

## Erledigt

- Oberfläche mit Tag/Monat/Jahr/Zeitraum, Verlauf, Gruppen, Alarme, Push, Berichte, CSV-Export,
  Datensicherung, Hilfe (Anleitung, Glossar, FAQ).
- Netz, PV, Batterie mit Energiefluss; Preise mit „gültig ab“-Tabellen (`price`, `price_export`).
- Konnektoren: SMA Energy Meter, sonnenBatterie, ESPHome-Vue, Home Assistant, HTTP/JSON, Deye
  (Solarman-Logger, Modbus TCP, Modbus RTU über TCP; Profile inkl. Hochvolt 3-phasig).
- mDNS-Name mit Selbstschutz und Warnung auf der Seite.
- Auto-Update aus GitHub-Releases mit Prüfintervall, Release-Candidate-Schalter und Rückfall.
- Logo, Icons, Banner (`static/assets/`, `docs/brand/`).
- Anmeldung mit Rollen Administrator/Benutzer, Notfall-Token und Passwort-Reset.

## Entscheidungen

- Ohne Home Assistant betreibbar; HA bleibt nur ein Konnektor unter anderen.
- Auslöser für Updates ist ein **Release/Tag**, nie ein Push auf `master`.
- Prüfintervall wählbar (1× täglich bis jede Minute), Standard jede Stunde.
- Vue-Hauptwandler: Position (Unterverteilung oder Netzanschluss) ist je Installation einstellbar.
- Produktname in der Oberfläche: „Energy Monitor“.
- Die Ersteinrichtung ist verpflichtend: ohne Admin-Konto keine Daten.
- Der Notfall-Token bleibt nach Gebrauch gültig (später Schlüssel für die DB-Verschlüsselung);
  ein neuer wird nur ausdrücklich erzeugt.
- Auto-Update soll künftig **Versionsordner** statt eines Dateitauschs nutzen (Starter plus
  `state.json`, Rückfall durch Zurückschalten, auch manuelles Downgrade). Beschlossen am
  12.12.2026, Umsetzung in mehreren Pull Requests; Entwurf in [VERSIONSORDNER.md](VERSIONSORDNER.md).
  Stand 17.12.2026: Updater umgebaut, offen ist die Versionsauswahl (Backlog 21).
