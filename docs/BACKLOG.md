# Backlog

Alle offenen Punkte stehen hier. Stand und Entscheidungen: [ROADMAP.md](ROADMAP.md).
Geprüft gegen den Code am 02.12.2026.

## Features

1. Datenbank (und Backups) mit dem Notfall-Token verschlüsseln, eigener Schritt. Vorher zu
   entscheiden: Die Python-Standardbibliothek hat kein AES (Fremdpaket oder SQLCipher), und der
   Server braucht den Schlüssel beim unbeaufsichtigten Start.
2. Vergleich zum Vorzeitraum in den Kacheln.
3. Grundlast und Standby-Verbraucher je Kreis.
4. „Als App aufs Handy“ vervollständigen: Das Web-Manifest ist da, die Installation bräuchte HTTPS
   und einen Service Worker. HTTPS würde auch die Anmeldung im Heimnetz verschlüsseln.
5. Optional: Shelly-Suche per mDNS, SMA-Wechselrichter direkt, „Zähler suchen“ beim SMA Energy
   Meter.
6. Optional, bisher nur besprochen: Lizenzschlüssel als signierte Lizenzdatei.
7. Zugriffssteuerung mit mehr Rollen (heute: Administrator und Benutzer):
   - Admin: Vollzugriff wie bisher.
   - Manager: Zugriff auf Teile der Konfiguration (Preise, Kreise, Gruppen).
   - User: kein Zugriff auf die Konfiguration.
   - GroupUser: wie User, aber gefiltert auf die zugewiesenen Gruppen und deren Kreise; alles
     andere ist ausgeblendet (auch in Summen, Verlauf, Alarmen und CSV-Export).

## Release und Betrieb

8. Erstes Release (0.9.1) als erster echter Test des Auto-Updates.
9. SonarCloud: Altbestand der ersten Fassung sichten und abbauen (Stand 02.12.2026 auf `main`:
   1 Bug, 6 Vulnerabilities, 71 Code Smells). Die automatische Analyse läuft, auch auf Pull
   Requests (Konfiguration in `.sonarcloud.properties`).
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
