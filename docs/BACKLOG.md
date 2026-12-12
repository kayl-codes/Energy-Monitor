# Backlog

Alle offenen Punkte stehen hier. Stand und Entscheidungen: [ROADMAP.md](ROADMAP.md).
Geprüft gegen den Code am 02.12.2026.

## Features

1. Datenbank (und Backups) mit dem Notfall-Token verschlüsseln, eigener Schritt. Vorher zu
   entscheiden: Die Python-Standardbibliothek hat kein AES (Fremdpaket oder SQLCipher), und der
   Server braucht den Schlüssel beim unbeaufsichtigten Start.
2. Vergleich zum Vorzeitraum in den Kacheln.
3. Grundlast und Standby-Verbraucher je Kreis.
4. HTTPS direkt im Server, ohne Tailscale: verschlüsselte die Anmeldung auch im Heimnetz und machte
   die Web-App ohne `tailscale serve` installierbar. Offen ist das Zertifikat (ein selbst
   signiertes muss jedes Gerät einzeln als vertrauenswürdig eintragen).
5. Optional: Shelly-Suche per mDNS, SMA-Wechselrichter direkt, „Zähler suchen“ beim SMA Energy
   Meter.
6. Optional, bisher nur besprochen: Lizenzschlüssel als signierte Lizenzdatei.
7. Zugriffssteuerung mit mehr Rollen (heute: Administrator und Benutzer):
   - Admin: Vollzugriff wie bisher.
   - Manager: Zugriff auf Teile der Konfiguration (Preise, Kreise, Gruppen).
   - User: kein Zugriff auf die Konfiguration.
   - GroupUser: wie User, aber gefiltert auf die zugewiesenen Gruppen und deren Kreise; alles
     andere ist ausgeblendet (auch in Summen, Verlauf, Alarmen und CSV-Export).
8. HTTPS mit selbst signiertem Zertifikat (Voraussetzung für die Web-App ohne `tailscale serve`, Punkt 4):
   - Der Server erzeugt das Zertifikat selbst und liefert die Seite auf Port 443 damit aus.
   - Port 80 leitet auf 443 um, damit ein http-Aufruf auf der https-Seite landet.
   - Vorher zu entscheiden: Die Python-Standardbibliothek kann kein Zertifikat erzeugen (nur
     laden). Nötig wäre das Programm `openssl` auf dem Rechner oder ein Fremdpaket
     (`cryptography`). Außerdem brauchen Port 80 und 443 unter Linux eine Freigabe für den
     Dienstbenutzer, und Browser und Handy warnen bei selbst signierten Zertifikaten, bis man
     sie einmal bestätigt oder installiert.

## Release und Betrieb

9. Erstes stabiles Release (0.9.1).
10. SonarCloud: Altbestand der ersten Fassung abbauen. Teil 1 (Backend und Tests) ist gemergt
   (PR #8); Stand 04.12.2026 auf `main`: 1 Bug, 3 Vulnerabilities, 27 Code Smells. Teil 2
   betrifft `app.py`, `server.py`, Store, Export, Notify, Updater, die statischen JS/CSS-Dateien
   und `test_updater.py`. PR #5 (i18n) ist seit 05.12.2026 gemergt; die Konfliktgefahr, die Teil 2
   bis dahin zurückhielt, ist damit weg, er kann beginnen (die Zahlen oben stammen von vor dem
   Merge und sind neu zu messen). Die automatische Analyse läuft, auch auf Pull Requests
   (Konfiguration in `.sonarcloud.properties`).
11. Die Logo- und Banner-SVGs unter `docs/brand/` enthalten Text in der Schrift „Inter“; in Pfade
    wandeln, damit sie ohne die Schrift gleich aussehen.
12. Dauerbetrieb auf einem eigenen Rechner (Mini-PC oder Linux-VM). Der Dienstbenutzer braucht
    Schreibrecht auf das Programmverzeichnis, sonst scheitert das Update.
13. Optional: `docs/brand/banner.png` als Social-Preview des Repos hochladen.

## Noch nie gegen echte Hardware oder Dienste geprüft

14. **Deye:** nur gegen nachgebaute Gegenstellen getestet. Beim ersten echten Anschluss `pv`,
    `battery`, `grid` und `soc` mit dem Display vergleichen (Faktoren und Vorzeichen).
15. **Auto-Update unter echten Bedingungen:** Das erste Update aus einem echten GitHub-Release
    (0.9.1-rc1 → rc2, Linux-VM, 05.12.2026) scheiterte am Dateitausch. Der überarbeitete Tausch
    lief am 09.12.2026 auf der Linux-VM unter echten Rechten (Python 3.13, nachgebaute Pakete in
    einem eigenen Testordner, vier Fälle: Update samt Rückfall, Ordner von root im Programm, fremder
    Ordner von root im Programmordner, Ordner von root im alten Backup); alle bestanden. Offen ist
    ein Update mit ihm aus einem echten Release. Den Wechsel von rc2 auf die nächste Fassung führt
    noch der alte Updater aus.
16. **mDNS-Selbstschutz:** Der Neustart bei echtem Ausfall ist nur per Test abgedeckt.
17. **Web-App:** „Zum Home-Bildschirm“, Service Worker und Anmeldung über `tailscale serve` auf
    einem echten iPhone nicht geprüft (nur Edge am PC über `localhost`). Dabei prüfen, ob
    `tailscale serve` `Host` oder `X-Forwarded-Host` mitgibt (sonst lehnt der Server Eingaben ab)
    und `X-Forwarded-Proto: https` (sonst bekommt das Sitzungs-Cookie kein `Secure`).

## Kleinere Fehler

18. Backup: Ist der Text der Ausnahme leer (`str(exc)`), geht die Push-Meldung „Backup
    fehlgeschlagen“ ohne Grund hinaus. Dann den Ausnahmetyp oder einen festen Text einsetzen
    (`BackupManager.tick` in `energie/backup.py`).
19. **Auto-Update: Abbruch mitten im Dateitausch** (Stromausfall, Prozess beendet): Der Tausch
    ist wiederholbar und `.update/swap.json` hält den Stand, aber `app.py` liegt dann womöglich
    schon im Backup, und beim Start läuft kein Code, der es zurückholt. Ideen: `app.py` als
    letzten Eintrag aus dem Programmordner nehmen und als ersten zurückbringen, oder ein
    kleiner Starter, der vor dem Import einen unfertigen Tausch zurückspielt. Zuerst prüfen,
    ob der Aufwand für den Fall gerechtfertigt ist. Gleiche Klasse: Absturz zwischen dem
    Vermerk „done“ in `swap.json` und dem Schreiben der Update-Marke. Beim Start fällt das nicht
    auf, die neue Fassung läuft ohne Rückfallschutz; erst das nächste Update erkennt den Tausch
    als unterbrochen und spielt ihn zurück. Auch hier hilft erst das nächste Update, wenn sich der
    Stand „restoring“ nicht schreiben lässt und der Rückweg zugleich scheitert (die Warnung auf
    der Seite zeigt das unvollständige Programm). Ebenso: Bleibt `energie/` nach einem
    gescheiterten Rückweg im Backup und der Rechner startet vor dem nächsten Versuch neu, kann
    `app.py` es nicht importieren; die Dateien sind dann von Hand zurückzukopieren.
    Erledigt sich mit Punkt 21 (Versionsordner statt Dateitausch).
20. Service Worker: `tests/test_sw.py` führt `static/sw.js` unter Node mit nachgebauten
    Browser-Schnittstellen aus (Install, Aktivierung, Cache-Fehler); ohne `node` wird übersprungen,
    die CI richtet Node 24 ein. Nicht abgedeckt: `static/pwa.js` (Neuladen nach `controllerchange`,
    Prüfung beim Zurückholen) und das Verhalten in einem echten Browser.

## Größerer Umbau

21. **Auto-Update mit Versionsordnern statt Dateitausch:** Jede Fassung liegt in
    `releases/<version>/`, ein stabiler Starter (`app.py` im Hauptordner) startet die in
    `state.json` genannte; ein Update legt die neue Fassung fertig daneben und schaltet erst dann
    um (atomar per `os.replace`, kein Link, keine Administratorrechte unter Windows). Der Rückfall
    ist das Zurückschalten und liegt im Starter, nicht in der möglicherweise defekten Fassung.
    Löst Punkt 19 und die Klasse hinter EM-058, 061, 066 und 067; `swap`, `restore` und die
    Schutzlisten für Datenpfade entfallen. Dazu eine Versionsauswahl in den Einstellungen
    (auch Downgrade). Entwurf, offene Fragen und Aufteilung in Pull Requests:
    [VERSIONSORDNER.md](VERSIONSORDNER.md).
