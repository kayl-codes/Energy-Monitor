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
- Versionsordner statt Dateitausch: Jede Fassung liegt vollständig unter `releases/<version>/`,
  `state.json` nennt die aktive und die vorherige, der Starter `run.py` startet die aktive. Ein
  Update fasst die laufende Fassung nicht an und schaltet erst um, wenn die neue fertig und geprüft
  ist; vorher entsteht eine Datensicherung. Antwortet die neue Fassung nicht oder startet sie nicht
  stabil, geht es zurück auf die vorherige. `config.json`, Datenbank, `backups/` und `venv/` bleiben
  im Installationsordner und gehören keiner Fassung. `energie.service` startet jetzt `run.py`.
- Umstellung beim ersten Start: Eine bisherige Installation wird nach `releases/<version>/` kopiert
  und an den Starter übergeben, auch mit unveränderter `energie.service`. Die erste Fassung mit
  Versionsordnern hat noch keinen automatischen Rückfall. Ein Git-Checkout wird nicht umgestellt und
  nicht mehr automatisch aktualisiert (`git pull`).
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
- Ändern sich Dateien der Oberfläche während des Betriebs, antworten Oberfläche und Service Worker
  mit „503, gleich noch einmal“ statt „404“ oder „500“; Version und ETag der Oberfläche richten sich
  nach dem Inhalt der Dateien.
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
- Auto-Update: Die Datenbank bleibt liegen, wo immer sie steht: Das Update verschiebt keine Dateien
  der Installation mehr. Bisher war nur `data/` geschützt. Wer von 0.9.1-rc1 aktualisiert, legt die
  Datenbank vorher nach `data/`, denn dieses eine Update führt noch die alte Fassung aus (siehe
  README, Abschnitt Auto-Update).
- Auto-Update: Ein fehlgeschlagener oder abgebrochener Dateitausch kann nicht mehr vorkommen. Bisher
  ließ er ein unvollständiges Programm, eine Fassung ohne Rückfallschutz oder ein blockiertes Update
  zurück.
- Auto-Update: Wird während einer Prüfung gespeichert, installiert sie nicht mehr mit den alten
  Einstellungen (letzte Abfrage direkt vor dem Umschalten) und meldet deren Abruffehler nicht.
- Auto-Update: „Speichern“ überträgt nur geänderte Felder; ein länger offenes Formular setzt
  inzwischen gespeicherte Einstellungen nicht mehr zurück.
- Auto-Update: Speichern und Umschalten laufen nie ineinander: Ein Speichern kommt vor der letzten
  Abfrage (die Installation unterbleibt) oder erst nach dem Umschalten an die Reihe.
- Auto-Update: Ein unerwarteter Fehler bei „Jetzt prüfen“ wird mit HTTP 500 statt 400 beantwortet.
- Web-App: Der Service Worker entsteht nur aus einem unveränderten Stand der Oberfläche. Ändern
  sich die Dateien, während der Server Liste, Version und Vorlage liest, baut er neu, statt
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
