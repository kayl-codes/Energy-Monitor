# Entwurf: Versionsordner statt Dateitausch

Stand: 12.12.2026. Entwurf; umgesetzt sind die Schritte 2, 3 und 4a der Aufteilung unten. Der offene Punkt steht in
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
  run.py                     Starter (stabil, nur Standardbibliothek, wird nie getauscht)
  state.json                 Zeiger: aktive Fassung, vorherige, Bewährungsstand
  releases/
    0.9.1/                   komplette Fassung: app.py, energie/, static/, ...
    0.9.2/
  data/  config.json  *.db  backups/  venv/     Daten, gehören keiner Fassung
  .update/                   Download und Zwischenordner
```

- Der **Starter** ist `run.py` im Repo und im Hauptordner (entschieden am 12.12.2026). Die
  eigentliche Anwendung liegt als `app.py` in jedem Versionsordner. `energie.service` startet
  künftig `run.py`; Befehle wie `python run.py --reset-password NAME` reicht der Starter an die
  aktive Fassung durch.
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

**Im Starter außerdem festgelegt (Schritt 3):**

- Stürzt eine Fassung unter Bewährung ab, startet der Starter sie selbst nach 5 s erneut, bis der
  Zähler zurückschaltet. So hängt der Rückfall nicht an systemd (Windows hat keinen Dienst).
- Steht `pending` nach 10 Minuten Laufzeit noch für die laufende Fassung in `state.json`, hängt sie
  (etwa vor dem Start des Servers) oder kann sich nicht bestätigen: Der Starter beendet sie, nach
  10 s hart, und startet neu, egal mit welchem Code sie endet. Der Versuch bleibt gezählt, nach
  zweien folgt der Rückfall. Gezählt wird die Wartezeit des Starters, nicht die Uhr, damit ein
  Ruhezustand des Rechners keine gesunde Fassung trifft. Gibt `state.json` an der Frist keine
  Auskunft, sieht er jede Minute erneut nach.
- Lässt sich der Zähler nicht speichern, startet vorsorglich `previous`.
- Gezählt wird jeder Start unter Bewährung. Der Starter nimmt den Versuch zurück, wenn er selbst
  ein Stopp-Signal bekam (Reboot, `systemctl restart`; auch nach wenigen Sekunden) oder wenn die
  Fassung nach mindestens 30 s mit Code 75 bis 79 neu startete, höchstens dreimal je Lauf des
  Starters. So sperren zwei Neustarts durch den mDNS-Wächter in den drei Minuten bis zur
  Bestätigung keine gesunde Fassung, eine Fassung, die sich ständig selbst neu startet, wird aber
  zurückgeschaltet. Ein Neustart nach weniger als 30 s bleibt gezählt und wartet 5 s.
- `pending: null` gilt wie ein fehlender Eintrag als bestätigt: Die Bestätigung (Schritt 4) darf
  den Eintrag löschen oder auf `null` setzen.
- Endet die Fassung durch SIGTERM oder SIGINT (oder unter Bewährung mit Code 0, so beendet Strg+C
  die App), bevor das Signal den Starter erreicht (systemd
  schickt es an beide), wartet er bis zu 2 s darauf. Kommt keines, hat jemand anders die Fassung
  beendet: Das gilt als Absturz. Unter Bewährung zählt der Versuch, und der Starter startet nach
  5 s neu (nach zwei Versuchen folgt der Rückfall); sonst endet er mit 128 plus Signal, und
  systemd startet neu. Endet die Fassung unter Bewährung von selbst mit Code 0, endet der Starter
  mit 0, der Versuch bleibt gezählt und es folgt kein Neustart: Eine saubere Beendigung ist
  gewollt, auch wenn niemand ein Signal geschickt hat.
- Eine `state.json`, die kein JSON oder kein Objekt ist, wird als `state.json.corrupt` beiseitegelegt
  (Spur für die Fehlersuche) und gilt dann als fehlend. `failed` ist damit verloren: Der Starter
  nimmt die höchste vollständige Fassung.
- Code 75 heißt „neu starten“, 76 bis 79 zusätzlich „mit so vielen mDNS-Selbstneustarts bisher“:
  Der Zähler stand in der Umgebung des beendeten Prozesses und ginge sonst verloren.
- Die Fassung bekommt `ENERGIE_STARTER` (Installationsordner) und `ENERGIE_VERSION` (ihr
  Ordnername). Die Bestätigung (Schritt 4) darf `pending` nur löschen, wenn `ENERGIE_VERSION`
  gleich `current` ist, sonst bestätigte die alte Fassung die neue.
- Befehle (`--reset-password`, `--import-ha`, `--help`, auch gekürzt wie `--reset`) laufen einmal,
  ohne zu zählen. Andere Optionen (`--since`, `--ha-db`) starten den Server und zählen wie ein
  Start ohne Argumente.
- `state.json` wird mit `fsync` auf die Datei und (unter Linux) auf den Ordner geschrieben, damit
  der Zähler einen Stromausfall überlebt. Gibt es einen Ordner `releases/`, aber keine vollständige Fassung darin,
  startet der Starter das `app.py` neben sich und meldet das als Fehler.
- Unter Windows endet die Fassung mit, wenn der Starter hart beendet wird (Job-Objekt).
  `ENERGIE_PIDFILE` nennt den Starter; lässt sich die Datei nicht schreiben, startet nichts.
- Unter Windows bedeutet „weiterreichen“: Strg+C erreicht die Fassung von der Konsole selbst, sie
  hat dann 10 s zum Beenden. Beenden und Strg+Pause gehen als `terminate()` weiter, das ist dort
  hart (`TerminateProcess`). SQLite im WAL-Betrieb übersteht das; ein sauberes Herunterfahren
  bräuchte einen Signalbehandler in `app.py` und eine eigene Prozessgruppe, die Strg+C von der
  Fassung abschnitte.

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
`N` Fassungen liegen (N = 3); die übrigen und alle Fassungen aus `failed`
werden gelöscht. Dazwischen wird nichts gelöscht.

**Versionsauswahl und Downgrade:** Einstellungen → System zeigt die Fassungen in `releases/` mit
Status (aktiv, vorherige, gescheitert) und ein Knopf „Diese Fassung starten“. Das schreibt
`state.json` wie ein Update (mit `pending`) und startet neu. Ein Downgrade ist damit derselbe
Vorgang. Später optional: ältere Releases aus GitHub nachladen.

Versionen ohne `ENERGIE_HOME` suchen die Daten neben ihrem `app.py`, im Versionsordner also
vergeblich, und fingen leer an. Die Auswahl darf sie deshalb nicht anbieten.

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
Fassung mit dem neuen Aufbau installiert noch der alte Updater im alten Aufbau; `run.py` kommt
dabei mit in den Hauptordner. Ihr `app.py` merkt beim Start, dass kein `releases/` existiert,
verschiebt die Programmdateien nach `releases/<version>/`, schreibt `state.json` und ersetzt sich
durch eine kurze Weiterleitung auf `run.py`. So startet auch eine noch nicht angepasste
`energie.service` die neue Fassung.

## Aufteilung in Pull Requests

1. Dieser Entwurf (Doku): Backlog-Punkt, Roadmap-Entscheidung.
2. **Datenwurzel entkoppeln:** `ENERGIE_HOME` für `config.json`, Datenbank und Backup; Verhalten
   ohne die Variable unverändert. Kleiner Schritt, auch ohne den Rest nützlich.
3. **Starter `run.py` und `state.json`:** Startlogik, Zähler, Rückschalten, Neustart über Code 75,
   Weitergabe von Strg+C und Beenden unter Windows, Tests mit einer nachgebauten Fassung, die
   nicht startet. Noch ohne Umbau des Updaters.
4. **Updater umbauen** (in zwei PRs; 4a, die Frist im Starter, ist umgesetzt): Installation nach `releases/`, Umschalten, Bestätigung; `swap`, `restore`
   und Zubehör entfernen; Umstellung des alten Aufbaus; `energie.service`, README, Hilfe,
   englische Texte.
5. **Versionsauswahl:** API und Oberfläche, Aufräumen, Downgrade.
6. Optional: ältere Releases aus GitHub nachladen.

## Entschieden (12.12.2026)

- Der Starter heißt `run.py`.
- Aufbewahrt werden die letzten drei Fassungen.
- Der Starter reicht Strg+C und das Beenden auch unter Windows an die Fassung weiter.

## Zu klären bei der Umsetzung

- `respawn` in `app.py` endet unter dem Starter nur noch mit dem Code. Der eigene Neustart bleibt
  für den Start ohne Starter; ob er mit Schritt 4 entfallen kann, ist offen.
- Signale unter systemd: `KillMode=control-group` beendet das Kind mit.
- Fassungen aus `failed` sofort oder erst beim nächsten Update löschen.
- `startup_guard` und `UpdateWatcher` im `app.py` einer Fassung kennen den Starter nicht: Sie
  zählen und tauschen im Ordner der Fassung (`releases/<version>/.update`). Mit Schritt 4 müssen
  sie durch den Zähler in `state.json` ersetzt werden; bis dahin legt nichts `releases/` an.
- `run.py` selbst liegt im Hauptordner, und der alte Updater tauscht ihn wie `app.py`, wenn das
  Release eine Fassung davon enthält. Das ist der Weg, auf dem er auf bestehende Installationen
  kommt; Schritt 4 nimmt ihn aus dem Tausch heraus (atomares Ersetzen).
