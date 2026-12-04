# Backlog

Alle offenen Punkte stehen hier. Stand und Entscheidungen: [ROADMAP.md](ROADMAP.md).
Geprüft gegen den Code am 02.12.2026.

## Features

1. Datenbank (und Backups) mit dem Notfall-Token verschlüsseln, eigener Schritt. Vorher zu
   entscheiden: Die Python-Standardbibliothek hat kein AES (Fremdpaket oder SQLCipher), und der
   Server braucht den Schlüssel beim unbeaufsichtigten Start.
2. Zweisprachigkeit Deutsch/Englisch (Oberfläche, Hilfe, Servermeldungen). Gewünscht.
3. Vergleich zum Vorzeitraum in den Kacheln.
4. Grundlast und Standby-Verbraucher je Kreis.
5. „Als App aufs Handy“ vervollständigen: Das Web-Manifest ist da, die Installation bräuchte HTTPS
   und einen Service Worker. HTTPS würde auch die Anmeldung im Heimnetz verschlüsseln.
6. Optional: Shelly-Suche per mDNS, SMA-Wechselrichter direkt, „Zähler suchen“ beim SMA Energy
   Meter.
7. Optional, bisher nur besprochen: Lizenzschlüssel als signierte Lizenzdatei.

## Release und Betrieb

8. Erstes Release (0.9.1) als erster echter Test des Auto-Updates.
9. SonarCloud: Altbestand der ersten Fassung abbauen. Teil 1 (Backend und Tests) ist gemergt
   (PR #8); Stand 04.12.2026 auf `main`: 1 Bug, 3 Vulnerabilities, 27 Code Smells. Teil 2
   betrifft `app.py`, `server.py`, Store, Export, Notify, Updater, die statischen JS/CSS-Dateien
   und `test_updater.py`; er folgt, sobald PR #5 (i18n) gemergt ist, sonst gibt es Konflikte. Die
   automatische Analyse läuft, auch auf Pull Requests (Konfiguration in `.sonarcloud.properties`).
10. Die Logo- und Banner-SVGs unter `docs/brand/` enthalten Text in der Schrift „Inter“; in Pfade
    wandeln, damit sie ohne die Schrift gleich aussehen.
11. Dauerbetrieb auf einem eigenen Rechner (Mini-PC oder Linux-VM). Der Dienstbenutzer braucht
    Schreibrecht auf das Programmverzeichnis, sonst scheitert das Update.
12. Optional: `docs/brand/banner.png` als Social-Preview des Repos hochladen.

## Noch nie gegen echte Hardware oder Dienste geprüft

13. **Deye:** nur gegen nachgebaute Gegenstellen getestet. Beim ersten echten Anschluss `pv`,
    `battery`, `grid` und `soc` mit dem Display vergleichen (Faktoren und Vorzeichen).
14. **Auto-Update:** nur mit Attrappen getestet, noch kein echtes GitHub-Release eingespielt
    (siehe Punkt 8).
15. **mDNS-Selbstschutz:** Der Neustart bei echtem Ausfall ist nur per Test abgedeckt.
16. **Web-Manifest:** „Zum Startbildschirm“ auf einem echten Handy nicht geprüft.

## Kleinere Fehler

17. Backup: Ist der Text der Ausnahme leer (`str(exc)`), geht die Push-Meldung „Backup
    fehlgeschlagen“ ohne Grund hinaus. Dann den Ausnahmetyp oder einen festen Text einsetzen
    (`BackupManager.tick` in `energie/backup.py`).
