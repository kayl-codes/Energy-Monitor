# Entwurf: Versionsordner statt Dateitausch

Stand: 12.12.2026. Entwurf, noch nicht umgesetzt. Der offene Punkt steht in
[BACKLOG.md](BACKLOG.md) (Punkt 21), die Entscheidung in [ROADMAP.md](ROADMAP.md).

## Ziel

Ein Update soll die laufende Installation nie anfassen. Heute tauscht `energie/updater.py` die
Programmdateien im Programmordner gegen die des Releases und hält dafür ein Backup, einen Plan
(`swap.json`), eine Marke und einen Rückweg (`restore()`). Das ist mit über 2000 Zeilen der größte
Teil des Updaters, und seine Fehlerfälle (Backlog 19, EM-058, EM-061, EM-066, EM-067) haben alle
dieselbe Ursache: Zwischen „alte Dateien weg“ und „neue Dateien und Marke da“ gibt es einen
Zustand, aus dem ein Abbruch nicht sauber herausfindet.

Neu: Jede Fassung liegt vollständig in einem eigenen Ordner. Ein Update legt einen neuen Ordner an
und schaltet erst um, wenn er fertig und geprüft ist. Der Rückfall ist das Zurückschalten.

## Ordnerstruktur

```
<Installation>/              z. B. /opt/energie-web
  app.py                     Starter (stabil, nur Standardbibliothek, wird nie getauscht)
  state.json                 Zeiger: aktive Fassung, vorherige, Bewährungsstand
  releases/
    0.9.1/                   komplette Fassung: app.py, energie/, static/, ...
    0.9.2/
  data/  config.json  *.db  backups/  venv/     Daten, gehören keiner Fassung
  .update/                   Download und Zwischenordner
```

- Der **Starter** ist die `app.py` im Hauptordner. Damit bleiben `energie.service`
  (`ExecStart=... /opt/energie-web/app.py`), die Aufrufe `python app.py --reset-password NAME`
  und eigene Startskripte unverändert. Die eigentliche Anwendung liegt als `app.py` in jedem
  Versionsordner.
- Die **Daten** bleiben im Hauptordner. Die Anwendung bekommt ihn vom Starter als `ENERGIE_HOME`
  und löst `config.json`, `energie.db` und `backups/` dagegen auf statt gegen den eigenen Ordner.
  Ohne `ENERGIE_HOME` (Start direkt aus einem Checkout) gilt wie heute der Ordner von `app.py`.
- Es gibt **keinen Link**. Der Zeiger ist die Datei `state.json`, geschrieben mit
  Temp-Datei, `fsync` und `os.replace`: atomar unter Windows und Linux, ohne Administratorrechte.

## `state.json`

```json
{
  "current": "0.9.2",
  "previous": "0.9.1",
  "pending": {"attempts": 0},
  "failed": {"0.9.3": "Neue Version startete nicht stabil"}
}
```

`current` und `pending` stehen in **einer** Datei und ändern sich mit **einem** Schreibvorgang.
Genau das beseitigt EM-066: Es gibt keinen Zeitpunkt, zu dem die neue Fassung aktiv ist, aber die
Überwachung fehlt.

## Ablauf

**Start (Starter):**
1. `state.json` lesen. Fehlt sie oder ist sie unlesbar: die höchste vollständige Fassung in
   `releases/` nehmen und das ins Log schreiben.
2. Steht `pending` darin, den Zähler `attempts` um eins erhöhen und speichern, **bevor** die
   Fassung startet. Ist `attempts` größer als `MAX_START_ATTEMPTS` (heute 2), schaltet der Starter
   auf `previous` zurück, trägt die Fassung unter `failed` ein und startet die alte.
3. `releases/<current>/app.py` starten, mit `ENERGIE_HOME` in der Umgebung. Der Starter wartet auf
   den Prozess. Endet er mit dem Code 75 („neu starten“), beginnt der Ablauf von vorn (er liest
   `state.json` neu); jeden anderen Code reicht der Starter weiter, damit
   `Restart=on-failure` von systemd weiter greift.

Die Rückfalllogik liegt damit im stabilen Starter und nicht in der Fassung, die womöglich gar nicht
startet. Heute läuft `startup_guard` im neuen `app.py` und hilft bei einem Syntaxfehler dort nicht.

**Bestätigung:** Antwortet die neue Fassung 3 Minuten nach dem Start auf `/api/health`
(`UpdateWatcher`, wie heute), löscht die Anwendung `pending` aus `state.json`. Antwortet sie nicht,
schreibt sie `current = previous` und beendet sich mit 75.

**Update:**
1. Archiv laden und in `.update/new-*` entpacken, prüfen (`validate`, Importtest, wie heute).
2. Den Ordner mit `os.rename` nach `releases/<version>/` setzen (gleiches Laufwerk, atomar).
   Existiert der Ordner schon (Rest eines Abbruchs), wird er nach erneuter Prüfung ersetzt.
3. `state.json` schreiben: `current` = neue, `previous` = bisherige, `pending` = `{"attempts": 0}`.
4. Neustart mit Code 75.

Ein Abbruch vor Schritt 3 lässt die laufende Fassung unberührt und einen unreferenzierten Ordner
liegen, den das nächste Update wegräumt. Ein Abbruch nach Schritt 3 ist ein normaler, überwachter
Start der neuen Fassung.

**Aufräumen:** Beim nächsten Update bleiben `current`, `previous` und die letzten
`N` Fassungen liegen (Vorschlag N = 3, einstellbar); die übrigen und alle Fassungen aus `failed`
werden gelöscht. Dazwischen wird nichts gelöscht.

**Versionsauswahl und Downgrade:** Einstellungen → System zeigt die Fassungen in `releases/` mit
Status (aktiv, vorherige, gescheitert) und ein Knopf „Diese Fassung starten“. Das schreibt
`state.json` wie ein Update (mit `pending`) und startet neu. Ein Downgrade ist damit derselbe
Vorgang. Später optional: ältere Releases aus GitHub nachladen.

## Datenbank

- Die Regel „nur ergänzende Änderungen“ (`ADDED_COLUMNS` in `store.py`) bleibt unverzichtbar: Nach
  einem Rückfall oder Downgrade muss die ältere Fassung die Datenbank weiter öffnen können. Eine
  Transaktion hilft dabei nicht, denn nach dem ersten Start sind schon neue Messwerte geschrieben.
- Eine Migration beim Start läuft in **einer** Transaktion, damit ein Abbruch oder Fehler die
  Datenbank unverändert lässt.
- Vor einem Wechsel auf eine andere Fassung entsteht eine Datensicherung (`BackupManager`), damit
  man im Notfall von Hand zurück kann.

## Was entfällt

`swap()`, `restore()`, `_settle_backup`, `.update/backup`, `swap.json`, `KEEP`, `KEEP_PATTERNS`,
`protected_names()` und `_checked_keep` mit ihren Prüfungen auf Datenpfade im Programmordner. Die
Daten liegen nicht mehr im selben Ordner wie die Programmdateien, also muss auch nichts mehr
auseinandergehalten werden. Backlog 19 erledigt sich, ebenso EM-058, 061, 066 und 067.

## Umstellung bestehender Installationen

Es laufen nur Entwicklungs-Installationen, ein Bruch ist hier vertretbar. Vorschlag: Die erste
Fassung mit dem neuen Aufbau installiert noch der alte Updater im alten Aufbau. Ihr `app.py` merkt
beim Start, dass kein `releases/` existiert, verschiebt Programmdateien nach `releases/<version>/`,
legt den Starter als neues `app.py` und `state.json` an und startet über den Starter neu. Die
Daten bleiben, wo sie sind.

## Aufteilung in Pull Requests

1. **Dieser Entwurf** (Doku): Backlog-Punkt, Roadmap-Entscheidung.
2. **Datenwurzel entkoppeln:** `ENERGIE_HOME` für `config.json`, Datenbank und Backup; Verhalten
   ohne die Variable unverändert. Kleiner Schritt, auch ohne den Rest nützlich.
3. **Starter und `state.json`:** Startlogik, Zähler, Rückschalten, Neustart über Code 75, Tests mit
   einer nachgebauten Fassung, die nicht startet. Noch ohne Umbau des Updaters.
4. **Updater umbauen:** Installation nach `releases/`, Umschalten, Bestätigung; `swap`, `restore`
   und Zubehör entfernen; Umstellung des alten Aufbaus; README, Hilfe, englische Texte.
5. **Versionsauswahl:** API und Oberfläche, Aufräumen, Downgrade.
6. Optional: ältere Releases aus GitHub nachladen.

## Zu entscheiden

- Name und Ort des Starters im Repo (Vorschlag: `launcher/app.py`, vom Release als Datei
  mitgebracht, bei der Umstellung als `app.py` in den Hauptordner kopiert). Wird er je erneuert,
  dann nur als einzelne Datei per `os.replace`.
- Exit-Code 75 für „neu starten“ gegen die heutige Selbstneustart-Funktion (`respawn`) in `app.py`:
  Mit dem Starter als Elternprozess wird `respawn` überflüssig.
- Signale: Unter Windows muss Strg+C und das Beenden des Dienstes auch das Kind erreichen. Unter
  systemd beendet `KillMode=control-group` es mit.
- Aufbewahrung: Anzahl `N`, und ob Fassungen aus `failed` sofort oder erst beim nächsten Update
  gelöscht werden.
