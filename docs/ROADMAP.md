# Stand und offene Punkte

Stand: 02.12.2026, Version 0.9.0 (noch kein GitHub-Release).

## Erledigt

- Oberfläche mit Tag/Monat/Jahr/Zeitraum, Verlauf, Gruppen, Alarme, Push, Berichte, CSV-Export,
  Datensicherung, Hilfe (Anleitung, Glossar, FAQ).
- Netz, PV, Batterie mit Energiefluss; Preise mit „gültig ab“-Tabellen (`price`, `price_export`).
- Konnektoren: SMA Energy Meter, sonnenBatterie, ESPHome-Vue, Home Assistant, HTTP/JSON, Deye
  (Solarman-Logger, Modbus TCP, Modbus RTU über TCP; Profile inkl. Hochvolt 3-phasig).
- mDNS-Name mit Selbstschutz und Warnung auf der Seite.
- Auto-Update aus GitHub-Releases mit Prüfintervall, Release-Candidate-Schalter und Rückfall.
- Logo, Icons, Banner (`static/assets/`, `docs/brand/`).

## Noch nie gegen echte Hardware oder Dienste geprüft

- **Deye:** nur gegen nachgebaute Gegenstellen getestet. Beim ersten echten Anschluss `pv`,
  `battery`, `grid` und `soc` mit dem Display vergleichen (Faktoren und Vorzeichen).
- **Auto-Update:** nur mit Attrappen getestet, noch kein echtes GitHub-Release eingespielt.
- **mDNS-Selbstschutz:** der Neustart bei echtem Ausfall ist nur per Test abgedeckt.
- **Web-Manifest:** „Zum Startbildschirm“ auf einem echten Handy nicht geprüft.

## Offen

1. Erstes Release (0.9.1) als Probelauf des Auto-Updates.
2. Zweisprachigkeit Deutsch/Englisch (Oberfläche, Hilfe, Servermeldungen). Vom User gewünscht.
3. Passwortschutz für die Seite. Empfohlen als nächster Sicherheits-Schritt, bisher keine Anmeldung.
4. SonarQube/SonarCloud: Projekt prüfen bzw. anlegen (Konfiguration `.sonarcloud.properties`).
5. Optional: Shelly-Suche per mDNS, SMA-Wechselrichter direkt, „Als App aufs Handy“ ausbauen.
6. Linux-VM: Dienstbenutzer braucht Schreibrecht auf das Programmverzeichnis (für das Update).

## Entscheidungen

- Ohne Home Assistant betreibbar; HA bleibt nur ein Konnektor unter anderen.
- Auslöser für Updates ist ein **Release/Tag**, nie ein Push auf `main`.
- Prüfintervall wählbar (1× täglich bis jede Minute), Standard jede Stunde.
- Vue-Hauptwandler: Position (Unterverteilung oder Netzanschluss) ist je Installation einstellbar.
- Produktname in der Oberfläche: „Energy Monitor“.
