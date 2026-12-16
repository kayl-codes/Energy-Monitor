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
  (`data`, `config.json`, `__pycache__`, `venv`, `releases`,
  `state.json`), die Treffer von `KEEP_PATTERNS` und die Namen
  der eingestellten Pfade aus `protected_names()`; das Update lässt sie unverändert, siehe
  `_managed()` in `energie/updater.py`.
- Anweisungen für Agenten (`CLAUDE.md`) liegen unter `.claude/`, nicht im Hauptordner: Sonst
  verteilt das Update sie auf jede Installation.
- Zustandsdateien (`.update/pending.json`, `failed.json`, `swap.json` und jede neue): Der Diff
  geht für jede einzelne durch, was passiert, wenn sie fehlt, unlesbar ist, ein Feld mit falschem
  Typ trägt (`null`, Text statt Zahl), sich nicht schreiben oder nicht löschen lässt, und wenn der
  Prozess zwischen zwei Schritten endet (Stromausfall nach dem Tausch, vor dem Vermerk). Der Start
  bleibt möglich, es gibt keine Endlosschleife aus Neustarts, und eine neue Fassung wird nie
  bestätigt, solange die alte auf der Platte liegt. Ein zusätzlich abgefangener Fehler gehört nicht
  in den gemeinsamen `read_json`, ohne alle Aufrufer zu prüfen.
- Eine Absicht („Rückfall läuft“, „Fassung bestätigt“, „Release gesperrt“) steht in der Datei,
  nicht nur im Speicher: Sie überlebt einen Neustart zwischen zwei Schritten, und wer sie liest,
  folgt ihr auch dann, wenn das Aufräumen danach scheiterte. Ein vermerkter Tag gilt nur zusammen
  mit seinem Repo (Paar aus Tag und Repo, siehe `_history`): Derselbe Tag aus einem anderen Repo
  ist ein anderes Release. Jede Stelle, die Tags aus Marken vergleicht, vergleicht beides.
- Ändert sich, **wo** etwas liegt (Datenordner, Umgebungsvariable, Aufbau der Installation), geht
  der Diff jede Datei einzeln durch: Datenbank samt `-wal`, `-shm` und `-journal`, `config.json`,
  Sicherungen (auch ein in `config.json` oder in der Oberfläche eingestellter Ordner; die
  Oberfläche geht vor) und die Zustandsdateien unter `.update/`. Für jede steht fest, was beim
  Update, beim Downgrade von Hand und beim automatischen Rückfall passiert, auch auf eine Version,
  die den neuen Ort nicht kennt. Am alten Ort Liegengebliebenes wird gemeldet, und ein leerer
  Datenstand entsteht nie stillschweigend (Funde aus PR #38).
- Ein Rückfall oder ein Backup löscht nichts, das erst nach dem Update entstand oder eingestellt wurde, und gilt
  nur als gelungen, wenn jeder alte Eintrag zurück ist. Prüfe: Was passiert mit Pfaden, die während oder nach dem
  Update neu eingestellt wurden? Belege: EM-053, EM-054, EM-055, EM-056, EM-146, RS-001, RS-002.
- Der Start übersteht tief verschachtelte Zustandsdateien (`RecursionError`) und einen Lesefehler der Datenbank beim
  Einrichtungscode. Belege: EM-185, EM-112.
- Die Vorprüfung eines Tauschs verlangt nicht mehr Rechte, als der Tausch braucht (Umbenennen braucht nur den
  Elternordner). Belege: EM-141.

## Geheimnisse und Eingaben

- Tokens und Passwörter stehen in keiner API-Antwort, keinem Log und keiner Fehlermeldung.
  Freitext aus Anmeldefeldern (z. B. ein Name, in den jemand sein Passwort getippt hat) wird
  nur geloggt, wenn er zu einem bestehenden Konto gehört. Datenbankfehler gehen nur ins Log, die
  Antwort nennt keine Tabellen oder Spalten.
  Einzige Ausnahme: der Notfall-Token wird bei der Ersteinrichtung und bei seiner Erneuerung
  genau einmal in der Antwort ausgeliefert (er wird nur als Hash gespeichert, ein späteres
  Anzeigen ist nicht möglich). Zweite Ausnahme: der Einrichtungscode steht genau einmal beim
  Start im Log (nur solange es kein Konto gibt), nie in einer Antwort.
- Zugangsdaten gehen nicht an Weiterleitungsziele auf anderen Hosts.
- API-Eingaben werden geprüft; Fehler kommen als `ValueError` (falscher Feldtyp: `TypeError`) mit
  lesbarem deutschem Text. Der HTTP-Handler macht daraus eine 400-Antwort. Fehler des Servers
  selbst (nicht der Anfrage) kommen als `ServerFault` und werden zu 500.
- Neue statische Dateitypen stehen in `CONTENT_TYPES`; kein Pfad-Ausbruch möglich.
- Eine Rechte- oder Freigabeänderung (Rolle, Gruppe) wirkt auch für Altkonten; die Datenbank erzwingt gültige
  Rollen (CHECK). Prüfe: Bleibt jede Gruppe freigebbar, und lässt sich der Admin-Schutz umgehen? Belege: EM-063,
  EM-064, EM-205, EM-212, EM-215.
- SQL nur mit Platzhaltern, nie mit zusammengesetztem Text. Belege: RS-020.

## Netzwerk und Geräte

- Parser für Pakete und Antworten überstehen abgeschnittene und falsche Daten ohne Absturz.
- Jede Verbindung hat ein Zeitlimit; Hintergrund-Threads überleben Ausnahmen und loggen sie.
- Fehlende Werte werden als fehlend gezeigt, nicht still als 0 verrechnet.
- Neustart-Auslöser sind begrenzt (keine Endlosschleife).
- Überwachter Prozess (Starter `run.py`): Für jeden Weg, auf dem die Fassung endet (Code 0, Signal
  von außen, Neustart-Code, Absturz, Abbruch durch den Starter selbst), steht fest, ob er als
  Startversuch zählt, ob neu gestartet wird und womit der Starter endet. Jeder Weg hat einen Test
  (Funde aus PR #46).

## Code und Oberfläche

- Nur Standardbibliothek; lauffähig ab Python 3.10 unter Windows und Linux.
- Kein Build und keine externen Adressen im Frontend (offline, auch Schriften).
- Fehler erreichen die Oberfläche; hell und dunkel sowie Handybreite bleiben benutzbar.
- Neue Funktionen haben Tests, die das Ergebnis prüfen, nicht nur den Aufruf.
- Kognitive Komplexität höchstens 15, keine wiederholten String-Literale (SonarQube).
- Neue Texte kommen in Deutsch und Englisch im selben Diff; Benutzernamen und Eingaben werden nie übersetzt.
  Die Katalog-Tests (`tests/test_i18n.py`, `tests/js/i18n_page.mjs`) decken jeden neuen Schlüssel ab.
  Katalogprüfungen erkennen vertauschte Platzhalter und tote Einträge (EM-098, EM-106, EM-115, EM-116).
- Neue statische Dateien stehen in der Cache-Liste des Service Workers (`static/sw.js`, `energie/pwa.py`).
  Ein Versionswechsel invalidiert den alten Cache, sonst bleibt die Shell veraltet.
  Der Install mischt keine alten und neuen Dateien: alles oder nichts (EM-118, RS-010).
- Tabs und Dialoge für Konten ohne Admin werden beim Öffnen wirklich ausgeführt und serverseitig durchgesetzt.
  Belege: RS-014, EM-137.
- Ein Backup wird nicht während des Speicherns gelesen; sonst fehlt ein Eintrag darin. Belege: RS-016.

## Tests

Aus wiederkehrenden Funden der Bot-Reviews (PR #4), damit sie lokal auffallen:

- Ein Test prüft die Wirkung, nicht nur einen Wahrheitswert: Er verlangt den Zustand danach
  (nichts angelegt, kein Zähler erhöht, Antwort ohne Geheimnis), nicht bloß „Fehler oder nicht“.
- Sperrtests verlangen zuerst, dass die erlaubten Versuche gelingen (bzw. wie vorgesehen
  scheitern), und weisen erst den nächsten ab. Sonst bleibt der Test grün, wenn schon der
  erste Versuch gesperrt wird.
- Eine Zufallsquelle wird gemockt, und der Test verlangt ein Ergebnis aus genau diesen Bytes.
  Allein „zwei Aufrufe liefern Verschiedenes“ fängt `random` statt `secrets` nicht ab.
- Tests hängen nicht an der Uhr des Rechners: Zeitpunkte sind feste Werte weit in der Zukunft oder
  Vergangenheit, nicht „jetzt plus etwas“, sonst läuft der Test irgendwann ab. Eine vom Test
  geführte Uhr (eingespeist, fester Start, vom Test vorgerückt) ist erlaubt und der richtige Weg,
  Fristgrenzen zu prüfen.
- Tests und Prüfungen gegen `127.0.0.1` gehen am Proxy der Umgebung vorbei (Opener ohne Proxy
  bzw. `no_proxy`), sonst scheitern sie auf Rechnern mit gesetztem Proxy.
- Vergleiche von Herkunft und Host (`Origin`, `Host`) ignorieren Groß-/Kleinschreibung und den
  Standardport des Origin-Schemas; ein anderer Host oder Port bleibt fremd. Das Schema des Origin
  entscheidet nur, welcher Standardport entfällt, und wird nie gegen das Schema der Serveranfrage
  verglichen: Der Server spricht HTTP, hinter einem TLS-Proxy kommt der Origin mit HTTPS und ist
  trotzdem nicht fremd. Beides ist getestet.
- „Ist getestet“ in einem Kommentar, einer Checklistenzeile oder einem PR-Text gilt nur, wenn es
  für genau diesen Fall eine Assertion gibt. Beim Prüfen die Testzeile nennen, nicht den Satz
  glauben. Eine Aufzählung („beides“, „auch X“) wird Fall für Fall abgehakt; der in PR #12
  behauptete TLS-Proxy-Fall hatte zunächst keinen Test.
- Zu jedem Test, der einen Fund absichert: Mutantenprobe. Die Quelle kurz so ändern, dass der
  Fehler wieder auftritt, und prüfen, dass der Test rot wird. Erst dann gilt er als wirksam.
- Jede Zeile eines Fehlerzweigs (`except`, Rückfallwert, Abbruch) braucht eine Assertion, die ohne
  diese Zeile rot wird. Dass der Zweig durchlaufen wird, genügt nicht (das zeigt nur die
  Abdeckung); geprüft wird sein Ergebnis: Zustand der Dateien, Rückgabewert, Meldung.
- Mocks von Dateifunktionen (`os.remove`, `os.replace`, `os.lstat`) greifen nicht überall:
  `os.path.lexists` läuft unter Windows nativ (Python 3.14 geprüft) und ruft `os.lstat` nicht auf. Der
  Test patcht dann `os.path.lexists` selbst mit und läuft auf Linux 3.10/3.14 und Windows 3.14.

## Accepted decisions — do not flag

Bewusst so entschieden, mit Begründung im Thread. Nicht als Fund melden, außer die Begründung trifft nicht mehr zu.

- **EM-002:** `.sonarcloud.properties` wird von der automatischen SonarCloud-Analyse gelesen; der Scanner-Kontext
  nennt deren Werte. Keine Lücke.
- **EM-045:** Eine erfolgreiche Anmeldung entfernt laufende Fehlversuche desselben Kontos aus dem Zähler, gewollt:
  Wer sich erfolgreich anmeldet, kennt das Passwort, Raten gegen dieses Konto ist für ihn gegenstandslos. Der Zähler
  je Gegenstelle sinkt durch einen Erfolg nur um den eigenen Versuch.
- **EM-101:** Der Alarm-Titel `⚠ Alarm {Name}:` ist auf Englisch gleich. Der Detailtext trifft den Katalogeintrag,
  der Node-Test `padded` deckt den Fall mit führendem Leerzeichen ab.
- **EM-102:** Nach einem fehlgeschlagenen Katalog-Import steht `en` im `localStorage`. Ein Neuladen bei jeder
  Abweichung liefe endlos, deshalb kein Reset.
- **EM-130:** `_refund_if_unchecked` erstattet nur nie geprüfte Versuche. Bei einem Datenbankfehler beim Lesen des
  Codes würde ein Client sonst ungezählt weiterraten.
