![Energy Monitor](docs/brand/banner-wide.png)

# Energy Monitor (Emporia Vue 3, lokal)

Lokale Webseite für den Emporia Vue 3: Live-Werte, Verbrauch und Kosten je Zeitraum,
Kreise benennen, Kreise zu Gruppen zusammenfassen (z. B. drei Phasen eines
3-Phasen-Verbrauchers), Hauptphasen mit Aufteilung in Kreise und „Nicht erfasst“.

Keine Abhängigkeiten, nur Python 3.10 oder neuer.

## Starten

```
python app.py
```

Standard: Port 8080, Quelle `sim` (Testwerte). Die Konfiguration liegt in `config.json`
(Vorlage: `config.example.json`), die Daten in `energie.db` (SQLite). Beides und die Sicherungen
liegen im Programmordner, mit der Umgebungsvariable `ENERGIE_HOME` in einem eigenen Ordner. Dafür
den Server beenden und die vorhandenen Daten dorthin verschieben (`config.json`, die Datenbank samt
`-wal` und `-shm`, den Ordner `backups/`): Bleiben Datenbank oder Konfiguration zurück, bricht der
Start ab, statt leer oder mit den Vorgaben anzufangen. Zeigt `ENERGIE_CONFIG` (etwa in
`energie.service`) noch auf den alten Ort, den Pfad anpassen oder die Zeile entfernen. Ältere
Versionen kennen `ENERGIE_HOME` nicht und fangen im Programmordner leer an: Wer auf eine solche
Version zurückgeht, verschiebt die Daten vorher dorthin zurück.

Wer in `config.json` unter `channels` eigene Kanäle einträgt, braucht je Kanal einen eigenen `key`.
Reserviert sind `house`, `soc`, `grid_import`, `grid_export`, `pv`, `bat_discharge`, `bat_charge`,
`meter_import`, `meter_export` und Gruppen-Schlüssel wie `g1`. Bei einem doppelten oder reservierten
Schlüssel startet der Server nicht und nennt ihn im Protokoll: den Schlüssel in `config.json` ändern
und neu starten. Der Kanal beginnt dann mit leerem Verlauf; Name, Preis, Alarmschwelle und Gruppe in
der Oberfläche neu setzen (die alten nennt der Server beim Start im Protokoll). Werte, die früher unter dem Namen einer Quelle oder eines Zählerstands
gespeichert wurden, bleiben in der Datenbank und zählen jetzt zu dieser Quelle bzw. diesem
Zählerstand. Werte unter `house`, `soc` oder einem Gruppen-Schlüssel bleiben gespeichert, werden aber
nicht mehr angezeigt.

Dann im Browser: `http://<Rechner>:8080`. Beim ersten Aufruf legst du das Admin-Konto an; dafür brauchst du den Einrichtungscode aus dem
Protokoll des Servers (siehe „Ersteinrichtung“ unter „Anmeldung und Benutzer“).

## Anmeldung und Benutzer

Ohne Anmeldung zeigt die Seite keine Daten.

- **Ersteinrichtung:** Solange es kein Konto gibt, schreibt der Server beim Start einen
  **Einrichtungscode** (Form `ABCD-EFGH-IJKL-MNOP`, 16 Zeichen: einmal aus dem Protokoll kopieren) ins Protokoll: in der Konsole, bei der Linux-VM mit
  `journalctl -u energie`. Ohne ihn legt die Seite kein Konto an, damit nicht der erste Besucher im
  Netz zum Administrator wird. Er gilt bis zum nächsten Start und ist nach der Einrichtung
  wertlos. Nach der Installation (oder nach dem Update auf die erste Version mit Anmeldung) also
  gleich Seite und Protokoll aufrufen. Ohne Zugriff auf das Protokoll legt
  `python app.py --reset-password NAME` das erste Admin-Konto direkt auf dem Server an.
- **Berechtigungsstufen:** *Administrator* darf alles. *Benutzer* sieht Übersicht, Verlauf, Gruppen,
  Phasen, Kreise und Alarme, kann exportieren, die Auswahl der Diagrammreihen speichern (gilt für
  alle) und das eigene Passwort ändern. Konten verwaltet der Administrator unter
  Einstellungen → Konto.
- **Notfall-Token:** Er wird bei der Ersteinrichtung einmal angezeigt. Mit ihm lässt sich über
  „Passwort vergessen?“ ein Admin-Passwort neu setzen. Er bleibt gültig, bis unter
  Einstellungen → Konto ein neuer erzeugt wird. Gespeichert ist nur seine Prüfsumme.
- **Auch der Token ist weg:** direkt auf dem Server, mit derselben Konfiguration wie der Dienst:
  ```
  python app.py --reset-password NAME
  ```
  Unter Linux als Dienstbenutzer (`sudo -u energie python3 /opt/energie-web/app.py --reset-password NAME`).
  Läuft die Installation mit `ENERGIE_CONFIG` oder `ENERGIE_HOME`, die Variablen vorher genauso setzen. Das Konto wird
  bei Bedarf angelegt und ist danach Administrator.
- **Sitzungen** gelten 30 Tage und überstehen einen Neustart. Nach fünf Fehlversuchen ist die
  Anmeldung von diesem Gerät 5 Minuten gesperrt.
- **Schnittstelle:** Alles unter `/api/` verlangt die Anmeldung. Ausnahmen: `/api/health` (nur
  „läuft“), die Anmelde-Adressen unter `/api/auth` und `/api/ingest` mit seinem eigenen Geheimnis.
- **Einbetten:** Die Seite lässt sich nicht in andere Seiten einbetten (iframe, etwa die
  Webseiten-Karte eines Dashboards). So kann keine fremde Seite Klicks in einer angemeldeten
  Sitzung unterschieben.
- **Reverse-Proxy:** Er muss den ursprünglichen `Host` weiterreichen (nginx:
  `proxy_set_header Host $http_host;`) oder ihn als `X-Forwarded-Host` mitgeben (das tut
  `tailscale serve`), sonst werden Eingaben als „fremde Seite“ abgelehnt.
- **Sperre hinter einem Proxy:** Für den Server ist ein Proxy eine einzige Gegenstelle. Ohne
  Zutun gilt die Sperre nach Fehlversuchen daher für alle Geräte hinter ihm gemeinsam. Läuft er auf
  demselben Rechner und spricht er den Server über `127.0.0.1` an (etwa `tailscale serve`), kann
  die Sperre je Gerät zählen: unter Einstellungen → System → „Anmeldesperre hinter einem Proxy“
  einschalten (gilt sofort). Dann zählt die Adresse im letzten Eintrag von `X-Forwarded-For`. Ohne
  Oberfläche geht auch `"trust_proxy": true` in `config.json` (mit Neustart); sobald der Schalter
  einmal gespeichert wurde, gilt er und nicht mehr die Datei.
  **Nur einschalten, wenn der Proxy diesen Kopf selbst setzt oder anhängt** (`tailscale serve`
  tut das; nginx mit `proxy_set_header X-Forwarded-For $remote_addr;`). Reicht ein Weiterleiter auf
  dem Rechner ihn unverändert durch (nginx ohne diese Zeile, `ssh -L`, `netsh portproxy`,
  `tailscale serve --tcp`), kann mit der Einstellung jedes Gerät die Sperre umgehen. Ein Proxy auf
  einem anderen Rechner (oder einer, der den Server über seine Netzwerkadresse anspricht) wird
  nicht ausgewertet. Steht trotz Einstellung bei „Anmeldung gesperrt“ immer `127.0.0.1`, schickt
  der Proxy keinen `X-Forwarded-For` oder hat die Geräteadresse nicht als reine IP (ohne Port und
  Klammern) ans Ende gesetzt.
- **Grenzen:** Die Seite spricht http. Passwörter laufen im Heimnetz unverschlüsselt, und die
  Datenbank selbst ist nicht verschlüsselt: Wer Zugriff auf die Datei oder ein Backup hat, kann sie
  lesen. Nicht ins Internet freigeben.

## Als App aufs Handy

Die Seite lässt sich auf dem Handy als App auf den Startbildschirm legen. Die App zeigt nur an,
auf dem Handy läuft nichts vom Server. Ein Service Worker (`static/sw.js`) hält die Oberfläche auf
dem Gerät, beim Öffnen gehen nur noch die Daten (`/api/…`), der Lizenztext und `sw.js` selbst
übers Netz. Die App fragt beim Öffnen und beim Zurückholen aus dem Hintergrund nach, ob `sw.js`
neu ist (so erfährt sie von einem Update). Die Icons (PNG) holt das Handy bei der Installation;
die Seite selbst zeigt keines davon an und braucht sie offline nicht.
Nach einem Update des Servers holt die App die neue Oberfläche von selbst und lädt einmal neu.

Browser erlauben das nur über https (oder `localhost`). Über `http://<Rechner>:8097` funktioniert
die Seite wie bisher, bleibt aber nicht auf dem Gerät. Auch dort fragt der Browser je Datei nur
noch nach, ob sie sich geändert hat (ETag), und lädt sie nur dann neu.

**https und unterwegs mit Tailscale** (der Server bleibt dabei aus dem Internet unerreichbar):

1. [Tailscale](https://tailscale.com) auf dem Server-Rechner installieren und anmelden. In der
   Tailscale-Verwaltung unter *DNS* „MagicDNS“ und „HTTPS Certificates“ einschalten.
2. Auf dem Server `tailscale serve --bg 8097` ausführen (Linux mit `sudo`). Die App ist dann unter
   `https://<rechner>.<tailnet>.ts.net` erreichbar, `tailscale serve status` zeigt die Adresse. Die
   Einstellung bleibt über Neustarts erhalten.
3. Auf dem Handy die Tailscale-App installieren, mit demselben Konto anmelden, VPN einschalten.
4. Die `ts.net`-Adresse öffnen und anmelden. iPhone: Safari → Teilen → „Zum Home-Bildschirm“.
   Android: Chrome → Menü → „App installieren“.

- **Eine Adresse für alles:** Die `ts.net`-Adresse geht zu Hause und unterwegs, solange Tailscale
  auf dem Handy an ist; zu Hause läuft die Verbindung direkt durchs WLAN. Eine App von der
  http-Adresse wäre eine zweite, getrennte App.
- **Anmeldung:** Die App auf dem Startbildschirm hat eigene Cookies, also einmal darin anmelden
  (Sitzung 30 Tage). Über `tailscale serve` kommen alle Anfragen von `127.0.0.1`, die Sperre nach
  Fehlversuchen gilt dann für alle Geräte im Tailnet gemeinsam, außer mit eingeschaltetem Schalter
  (siehe „Sperre hinter einem Proxy“ oben). Meldet der Proxy
  `X-Forwarded-Proto: https`, bekommt das Sitzungs-Cookie das Merkmal `Secure` und geht nie über
  http mit. Ob `tailscale serve` diesen Kopf setzt, ist noch nicht auf echter Hardware geprüft;
  ohne ihn bleibt das Cookie wie bisher ohne `Secure`.
- **Zertifikat:** Es stammt von Let's Encrypt, der Name `<rechner>.<tailnet>.ts.net` steht damit in
  den öffentlichen Zertifikats-Logs.
- **Ohne Verbindung** öffnet die App trotzdem und meldet „Der Server antwortet nicht“.
- **Push-Meldungen** kommen weiter über ntfy (siehe Alarme).

## Quellen

- `sim`: erzeugt Testwerte, zum Ausprobieren der Oberfläche ohne Vue 3.
- `ha`: liest die Vue-3-Entitäten aus Home Assistant (`sensor.emporiavue3_circuit_N_power`,
  `sensor.emporiavue3_phase_lN_power`). Token als Langzeit-Zugriffstoken in HA anlegen und
  in der Umgebungsvariable `HA_TOKEN` setzen.

## Wie gerechnet wird

- Jede Messung (Standard 5 s) integriert die Leistung zu kWh. Lücken über 60 s zählen
  nur 60 s, damit Ausfälle nicht hochgerechnet werden.
- Jede Minute wird der Zählerstand gespeichert, zur vollen Stunde zusätzlich ein Stundenwert.
  Minutenwerte bleiben `retention_days` (Standard 35) Tage, danach nur Stundenwerte.
  Der Verbrauch eines Zeitraums ist der Zählerstand am Ende minus am Anfang, Kosten sind kWh × Preis.
- Zeiträume: Tag (Verlauf in W, 15-Minuten-Raster), Monat und Jahr (Balken in kWh) und
  „Zeitraum“ mit frei gewähltem Von- und Bis-Datum. Dessen Auflösung richtet sich nach der
  Länge: bis 2 Tage 15 Minuten, bis 62 Tage Tage, darüber Monate. Vor/Zurück springt um die
  Länge des Zeitraums.
- Preis: Standardpreis, pro Kreis überschreibbar.
- Vor der ersten Aufzeichnung zählt der Verbrauch ab dem ersten gespeicherten Stand.

## Auf einer Linux-VM betreiben

```
sudo useradd -r -s /usr/sbin/nologin energie
sudo mkdir -p /opt/energie-web && sudo cp -r app.py energie static config.example.json /opt/energie-web/
sudo cp /opt/energie-web/config.example.json /opt/energie-web/config.json
sudo chown -R energie: /opt/energie-web
sudo cp energie.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now energie
```

Für die Quelle `ha` zusätzlich `/etc/energie.env` mit `HA_TOKEN=...` anlegen (Rechte 600).

## Konnektoren

Einstellungen → Konnektoren bindet Geräte und Schnittstellen als Messquelle an, ohne Home
Assistant. Ein Konnektor übersetzt ein Gerät in die einheitliche Form der App: benannte Zahlen
(Leistung in W, Ladestand in %). Jede Instanz hat eine Kennung (aus dem Namen, z. B.
`shelly-buero`), ihre Werte heißen `kennung:wert` und stehen unter „Quellen“ zur Auswahl wie jeder
andere Eingang. Formular: Typ wählen, Verbindungsdaten eintragen, „Verbindung testen“ (ein
Abruf, zeigt die gelesenen Werte), speichern. Jeder Konnektor wird im eigenen Takt abgefragt
(Standard 5 s). Werte, die älter als 15 s sind (mindestens das Dreifache des Intervalls),
gelten als fehlend. Ein Konnektor, der in den Quellen verwendet wird, lässt sich nicht löschen.
Passwörter und Tokens liegen im Klartext in der Datenbank und erscheinen in der Oberfläche nur
als Platzhalter.

**HTTP / JSON (allgemein):** ruft eine Adresse ab (GET, optional Basic-Login oder Bearer-Token) und
liest Zahlen aus der JSON-Antwort. Je Wert: Name, Pfad (`apower`, `meters[0].power`,
`a.b.0.c`) und Faktor (z. B. 1000 für kW → W). Beispiele: Shelly Gen2
`http://<IP>/rpc/Switch.GetStatus?id=0` → `apower`; Shelly Gen1 `http://<IP>/status` →
`meters[0].power`.

**SMA Energy Meter / Sunny Home Manager 2.0 (Speedwire):** liest den Zähler ohne Anmeldung per
UDP-Multicast (239.12.255.254, Port 9522, etwa ein Paket pro Sekunde). Werte in W: `grid`
(Bezug positiv, Einspeisung negativ, also direkt die Konvention der App, ohne „Vorzeichen
umkehren“), `consume`, `supply` sowie `l1`, `l2`, `l3` (Netzleistung je Phase). Der Rechner muss
im selben Netz wie der Zähler sein; unter Windows UDP 9522 eingehend für Python zulassen. Optional:
Seriennummer (bei mehreren Zählern) und die Adresse der Netzwerkkarte (bei mehreren Karten, z. B.
VPN). Hinweis: Die Entität `sensor.sma_energy_meter_grid_power` aus HA hat das umgekehrte
Vorzeichen (Bezug negativ), daher dort „Vorzeichen umkehren“.

**Emporia Vue 3 (ESPHome `web_server`):** liest die 16 Kreise und 3 Hauptphasen direkt vom Vue, ohne
Home Assistant. In der ESPHome-Konfiguration des Vue muss `web_server:` aktiv sein. Der Konnektor fragt
jeden Sensor einzeln ab (`GET /sensor/<Anzeigename>`, etwa 1,5 s für alle 19) und liefert die Werte
`c01` bis `c16` und `main_l1` bis `main_l3` in W. Die Sensornamen sind einstellbar (Vorgabe
„Circuit {n} Power“ und „Phase L{n} Power“), optional mit Benutzer und Passwort (`auth:`). Damit die
Werte in der App ankommen, unter Einstellungen → Quellen „Woher kommen die Kreise und Hauptphasen des
Vue?“ auf den Konnektor stellen. Ist er dort gewählt, aber aus, gelöscht oder nicht erreichbar, zeigt
die App für die Kreise keine Werte (kein stiller Rückfall auf Home Assistant). Beim Anlegen filtert die
Kategorie (Wechselrichter, Batterie, Energy Meter, Gerät) die Typliste.

**sonnenBatterie (lokale JSON-API):** liest `http://<IP>/api/v2/status` (sonnen eco, sonnenBatterie 10).
Werte: `battery` (Entladen positiv, Laden negativ), `soc` (nutzbarer Ladestand, USOC, wie in der
sonnen-App), `soc_total` (RSOC), `grid` (Bezug positiv; die Batterie meldet Einspeisung positiv, der
Konnektor dreht das um), `pv`, `consumption`, `consumption_avg`, `frequency` (Hz), `ac_voltage` und
`battery_voltage` (V), `remaining_wh` (Wh) sowie `backup_buffer` (%). Die Liste der Konnektoren zeigt
die Einheit hinter jedem Wert. Die lokale Schnittstelle muss in der Batterie freigegeben
sein; neuere Geräte verlangen einen Auth-Token (Header `Auth-Token`), ältere antworten ohne.

**Home Assistant (REST):** liest Sensor-Zustände über `GET /api/states/<entität>` mit einem
langlebigen Zugriffstoken (HA: Profil → Sicherheit). Je Wert ein Name, die Entität und ein Faktor.
Vorzeichen und Einheit bleiben wie in HA; Werte wie `unavailable` oder Text gelten als fehlend. Der
Typ gehört zur Kategorie „Smart-Home-Zentrale“ und ist für alle gedacht, die Home Assistant behalten.
Der bisherige Push (`/api/ingest`) bleibt als Weg für die Kreise bestehen. In der Auswahl „Woher kommen
die Kreise und Hauptphasen des Vue?“ steht er („Home Assistant (Push)“) nur, solange er gewählt ist;
ohne eingehende Werte heißt der Eintrag „Keine Quelle gewählt“. Pushed Werte erscheinen in den
Vorschlagslisten der Quellen nur, solange sie aktuell eintreffen.

**Deye Hybrid-Wechselrichter (Solarman-Logger):** liest den Wechselrichter über den WLAN-Logger-Stick
(TCP-Port 8899, Modbus im Solarman-V5-Rahmen, nur Standardbibliothek, keine Zusatzpakete). Eingaben:
IP-Adresse des Loggers, Seriennummer des Loggers (zehn Ziffern) und das Modell (3-phasig mit
Niedervolt-Batterie, z. B. SG04LP3, 1-phasig, oder Hochvolt 3-phasig SG01HP3, z. B. SUN-25K). Eine
Anfrage liest den Registerblock mit allen Messwerten. Werte: `pv` (Summe), `pv1`, `pv2` (Hochvolt auch
`pv3`, `pv4`), `battery` (Entladen positiv), `soc`, `battery_voltage`, `grid` (Bezug positiv) und
`load`. Das Hochvolt-Profil rechnet Leistungen in 10-W-Schritten und setzt Netz und Verbrauch aus
je zwei Registern zusammen (niedriges Wort zuerst); `load` ist dort Wechselrichterleistung plus Netz.
Die Registerlisten stammen aus den Gerätebeschreibungen der Solarman-Integrationen für Home
Assistant (für SG01HP3 dort als „getestet mit 25K-SG01HP3“ geführt). Der Logger erlaubt nur eine
Verbindung gleichzeitig. Getestet ist der Konnektor gegen einen nachgebauten Logger, nicht gegen ein
echtes Gerät; Faktor 10 und Vorzeichen beim ersten Einrichten prüfen. Weitere Modelle: Eintrag in
`PROFILES` in `energie/connectors/deye.py`.

**Deye über ein RS485-Gateway (Modbus TCP):** Neuere Deye-Logger (Modul „DYDA_WiBLE“, Seriennummer
mit „D“) lassen sich lokal vermutlich nicht über Solarman lesen. Der Konnektor kennt deshalb zwei
weitere Verbindungsarten mit denselben Registern und Profilen: *Modbus TCP* (ein RS485-zu-LAN/WLAN-
Gateway am RS485-Anschluss des Wechselrichters wandelt selbst) und *Modbus RTU über TCP* (das
Gateway reicht die Bytes unverändert durch). Standard-Port ist dort 502, ein anderer steht hinter
einem Doppelpunkt in der Adresse. Eine Seriennummer braucht nur der Solarman-Logger. Getestet gegen
nachgebaute Gegenstellen, nicht gegen ein echtes Gateway.

**Auswahl in den Quellen:** Die Vorschlagslisten zeigen je Feld nur passende Eingänge: bei Netz, PV und
Batterie Leistung (W, kW), beim Ladestand %, bei den Zählerständen kWh. Die Einheit kennt die App von
den Konnektoren (Sonnen, SMA, Vue, Deye fest; Home Assistant meldet sie selbst; bei „HTTP / JSON“ ist
sie ein optionales Feld je Wert). Fehlt die Einheit (Push aus Home Assistant, JSON-Werte ohne
Einheit), schätzt die App sie aus dem Namen (`energie/units.py`): das letzte passende Wort zählt,
etwa `power`, `leistung`, `inout` für W, `energy`, `kwh` für kWh, `percentage`, `soc` für %. Passt
nichts, steht der Eingang in jeder Liste. Die kreisbezogenen Eingänge des Vue (aus dem Konnektor und
aus dem Push) stehen in keiner Liste. Eintippen geht immer.

**Eigene Typen** (für Geräte, die kein JSON per HTTP sprechen, etwa Multicast oder Modbus):
ein Modul in `energie/connectors/` mit einer Unterklasse von `Connector` (`type`, `label`,
`category`, `fields`, `clean()`, `read()`), das sich mit `@register` anmeldet und in `__init__.py` importiert
wird. Die Oberfläche baut das Formular aus `fields`.

## Netz, PV und Batterie

In den Einstellungen unter „Quellen“ werden Eingänge den Rollen Netz, PV, Batterie und
Ladestand zugeordnet. Mehrere Eingänge je Rolle werden summiert, „Vorzeichen umkehren“ passt
abweichende Konventionen an. Nach der Umrechnung gilt: Netz positiv = Bezug, PV positiv =
Erzeugung, Batterie positiv = Entladen. Der Wert „Aktuell“ im Dialog zeigt, ob das stimmt.

- Lage der Vue-Hauptwandler: *Unterverteilung* (Hausverbrauch = Bezug − Einspeisung + PV +
  Entladen − Laden, der Rest erscheint als „außerhalb der Vue“) oder *Netzanschluss* (die Summe
  der Hauptphasen ist der Netzbezug).
- Preise: Bezugspreis und Einspeisevergütung, jeweils mit „gültig ab“.
- Kosten der Kreise: Mischpreis (Bezugskosten / Hausverbrauch) oder Bezugspreis.
- Ladestand: gespeichert wird je Tag der Höchststand. In vergangenen Zeiträumen zeigt die
  Batterie-Kachel diesen Höchststand (bei mehreren Tagen den Durchschnitt der Tageshöchststände),
  blass und schräg gestreift. Der HA-Import trägt ihn für frühere Tage nach.
- Werte mit Vorzeichen werden in getrennte Zähler integriert (`grid_import`/`grid_export`,
  `bat_discharge`/`bat_charge`).

## Alarme

Je Kreis (Einrichtung → Kreise) und je Gruppe lässt sich eine Schwelle in W setzen. Liegt die
Live-Leistung darüber, beginnt ein Alarm; er endet mit dem ersten Wert, der nicht mehr darüber
liegt. Eine Überschreitung ergibt einen Eintrag, egal wie lange sie dauert, mit Beginn, Ende,
Schwelle, Wert bei Alarm, Höchstwert und Überschreitung. Geprüft wird im Server bei jeder
Messung, auch ohne offene Seite. Laufende Alarme stehen oben auf der Seite und im Tab-Titel;
Browser-Benachrichtigungen gibt es nur über https oder localhost.

**Push aufs Handy** (Einstellungen → Push): über die App [ntfy](https://ntfy.sh) (Android/iOS).
Adresse des Themas eintragen, z. B. `https://ntfy.sh/energie-<zufall>`, und dasselbe Thema in
der App abonnieren. Auf ntfy.sh liest jeder mit, der den Themennamen kennt, daher einen
zufälligen Namen nehmen oder einen eigenen ntfy-Server (dann optional mit Zugangstoken).
Gesendet wird einmal je Alarm, beim Überschreiten.

- **Alarm erst nach X Sekunden** (Einstellungen → Alarme, Standard 60 s, 0 = sofort): Der Wert
  muss so lange ununterbrochen über der Schwelle liegen. Kurze Spitzen lösen nichts aus; als
  Beginn gilt trotzdem der erste Wert über der Schwelle.
- **Entwarnung** (Einstellungen → Push): Endet ein Alarm, kommt eine Entwarnung. Sie ersetzt
  die Warnung auf dem Handy (ntfy-Sequenz-ID; braucht einen ntfy-Server ab 2.16 und die
  Android-App ab 1.22.2 oder die ntfy-Web-App; die iOS-App ist in der ntfy-Doku dafür nicht
  aufgeführt, dort kommen beide Meldungen. Zum Trennen „Entwarnung ersetzt die Warnung“ aus). Beides lässt sich abschalten.
  Jeder Alarm hat seine eigene Sequenz: Die Entwarnung ersetzt nur die Warnung desselben
  Alarms, ein späterer Alarm derselben Quelle erscheint als neue Meldung mit Ton.
- **Ruhezeit** (von/bis, darf über Mitternacht gehen): In dieser Zeit wird nichts gesendet.
  Auf Wunsch kommen die verpassten Meldungen danach als eine Sammelmeldung (höchstens 50
  gemerkt, 15 Zeilen im Text).
- **Berichte**: Tages- (gestern), Wochen- (Vorwoche Mo–So) und Monatsbericht (Vormonat)
  sowie der **aktuelle Stand** (heutiger Tag bis zur eingestellten Uhrzeit, jeden Tag, z. B.
  um 12 Uhr), einzeln einschaltbar, ab einer einstellbaren Uhrzeit, je Zeitraum einmal. Ein neu
  eingeschalteter Bericht startet mit dem nächsten Zeitraum. Läuft der Server zur Zeit nicht,
  kommt der Bericht beim nächsten Start. Der aktuelle Stand gilt schon am Tag des Einschaltens. Alle Zeilen sind beschriftet (Hausverbrauch, Kosten
  mit Netzbezug minus Einspeisung, PV-Ertrag, Autarkie, größte Verbraucher).

## Hochrechnung

Für den laufenden Monat und das laufende Jahr zeigt die Seite eine Kachel „Hochrechnung“:
Verbrauch und Kosten bis zum Ende, linear mit dem Tagesschnitt bisher. Sie erscheint erst nach
einigen Tagen im Zeitraum und nicht für Tage und freie Zeiträume.

## CSV-Export

Einstellungen → Export lädt den gewählten Zeitraum als CSV (Semikolon, Dezimalkomma, UTF-8 mit
BOM, öffnet sich direkt in Excel). Wählbar: Gruppen, Kreise, Hauptphasen, Energie (Haus, Netz,
PV, Batterie), mit oder ohne Kosten und Preis je kWh, und die Art: Summe des Zeitraums (eine
Zeile je Eintrag) oder Verlauf (eine Zeile je Zeitabschnitt wie im Diagramm). Direkt auch
über `/api/export.csv?period=…&anchor=…&parts=groups,energy&costs=1&price=1&mode=series`
(mit angemeldeter Sitzung).

## Sprache

Die Oberfläche gibt es auf Deutsch und Englisch. Gewählt wird unter Einstellungen → System →
„Sprache / Language“; die Wahl gilt für den ganzen Server, also für alle Geräte, für Push-
Nachrichten, Berichte und den CSV-Export. Die Seite lädt danach einmal neu. Namen, die du selbst
vergeben hast (Kreise, Gruppen, Konnektoren, Konten), bleiben unverändert. Der CSV-Export behält
auch auf Englisch Semikolon und Dezimalkomma, damit Excel mit deutschen Einstellungen ihn liest.

Für Entwickler: Der deutsche Text ist der Schlüssel. Englisch steht im Backend in
`energie/lang_en.py`, in der Oberfläche in `static/lang/en.js` (Vorlagen mit `{}` für eingesetzte
Werte), die Hilfe in `static/help.en.html`. `tests/test_i18n.py` schlägt fehl, wenn ein neuer
Text keine englische Fassung hat. Im Code gehen Texte außerhalb des DOM (Diagrammnamen,
`confirm`, Benachrichtigungen) durch `t()` aus `static/i18n.js`; alles im DOM übersetzt die
Seite selbst.

## Anlage, Kalender, Neustart, Info

- **Hilfe** (Knopf „?“ neben dem Zahnrad): Anleitung, Glossar und FAQ, geladen aus
  `static/help.html` (englisch `static/help.en.html`). Neue Funktionen bitte in beiden eintragen.
- **Installierte Anlage** (Einstellungen → Quellen): PV-Leistung in kWp und Batteriekapazität in
  kWh. Die PV-Kachel zeigt dann den spezifischen Ertrag (kWh je kWp), die Batterie-Kachel die
  Kapazität und die Zyklen (entladene kWh geteilt durch Kapazität), der PV-Bericht den Ertrag je
  kWp.
- **Energiefluss:** Live-Werte gibt es nur für den heutigen Tag, dort schaltet „Live / Zeitraum“
  um. Jeder andere Tag, Monat, Jahr und Zeitraum zeigt seine kWh, der Umschalter ist dann
  ausgeblendet. Die Batterie-Kachel hat in beiden Ansichten dieselbe Größe.
- **Kalender** des frei gewählten Zeitraums: Samstag und Sonntag sind hell hinterlegt,
  gesetzliche Feiertage rot (Name als Tooltip). Das Bundesland steht unter Einstellungen → System
  („Nur bundesweite Feiertage“ ist die Vorgabe). Regional nur teilweise geltende Tage, etwa
  Mariä Himmelfahrt in Bayern, fehlen.
- **Server neu starten** (Einstellungen → System): startet das Programm mit denselben
  Einstellungen neu. Die Seite lädt danach selbst neu. Setzt man `ENERGIE_PIDFILE`, schreibt der
  Server seine Prozess-Nr. nach jedem Start in diese Datei (`data\start-live.ps1` tut das).
- **Info** (Einstellungen → Info): Version, letzte Änderung (neueste Quelldatei), Autor, Lizenz
  (mit Link auf den Lizenztext), Python-Version und Prozess-Nr. (PID).
  Version, Autor und Lizenz stehen in `energie/about.py`.
- **Batterie lädt mehr als sie abgibt:** Das ist normal. Gemessen wird auf der Wechselstromseite,
  und jede Ladung und Entladung verliert etwas im Wechselrichter und in der Batterie, dazu
  kommt der Eigenverbrauch der Batterie. Ein Verhältnis Entladen zu Laden von 80 bis 90 % über
  einen Monat ist ein üblicher Wirkungsgrad. Der Monatswechsel kann höchstens eine Kapazität
  ausmachen. Der **Wirkungsgrad** (entladen ÷ geladen) steht in der Batterie-Kachel, aber nur für
  Zeiträume ab 7 Tagen mit mindestens 5 kWh Ladung: bei einem einzelnen Tag verfälscht der
  Ladestand zu Beginn und Ende den Wert, sonst steht dort „–“.
- **Kennzahlen unter PV und Batterie:** „kWh/kWp“ ist der spezifische Ertrag (PV-Ertrag im
  Zeitraum geteilt durch die installierte Leistung, zum Vergleich von Anlagen und Monaten).
  „Zyklen“ sind die entladenen kWh im Zeitraum geteilt durch die Kapazität. Beides rechnet die
  App aus den Leistungswerten, die sie selbst zu kWh aufsummiert.

## Rechnername (mDNS)

Der Server meldet sich im Heimnetz als `<Name>.local` (Standard `EnergyMonitor`, also z. B.
`http://EnergyMonitor.local:8097`). Der Name ist unter Einstellungen → System änderbar und gilt
sofort. Das ist ein kleiner Responder in der Standardbibliothek (UDP 5353, nur IPv4-A-Antwort,
kein Dienst-Eintrag). Windows, macOS, Linux mit Avahi/systemd-resolved und Android lösen
`.local` darüber auf. Unter Windows muss die Firewall UDP 5353 eingehend für Python zulassen,
auf der Linux-VM darf kein anderer Dienst den Port exklusiv belegen.

**Selbstschutz:** Einmal pro Minute fragt der Server seinen eigenen Namen wie ein Client im Netz
ab. Kommt keine Antwort oder eine andere Adresse als die des Rechners (z. B. nach
Netzwechsel/Ruhezustand), startet er sich neu, höchstens 3-mal hintereinander. Der Zähler steht
in der Umgebungsvariable `ENERGIE_MDNS_RESTARTS` und bleibt über den Neustart erhalten. Sobald der
Name wieder auflösbar ist, wird er auf 0 gesetzt. Nach dem dritten erfolglosen Neustart bleibt
eine Fehlermeldung im Log, weitere Neustarts gibt es nicht.

## Auto-Update aus GitHub

Einstellungen → System → „Auto-Update aus GitHub“: Repo (`besitzer/name`), Zugriffstoken und der
Schalter „Automatisch aktualisieren“. Optional „Auch Release Candidates“ (Tags wie `v1.0.0-rc1`).

- **Auslöser ist ein GitHub-Release** (Tag `vX.Y.Z`), nicht ein Push auf den Hauptzweig. Der Server
  fragt im gewählten Abstand die Release-Liste ab (1 mal am Tag bis jede Minute, Standard jede
  Stunde; mit ETag, das zählt nicht gegen das Abruf-Limit). „Jetzt prüfen“ fragt sofort, nach dem
  Speichern der Einstellungen prüft er innerhalb einer Minute, und nach einem Fehler versucht er es
  anfangs schon nach etwa 5 Minuten erneut (bei kürzerem Abstand nach diesem). Er schaut dafür
  minütlich nach, es kann also bis zu eine Minute länger dauern.
- **Das Token** braucht nur Lesezugriff auf dieses eine Repo (Fine-grained Token: Repository
  „Contents: Read-only“ und „Metadata: Read-only“). Es liegt in der Datenbank, wird nie angezeigt
  und geht nur an `api.github.com`.
- **Ablauf:** Archiv laden → in einem Zwischenordner prüfen (Dateien, `VERSION` in
  `energie/about.py` muss zum Tag passen, Syntax, Importtest) → Programmdateien tauschen →
  Neustart. `data/`, `config.json`, `venv/`, `releases/` und `state.json` bleiben unberührt, ebenso jede Datenbank im
  Programmordner (`*.db`, `*.db-wal`, `*.db-shm`, `*.db.*`, ebenso `*.sqlite` und `*.sqlite3`),
  der Ordner `backups/` und die in der Konfiguration eingestellten Pfade für Datenbank und
  Sicherung. Eine Datenbank in einem Unterordner schützt nur ihr eingestellter Pfad. Liegt ein
  Datenpfad im Ordner `.update` oder in einem Ordner, den das Release selbst mitbringt (etwa
  `energie/`), bricht das Update mit einer Meldung ab. Punkt-Dateien des Repos
  (`.github` usw.) werden nicht installiert.
- **Wichtig bei 0.9.1-rc1:** Diese Fassung schützt nur `data/`, `config.json` und `venv/`. Liegt
  die Datenbank (Standard: `energie.db` neben `app.py`) woanders, verschiebt das Update **von
  dieser Fassung aus** sie in `.update/backup/`, und es startet mit einer leeren Datenbank.
  Vor dem Update auf die nächste Fassung die Datenbank nach `data/` legen und in `config.json`
  `"db_path": "data/energie.db"` eintragen (Server vorher beenden, auch `-wal` und `-shm`
  mitnehmen). Die alten Daten einer verunglückten Aktualisierung liegen noch in
  `.update/backup/`; das nächste Update legt diesen Ordner als `.update/backup-rest-<Zeit>` beiseite,
  statt ihn zu löschen.
- **Getauscht** wird, was das Release mitbringt, plus die bekannten Programmnamen (`app.py`,
  `energie/`, `static/`, `docs/` …). Andere Einträge im Programmordner, etwa ein dort
  angelegter Ordner, bleiben liegen. Ein Backup eines früheren Tauschs überschreibt das Update
  nie: Ein Rest eines gescheiterten Tauschs wird zuerst zurückgespielt, gelingt das nicht, bleibt
  das Backup liegen und das Update bricht ab. Vor dem ersten Verschieben für das neue Release
  prüft das Update dann die Rechte (ein Ordner, in den der Dienstbenutzer nicht schreiben darf,
  lässt sich nicht verschieben); scheitert das, bricht es ab, ohne dass das neue Release etwas
  verändert hat. Plan und Stand des Tauschs stehen in `.update/swap.json`. Das Backup der
  vorletzten, schon bestätigten Fassung löscht das Update beim nächsten Tausch; lässt es sich nicht
  löschen (etwa wegen eines Ordners von root darin), legt es den Rest als
  `.update/backup-rest-<Zeit>` beiseite und macht weiter. Solche Ordner räumt das Update nie
  selbst weg; sie dürfen von Hand gelöscht werden, sobald klar ist, dass nichts Wichtiges darin
  liegt.
- **Rückfall:** Die alte Fassung liegt in `.update/backup`. Startet die neue nicht stabil
  (mehr als zwei Starts ohne Bestätigung) oder antwortet sie 3 Minuten nach dem Start nicht auf
  `/api/health`, stellt der Server die alte wieder her. Das Release wird dann nicht noch einmal
  versucht, oben erscheint eine Warnung. Ein neueres Release wird wieder versucht. Das gilt auch,
  wenn schon der Dateitausch scheitert. Ist dabei sogar der Rückweg nicht vollständig gelungen,
  steht in der Warnung „Programm unvollständig“, und die Reste der alten Fassung liegen in
  `.update/backup`. Ein gescheiterter Rückfall des Wächters wird frühestens nach 10 Minuten
  wiederholt. Ist nur der Startzähler in `.update/pending.json` unlesbar, wird neu gezählt. Lässt
  er sich nicht speichern, startet die neue Fassung trotzdem, und ein Fehler steht im Log. Solche
  Starts zählen nicht: Bleibt das so, greift der Rückfall nach Fehlstarts nicht. Dasselbe gilt
  beim Start, wenn die ganze Datei unlesbar ist; der Wächter behandelt die Fassung dann als
  unbestätigt: Antwortet sie, bestätigt er sie, sonst meldet die Seite, dass der Rückfall nicht
  möglich ist (ohne die Marke kennt er die geschützten Namen nicht). Bestätigung und Rückfall
  stehen als `"phase"` in der Marke (`confirmed` bzw. `rolled_back`), bevor aufgeräumt wird. Ein
  begonnener Rückfall steht als `rolling_back` darin: Bricht er ab, setzt der nächste Start oder der
  Wächter ihn fort, bestätigt wird die Fassung nie. Lässt sich eine Bestätigung nicht schreiben,
  bleibt alles liegen, die Seite warnt, und der Wächter versucht es erneut (die Marke dann nicht löschen). Lässt sich
  die Marke nicht löschen, gilt die Entscheidung deshalb auch nach einem Neustart; der Server räumt
  später auf, die Seite meldet es, und ein neues Update wartet so lange. Lässt sich die Marke weder
  schreiben noch löschen, entfällt der Neustart nach dem Rückfall. Startet der Server gar nicht mehr, weil `app.py` oder `energie/` fehlt (etwa nach
  einem Stromausfall mitten im Tausch), kann er sich nicht selbst helfen: die Einträge aus
  `.update/backup` von Hand in den Programmordner zurücklegen.
- **Rechte:** Der Dienstbenutzer muss in das Programmverzeichnis schreiben dürfen (auf der VM
  `/opt/energie-web` dem Benutzer `energie` gehören). Läuft der Server nicht unter systemd und
  stürzt die neue Version vor dem ersten Start ab, bleibt er aus. Der Importtest vor dem Tausch
  fängt das meiste ab.
- **Release anlegen:** `VERSION` in `energie/about.py` erhöhen, auf GitHub einen Release mit
  gleichem Tag erstellen (`VERSION = "0.9.1"` ↔ Tag `v0.9.1`; für Vorabversionen „Pre-release“
  ankreuzen).

## Datensicherung

Einmal täglich (Standard 03:00, Einstellungen → System) entsteht im Backup-Ordner eine Kopie `energie-JJJJMMTT-HHMMSS.db`, erzeugt
mit dem SQLite-Backup (auch bei laufendem Server konsistent) und mit `quick_check` geprüft.
Der Ordner ist einstellbar, auch ein Netzlaufwerk (am besten als UNC-Pfad, z. B.
`\\nas\freigabe\energie`; zugeordnete Laufwerksbuchstaben gelten nur in der eigenen
Benutzersitzung). Ohne Angabe gilt `backup_dir` der `config.json`, Standard `backups` neben
der Datenbank. Gesichert wird zuerst lokal und geprüft, dann ins Ziel kopiert. Die jüngsten 14
bleiben (einstellbar), andere Dateien im Ordner werden nie gelöscht. Verpasst
der Server die Uhrzeit, läuft die Sicherung beim nächsten Start. Schlägt sie fehl, kommt ein
Push. „Jetzt sichern“ legt sofort eine an.

Zurückspielen: Server beenden, die gewünschte Kopie über die Datenbankdatei legen, die Dateien
`<db>-wal` und `<db>-shm` löschen, Server starten. Sicherungen enthalten keine Sitzungen (nach
dem Zurückspielen neu anmelden), aber Passwörter und Notfall-Token vom Zeitpunkt der Sicherung:
Waren sie inzwischen geändert, weil jemand sie kannte, danach neu setzen. Der Backup-Ordner sollte zusätzlich auf
einem anderen Datenträger gesichert werden, sonst schützt er nicht vor einem Plattenausfall.

## Verlauf aus Home Assistant übernehmen

Wer vorher schon HA hatte, kann die Vergangenheit aus der HA-Langzeitstatistik nachtragen
(Stundenmittel aller zugeordneten Leistungssensoren: Vue-Kanäle, Netz, PV, Batterie):

```
$env:HA_TOKEN = "<Langzeit-Token aus HA → Profil → Sicherheit>"
python app.py --import-ha            # alles, was HA hat
python app.py --import-ha --since 2026-01-01
python app.py --import-ha --ha-db "X:\home-assistant_v2.db"   # ohne Token, direkt aus der Recorder-Datenbank
```

Aufrufen im Projektordner (dort liegt `app.py`), bei Bedarf mit `$env:ENERGIE_CONFIG` auf die
verwendete Konfiguration (und `$env:ENERGIE_HOME` wie beim Server). Beim Import aus der Recorder-Datenbank wird auch der Tageshöchststand
des Batterie-Ladestands übernommen.

- Die Adresse kommt aus `ha_url` in `config.json` (nur ohne `--ha-db`). Die Quellen-Zuordnung muss vorher in
  den Einstellungen stehen, denn der Import nutzt dieselben Eingänge und Vorzeichen.
- Geschrieben wird nur vor dem ersten eigenen Zählerstand, nahtlos angeschlossen. Ein
  zweiter Lauf ergänzt nur noch Älteres. Vorher wird die Datenbank als
  `<db>.vor-import-<Datum>` gesichert.
- Auflösung: Stunden. Bezug und Einspeisung derselben Stunde werden verrechnet.
- Die Kosten richten sich nach den Preisen mit „gültig ab“. Für alte Zeiträume also die
  früheren Tarife eintragen.

## Aufbau und Entwicklung

- `run.py`: Starter für die geplanten Versionsordner ([Entwurf](docs/VERSIONSORDNER.md)). Heute
  gleichwertig zu `python app.py`.
- `app.py`: Startpunkt. `energie/`: Backend (Erfassung, Speicher, Auswertung, HTTP, Alarme, Push,
  mDNS, Auto-Update), `energie/connectors/`: Konnektor-Typen und Verwaltung.
- `static/`: Oberfläche als ES-Module ohne Build, Chart.js liegt lokal unter `static/vendor/`,
  funktioniert also offline. Icons unter `static/assets/`, Logo und Banner unter `docs/brand/`.
- Tests: `python -m unittest discover -s tests -t .`, Stil: `ruff check .` und `ruff format .`
  (die Tests zum Service Worker brauchen Node und werden ohne `node` übersprungen)
- Aufbau und Regeln für Entwickler: `.claude/CLAUDE.md` (nur im Repository, nicht in Installationen),
  [docs/BACKLOG.md](docs/BACKLOG.md) (offene Punkte), [docs/ROADMAP.md](docs/ROADMAP.md) (Stand und Entscheidungen),
  [CHANGELOG.md](CHANGELOG.md).

## Hinweise

- Nur im lokalen Netz betreiben, nicht ins Internet freigeben (siehe „Anmeldung und Benutzer“).
- Die Preise sind Platzhalter (Standard 0,30 €/kWh), bitte den echten Tarif eintragen.

## Lizenz

Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, Text: [LICENSE](LICENSE) (auch im Programm
unter Einstellungen → Info → „Lizenztext lesen“). Nutzung nur mit ausdrücklicher Erlaubnis des
Urhebers, kein Kopieren, Ändern oder Weitergeben.

Fremdcode: nur Chart.js in `static/vendor` (MIT-Lizenz, voller Text im Anhang von
[LICENSE](LICENSE)). Das Backend nutzt ausschließlich die Python-Standardbibliothek, alles andere
ist selbst geschrieben.
