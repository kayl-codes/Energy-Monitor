# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

## [Unreleased]

### Added

- Kanal-Schlüssel in `config.json` müssen eindeutig sein und dürfen nicht wie Quellen oder Gruppen heißen
  (`pv`, `grid_import`, `house`, `soc`, `meter_import`, `g1` …). Der Server startet sonst nicht und
  nennt den Schlüssel. `--reset-password` geht trotzdem. Bereits gespeicherte
  Einträge unter so einem Namen gelten nicht mehr als Kanal (kein Alarm, kein Gruppenmitglied) und
  werden beim Start im Protokoll genannt. Unter `house`, `soc` und Gruppen-Namen wird ihr Zählerstand
  nicht fortgeschrieben; Gruppen ohne bekannten Kreis stehen im Diagramm nicht zur Auswahl.
- Umgebungsvariable `ENERGIE_HOME`: Ordner für `config.json`, Datenbank und Sicherungen, getrennt
  vom Programmordner. Ohne sie bleibt alles wie bisher. Fehlt dort die Datenbank oder die
  Konfiguration, während die bisherige noch existiert, bricht der Start ab, ebenso wenn `ENERGIE_CONFIG` dann auf eine
  fehlende Datei zeigt. Vorbereitung für die Versionsordner
  (`docs/VERSIONSORDNER.md`).
- Starter `run.py` mit `state.json`: startet die aktive Fassung aus `releases/<version>/`, schaltet
  auf die vorherige zurück, wenn eine unbestätigte Fassung zweimal nicht stabil startet, und reicht
  Strg+C und Beenden weiter. Eine unbestätigte Fassung, die 10 Minuten läuft, ohne sich zu
  bestätigen, beendet er und zählt das als Fehlversuch. Ohne Versionsordner startet er wie bisher
  das `app.py` daneben. Noch legt kein Update Versionsordner an, und `energie.service` startet weiter `app.py`.
- Schalter „Anmeldesperre hinter einem Proxy“ unter Einstellungen → System, ersatzweise
  `trust_proxy` in `config.json` (Standard aus; der gespeicherte Schalter geht der Datei vor): Läuft ein Proxy auf demselben Rechner
  und spricht er den Server über `127.0.0.1` an (etwa `tailscale serve`), zählt die Sperre nach
  Fehlversuchen damit je Gerät statt für alle gemeinsam, nach dem letzten Eintrag von
  `X-Forwarded-For`. Nur einschalten, wenn der Proxy den Kopf selbst setzt oder anhängt (siehe
  README). Ohne die Einstellung bleibt die Sperre gemeinsam: Fünf Fehlversuche eines Geräts sperren
  das betroffene Konto für alle, 20 über mehrere Namen jede Anmeldung. Das Protokoll weist dann
  einmal je Start auf die Einstellung hin.
- Anmeldung mit zwei Berechtigungsstufen (Administrator, Benutzer) und Kontenverwaltung unter
  Einstellungen → Konto. Beim ersten Aufruf nach dem Update wird das Admin-Konto angelegt, mit
  einem Einrichtungscode (16 Zeichen) aus dem Server-Protokoll: So wird nicht der erste Besucher im Netz Admin.
- Notfall-Token (einmal bei der Ersteinrichtung angezeigt) zum Zurücksetzen eines Admin-Passworts,
  zusätzlich `python app.py --reset-password NAME` auf dem Server.
- `/api/health` für den Gesundheitscheck ohne Anmeldung.
- Logo, Icons und Banner; Favicon, Apple-Touch-Icon und Web-Manifest.
- Auto-Update: Prüfintervall wählbar (1× täglich bis jede Minute, Standard stündlich);
  nach Fehlern anfangs schon nach etwa 5 Minuten erneut.
- Projektunterlagen: CI, Pull-Request-Vorlage, Review-Checkliste, Roadmap, Backlog.
- Zweisprachigkeit Deutsch/Englisch: Oberfläche, Hilfe, Meldungen des Servers, Push-Nachrichten,
  Berichte und CSV-Export. Die Sprache gilt für den ganzen Server und wird unter
  Einstellungen → System gewählt (Standard Deutsch). Texte stehen in `energie/lang_en.py` und
  `static/lang/en.js`, die englische Hilfe in `static/help.en.html`.
- Web-App fürs Handy: Über https (z. B. mit `tailscale serve`) lässt sich die Seite als App auf den
  Startbildschirm legen. Ein Service Worker hält die Oberfläche auf dem Gerät, danach gehen nur
  noch Daten übers Netz; nach einem Server-Update lädt die App die neue Oberfläche von selbst.

### Changed

- Einstellungen aufgeteilt, damit die Tab-Leiste nicht überläuft: Neuer Knopf „Einrichtung“
  (Schieberegler-Symbol) mit Gruppen, Kreise und Preise; „Einstellungen“ (Zahnrad) behält
  Konnektoren, Quellen, Alarme, Push, Export, System, Info und Konto.
- Statische Dateien tragen einen ETag: Der Browser fragt nur nach, ob sich eine Datei geändert
  hat, statt sie bei jedem Aufruf neu zu laden.
- Hinter einem Proxy zählt für die Prüfung auf fremde Seiten auch `X-Forwarded-Host`.
- Meldet ein Proxy `X-Forwarded-Proto: https`, bekommt das Sitzungs-Cookie das Merkmal `Secure`.
- Während eines Updates antworten Oberfläche und Service Worker mit „503, gleich noch einmal“
  statt „404“ oder „500“; Version und ETag der Oberfläche richten sich nach dem Inhalt der Dateien.
- Sichtbarer Produktname ist „Energy Monitor“.
- Alle Adressen unter `/api/` außer Anmeldung, Gesundheitscheck und Push-Empfang verlangen eine
  Anmeldung. Skripte, die bisher direkt abfragten, bekommen jetzt „401“.
- Anfragen, die der Browser von einer fremden Seite aus schickt, werden abgelehnt.
- Die Seite lässt sich nicht mehr in andere Seiten einbetten (iframe), auch nicht in die
  Webseiten-Karte eines Dashboards.
- Datensicherungen enthalten keine Sitzungen: nach dem Zurückspielen ist neu anzumelden.

### Fixed

- Verlaufs-Diagramm: Eine Gruppe ohne bekannten Kreis bricht die Tabellenansicht nicht mehr ab.
- Englische Oberfläche: Meldungen mit leerem Wert mitten im Satz oder am Rand (z. B. „Neues Passwort für  gespeichert.“
  oder „ (Gruppe)“) übersetzt die Seite jetzt wie der Server, statt sie deutsch zu lassen.
- Auto-Update: Die Prüfung nach dem Neustart fragt den eigenen Server ohne Proxy ab. Ein Proxy in
  der Umgebung des Rechners erreichte `127.0.0.1` nicht, die neue Version galt als tot und der
  Updater rollte ohne Grund zurück.
- Auto-Update: Das Update und der Rückfall lassen die Datenbank jetzt liegen, wo immer sie im
  Programmordner steht (Standard `energie.db` neben `app.py`, samt `-wal`, `-shm`, `*.db.*`,
  `backups/` und den in der Konfiguration eingestellten Pfaden). Bisher schützte es nur
  `data/`; ein Update verschob die Datenbank in `.update/backup/` und der Server startete
  leer. Gilt für Updates, die von dieser Fassung aus laufen: Wer von 0.9.1-rc1 aktualisiert,
  legt die Datenbank vorher nach `data/` (siehe README, Abschnitt Auto-Update). Der Schutz
  folgt auch Links im Programmordner und dem Sicherungsordner, wie er zum Zeitpunkt des Updates
  eingestellt ist. Liegt ein Datenpfad im Ordner `.update` oder in einem Ordner, den das
  Release selbst mitbringt (etwa `energie/`), meldet das Update einen Fehler, statt Daten zu
  verschieben oder den Programmordner zu mischen; der Pfad gehört außerhalb des Programms.
- Auto-Update: Wird während einer Prüfung gespeichert, installiert sie nicht mehr mit den alten
  Einstellungen (letzte Abfrage direkt vor dem Dateitausch) und meldet deren Abruffehler nicht.
- Auto-Update: Ein Ordner, der sich im alten Backup nicht löschen lässt (etwa einer von root),
  blockiert die Updates nicht mehr. Bisher blieb das Backup halb gelöscht stehen und jedes weitere
  Update scheiterte, bis jemand den Ordner von Hand entfernte. Jetzt legt das Update den Rest als
  `.update/backup-rest-<Zeit>` beiseite (Hinweis im Protokoll) und macht weiter; die Reste räumt es
  nicht selbst weg.
- Auto-Update: Ein gescheitertes Release sperrt seinen Tag nur für das Repo, aus dem es kam;
  nach einem Repo-Wechsel wird derselbe Tag im neuen Repo wieder versucht.
- Auto-Update: „Speichern“ überträgt nur geänderte Felder; ein länger offenes Formular setzt
  inzwischen gespeicherte Einstellungen nicht mehr zurück.
- Auto-Update: Speichern und Dateitausch laufen nie mehr ineinander: Ein Speichern kommt vor der
  letzten Abfrage (die Installation unterbleibt) oder erst nach dem Tausch an die Reihe.
- Auto-Update: Ein unerwarteter Fehler bei „Jetzt prüfen“ wird mit HTTP 500 statt 400 beantwortet.
- Auto-Update: Ein fehlgeschlagener Dateitausch verliert nie mehr Programm oder Daten. Auf einer
  VM scheiterte das Update an einem Ordner im Programmordner, der root gehörte; der Rückweg
  scheiterte am selben Ordner, und der nächste Versuch löschte die einzige Kopie des Programms.
  Jetzt: Ein vorhandenes Backup wird nie überschrieben (ein Rest eines gescheiterten Tauschs
  wird zuerst zurückgespielt, sonst bricht das Update ab); der Rückweg arbeitet Eintrag für
  Eintrag, löscht das Backup nie und meldet, was nicht ging; vor dem ersten Verschieben prüft
  das Update die Rechte und bricht ab, bevor etwas verändert ist; getauscht werden nur die
  Namen des Releases und die bekannten Programmnamen, fremde Einträge im Programmordner bleiben
  liegen. Ein gescheiterter Tausch sperrt das Release (keine Wiederholung im Minutentakt, Warnung
  oben); ein gescheiterter Rückfall des Wächters wird frühestens nach 10 Minuten wiederholt.
  Gilt für Updates, die von dieser Fassung aus laufen.
- Auto-Update: Ein unlesbarer Startzähler in der Update-Marke oder ein Schreibfehler beim Zählen
  verhindert nicht mehr den Start der neuen Fassung. Der Zähler beginnt dann neu bzw. der Start
  zählt nicht (solange das Speichern scheitert, greift kein Rückfall nach Fehlstarts); eine ganz
  unlesbare Marke steht jetzt als Fehler im Log.
- Auto-Update: Die Update-Marke (`.update/pending.json`) und die Fehlmarke (`.update/failed.json`)
  halten jetzt auch beschädigt oder festsitzend. Eine unlesbare Update-Marke gilt als „noch nicht
  bestätigt“: Antwortet die neue Fassung, bestätigt der Server sie; sonst bricht der Rückfall ab
  und die Seite meldet es, statt ohne die geschützten Namen zurückzuspielen. Bestätigung und
  Rückfall schreibt der Server jetzt zuerst als `phase` in die Marke und räumt danach auf. Auch der
  Beginn eines Rückfalls steht dort: Bricht er ab (Stromausfall), setzt der nächste Start oder der
  Wächter ihn fort, statt die halb oder ganz zurückgespielte Fassung zu bestätigen. Das gilt auch,
  wenn sich gar nichts schreiben ließ: Liegt im Programmordner wieder die alte Version, wird nie
  bestätigt. Marken werden vor dem Umbenennen auf die Platte geschrieben. Lässt sich eine
  Bestätigung nicht schreiben, bleibt alles liegen und wird später wiederholt. Ein erneut
  eingespieltes Release wird nicht mehr wegen seiner alten Fehlmarke sofort zurückgenommen.
  Scheitert ein zweites Release, bleibt das erste gesperrt (vorher kamen beide im Wechsel wieder),
  und die Bestätigung einer Fassung hebt die Sperre eines neueren Release nicht mehr auf (die
  Meldung dazu bleibt sichtbar). Solange eine Fassung unbestätigt ist, spielt auch „Jetzt prüfen“
  nichts Neues ein; ohne lesbare Versionsnummer wird nicht bestätigt, und eine Statusdatei, die
  sich nicht prüfen lässt, gilt nicht mehr als nicht vorhanden. Lässt
  sie sich nicht löschen, startet er nicht mehr endlos neu und nimmt die bestätigte Fassung nicht
  nach drei Starts zurück, auch nicht nach einem Neustart; die Seite meldet es, und ein neues
  Update wartet, bis aufgeräumt ist. Ein zurückgenommenes Release bleibt auch dann gesperrt, wenn
  sich die Fehlmarke nicht schreiben lässt. Lässt sich die Marke weder schreiben noch löschen,
  entfällt der Neustart nach dem Rückfall. Der Rückfall liest die Marke nur einmal. Felder mit
  falschem Typ (`repo`, `to`, `tag`) gelangen nicht mehr in die Fehlmarke und stören die Prüfung
  auf neue Releases nicht; eine unlesbare Fehlmarke steht einmal im Log. Gilt für Updates, die von
  dieser Fassung aus laufen.
- Web-App: Der Service Worker entsteht nur aus einem unveränderten Stand der Oberfläche. Tauscht
  das Update die Dateien, während der Server Liste, Version und Vorlage liest, baut er neu, statt
  alte und neue Teile zu mischen; hält der Wechsel an, antwortet er mit „503, gleich noch einmal“.
- Backup: Die Prüfung des Zielordners beim Speichern schreibt jetzt ein Byte; ein voller oder
  schreibgeschützter Ordner fällt so gleich beim Speichern auf. Ein gescheitertes Backup steht
  mit Traceback im Log.
- Codepflege nach SonarCloud-Altlasten: Konstanten statt wiederholter Texte, begründete
  Ausnahmen für Multicast-Gruppen und HTTP-Batterie, genauere Tests.
- Tests: Die Prüfung der Intervall-Auswahl führt den Konstruktor der Einstellungsseite in Node
  aus (ohne Pakete und Browser), statt nur den Aufruf aus dem Quelltext auszuschneiden.

## [0.9.0] - 2026-12-02

Erste Fassung im Repo.

### Added

- Weboberfläche mit Zeiträumen, Verlauf, Gruppen, Kreisen, Preisen und Energiefluss.
- Konnektoren für SMA Energy Meter, sonnenBatterie, Emporia Vue (ESPHome), Home Assistant,
  HTTP/JSON und Deye (Solarman-Logger oder RS485-Gateway).
- Alarme, ntfy-Push, Berichte, CSV-Export, Datensicherung.
- Rechnername im Netz (mDNS) mit Selbstschutz und Warnung.
- Auto-Update aus GitHub-Releases mit Rückfall auf die vorherige Version.
