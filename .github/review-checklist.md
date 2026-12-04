# Review-Checkliste

Für Reviews (Menschen und Agenten). Nur melden, was im Diff verletzt wird.

## Update-Sicherheit

- Datenbank-Änderungen sind ergänzend; die vorherige Version kann die Datenbank weiter öffnen.
- Neue Laufzeit-Dateien oder -Ordner stehen in `KEEP` (`energie/updater.py`) oder liegen unter
  `data/`, sonst löscht das Update sie. Datenbank, Sicherungsordner und Konfiguration schützt
  `protected_names()` zusätzlich nach den eingestellten Pfaden; `KEEP_PATTERNS` deckt
  `*.db`, `*.sqlite` und `backups` ab. Achtung: Beides gilt auch für Dateien des Releases, eine
  Release-Datei mit so einem Namen würde nicht installiert.
- Neue Pflicht-Einstellungen haben einen Standardwert; alte `config.json` funktioniert weiter.
- Keine persönlichen Daten in Einträgen des Hauptordners ohne führenden Punkt: Sie werden samt
  allem darin ausgeliefert, auch versteckte Dateien in `docs/` oder `static/`. Draußen bleiben nur
  versteckte Einträge direkt im Hauptordner (`.claude/`, `.github/`), die Einträge aus `KEEP`
  (`data`, `config.json`, `__pycache__`, `venv`), die Treffer von `KEEP_PATTERNS` und die Namen
  der eingestellten Pfade aus `protected_names()`; das Update lässt sie unverändert, siehe
  `_managed()` in `energie/updater.py`.
- Anweisungen für Agenten (`CLAUDE.md`) liegen unter `.claude/`, nicht im Hauptordner: Sonst
  verteilt das Update sie auf jede Installation.

## Geheimnisse und Eingaben

- Tokens und Passwörter stehen in keiner API-Antwort, keinem Log und keiner Fehlermeldung.
  Freitext aus Anmeldefeldern (z. B. ein Name, in den jemand sein Passwort getippt hat) wird
  nur geloggt, wenn er zu einem bestehenden Konto gehört. Datenbankfehler gehen nur ins Log, die
  Antwort nennt keine Tabellen oder Spalten.
  Einzige Ausnahme: der Notfall-Token wird bei der Ersteinrichtung und bei seiner Erneuerung
  genau einmal in der Antwort ausgeliefert (er wird nur als Hash gespeichert, ein späteres
  Anzeigen ist nicht möglich).
- Zugangsdaten gehen nicht an Weiterleitungsziele auf anderen Hosts.
- API-Eingaben werden geprüft; Fehler kommen als `ValueError` (falscher Feldtyp: `TypeError`) mit
  lesbarem deutschem Text. Der HTTP-Handler macht daraus eine 400-Antwort. Fehler des Servers
  selbst (nicht der Anfrage) kommen als `ServerFault` und werden zu 500.
- Neue statische Dateitypen stehen in `CONTENT_TYPES`; kein Pfad-Ausbruch möglich.

## Netzwerk und Geräte

- Parser für Pakete und Antworten überstehen abgeschnittene und falsche Daten ohne Absturz.
- Jede Verbindung hat ein Zeitlimit; Hintergrund-Threads überleben Ausnahmen und loggen sie.
- Fehlende Werte werden als fehlend gezeigt, nicht still als 0 verrechnet.
- Neustart-Auslöser sind begrenzt (keine Endlosschleife).

## Code und Oberfläche

- Nur Standardbibliothek; lauffähig ab Python 3.10 unter Windows und Linux.
- Kein Build und keine externen Adressen im Frontend (offline, auch Schriften).
- Fehler erreichen die Oberfläche; hell und dunkel sowie Handybreite bleiben benutzbar.
- Neue Funktionen haben Tests, die das Ergebnis prüfen, nicht nur den Aufruf.
- Kognitive Komplexität höchstens 15, keine wiederholten String-Literale (SonarQube).
