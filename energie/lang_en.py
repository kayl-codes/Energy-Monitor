# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Englische Texte für alles, was der Server selbst formuliert.

Schlüssel ist der deutsche Wortlaut, wie er im Code steht. `{}` ist ein Platzhalter für einen
eingesetzten Wert; die englische Fassung muss die Platzhalter in gleicher Reihenfolge enthalten.
`tests/test_i18n.py` prüft, dass jeder deutsche Text im Backend hier vorkommt.
"""

EN = {
    # ---------------------------------------------------------------- Allgemein
    "Alle Rechte vorbehalten (proprietär)": "All rights reserved (proprietary)",
    "nicht gefunden": "not found",
    "Kanal-Schlüssel {} kommt doppelt vor": "channel key {} occurs twice",
    "Kanal-Schlüssel {} muss in Anführungszeichen stehen": "channel key {} must be written in quotes",
    "Kanal-Schlüssel {} ist für Quellen oder Gruppen reserviert": "channel key {} is reserved for sources or groups",
    "Anfrage zu groß": "Request too large",
    "JSON-Objekt erwartet": "JSON object expected",
    "ungültiges JSON": "invalid JSON",
    "ungültige Content-Length": "invalid Content-Length",
    "Datenbankfehler, Einzelheiten stehen im Server-Log": "Database error, details are in the server log",
    "Interner Fehler, Einzelheiten stehen im Server-Log": "Internal error, details are in the server log",
    "Sicherungskopie bleibt im Modus {}": "Backup copy stays in mode {}",
    "Feld '{}' fehlt oder hat den falschen Typ": "Field '{}' is missing or has the wrong type",
    "Unbekannter Kanal: {}": "Unknown channel: {}",
    "Zeitraum liegt in der Zukunft": "The period lies in the future",
    "Zeitraum muss day, month, year oder range sein": "Period must be day, month, year or range",
    "Das Enddatum darf nicht vor dem Anfang liegen": "The end date must not be before the start",
    "Der Zeitraum darf höchstens 10 Jahre umfassen": "The period may span at most 10 years",
    "Ungültiges Datum, erwartet JJJJ-MM-TT": "Invalid date, expected YYYY-MM-DD",
    "Unbekannte Sprache": "Unknown language",
    # ---------------------------------------------------------------- Anmeldung
    "Name oder Passwort falsch": "Wrong name or password",
    "Mindestens ein Admin-Konto muss bleiben": "At least one admin account must remain",
    "Konto nicht gefunden": "Account not found",
    "Die Ersteinrichtung ist bereits erfolgt": "The initial setup has already been done",
    "Einrichtungscode falsch (steht im Protokoll des Servers)": (
        "Wrong setup code (shown in the server log)"
    ),
    "Es ist kein Notfall-Token eingerichtet. Passwort auf dem Server zurücksetzen (README).": (
        "No emergency token is set up. Reset the password on the server (see README)."
    ),
    "Name: 1 bis 32 Zeichen, Buchstaben, Ziffern, Leerzeichen und . _ -": (
        "Name: 1 to 32 characters, letters, digits, spaces and . _ -"
    ),
    "{}: ungültige Zeichen": "{}: invalid characters",
    "{}: Text erwartet": "{}: text expected",
    "{}: Platzhalter für Version oder Dateiliste fehlt": (
        "{}: placeholder for version or file list missing"
    ),
    "nicht unterstützte Kostenparameter": "unsupported cost parameters",
    "unerwartete Länge von Salz oder Prüfsumme": "unexpected length of salt or checksum",
    "Passwort": "Password",
    "Notfall-Token": "Emergency token",
    "Einrichtungscode": "Setup code",
    "Berechtigung": "Permission",
    "Der Server ist gerade ausgelastet, bitte gleich noch einmal versuchen": (
        "The server is busy, please try again in a moment"
    ),
    "Die Passwortprüfung ist auf diesem Server nicht möglich": (
        "Password checking is not possible on this server"
    ),
    "Das Konto wurde inzwischen geändert, bitte erneut versuchen": (
        "The account was changed in the meantime, please try again"
    ),
    "Passwort: {} bis {} Zeichen": "Password: {} to {} characters",
    "Unbekannte Berechtigungsstufe": "Unknown permission level",
    "Diesen Namen gibt es schon": "This name already exists",
    "Aktuelles Passwort falsch": "Current password is wrong",
    "Notfall-Token falsch": "Wrong emergency token",
    "Das eigene Konto kann nicht gelöscht werden": "You cannot delete your own account",
    "Zu viele Fehlversuche, bitte {} min warten": "Too many failed attempts, please wait {} min",
    "Anmeldung erforderlich": "Login required",
    "Dafür sind Administrator-Rechte nötig": "This requires administrator rights",
    "Anfrage von einer fremden Seite abgelehnt": "Request from a foreign site rejected",
    # ---------------------------------------------------------------- Einstellungen
    "Preis muss eine Zahl ab 0 sein": "Price must be a number from 0",
    "Preis fehlt": "Price is missing",
    "Alarmschwelle muss eine Zahl über 0 W sein": "Alarm threshold must be a number above 0 W",
    "Preisart muss import oder export sein": "Price kind must be import or export",
    "Preisart muss mixed oder import sein": "Price mode must be mixed or import",
    "Lage der Hauptwandler muss sub oder grid sein": "Main CT position must be sub or grid",
    "Gruppenname fehlt": "Group name is missing",
    "Mindestens ein bekannter Kreis muss gewählt sein": "At least one known circuit must be selected",
    "Spalte ist keine Zeichenkette": "Column is not a text value",
    "Konnektoren sind hier nicht verfügbar": "Connectors are not available here",
    "Auto-Update ist hier nicht verfügbar": "Auto-update is not available here",
    "Neustart ist hier nicht verfügbar": "Restart is not available here",
    "Backup ist nicht eingerichtet": "Backup is not set up",
    "Backup fehlgeschlagen": "Backup failed",
    "Backup fehlgeschlagen: {}": "Backup failed: {}",
    "Senden fehlgeschlagen: {}": "Sending failed: {}",
    "Keine Push-Adresse eingestellt": "No push address set",
    "Test vom Energy Monitor": "Test from Energy Monitor",
    "So sehen Alarme auf dem Handy aus.": "This is what alarms look like on the phone.",
    "Unbekanntes Bundesland": "Unknown federal state",
    "Der Proxy-Schalter kann nur an oder aus sein": "The proxy switch can only be on or off",
    "Kreise und Hauptphasen": "Circuits and main phases",
    "Unbekannter Konnektor für die Kreise": "Unknown connector for the circuits",
    "Wird in den Quellen verwendet ({}). Dort zuerst entfernen.": (
        "Used in the sources ({}). Remove it there first."
    ),
    "Höchstens {} Reihen gleichzeitig": "At most {} series at a time",
    "Ungültige Reihe oder Farbplatz": "Invalid series or color slot",
    "Jeder Farbplatz darf nur einmal vergeben sein": "Each color slot may be used only once",
    "Ingest ist nicht konfiguriert": "Ingest is not configured",
    "Quelle ist nicht 'push'": "Source is not 'push'",
    "Hauptphasen sind fest und können nicht bearbeitet werden": (
        "Main phases are fixed and cannot be edited"
    ),
    "Name darf nicht leer sein": "Name must not be empty",
    "Phase muss L1, L2, L3 oder leer sein": "Phase must be L1, L2, L3 or empty",
    "Der letzte Preis kann nicht gelöscht werden": "The last price cannot be deleted",
    "Verzögerung: 0 bis {} Sekunden": "Delay: 0 to {} seconds",
    "Verzögerung muss eine ganze Zahl in Sekunden sein": "Delay must be a whole number of seconds",
    "Mindestens ein bekannter Bereich muss gewählt sein": "At least one known section must be selected",
    "Art muss summary oder series sein": "Mode must be summary or series",
    "Rechnername: Buchstaben, Ziffern und Bindestrich, nicht am Anfang oder Ende": (
        "Host name: letters, digits and hyphen, not at the start or end"
    ),
    "Batteriekapazität (kWh)": "Battery capacity (kWh)",
    "PV-Leistung (kWp)": "PV power (kWp)",
    "Quelle '{}': höchstens {} Eingänge": "Source '{}': at most {} inputs",
    "Ladestand: nur ein Eingang möglich": "State of charge: only one input possible",
    "Quellen müssen ein Objekt sein": "Sources must be an object",
    "Quelle '{}': ungültiger Eingang": "Source '{}': invalid input",
    "Quelle '{}' ist ungültig": "Source '{}' is invalid",
    "{}: größer 0 und höchstens {}": "{}: greater than 0 and at most {}",
    "{}: Zahl erwartet": "{}: number expected",
    "Quelle 'ha' braucht einen Token in der Umgebungsvariable {}": (
        "Source 'ha' needs a token in the environment variable {}"
    ),
    # ---------------------------------------------------------------- Backup
    "Backup: Uhrzeit im Format HH:MM erwartet": "Backup: time in the format HH:MM expected",
    "Backup-Ordner: vollständiger Pfad, z. B. D:\\Sicherung oder \\\\nas\\freigabe\\energie": (
        "Backup folder: full path, e.g. D:\\Backup or \\\\nas\\share\\energy"
    ),
    "Backup: Anzahl muss eine ganze Zahl sein": "Backup: count must be a whole number",
    "Backup: Anzahl 1 bis {}": "Backup: count 1 to {}",
    "Backup-Prüfung fehlgeschlagen (quick_check)": "Backup check failed (quick_check)",
    "Backup-Ordner nicht beschreibbar: {}": "Backup folder not writable: {}",
    "Kopie ins Ziel unvollständig": "Copy to the target is incomplete",
    # ---------------------------------------------------------------- Konnektoren allgemein
    "Wechselrichter": "Inverter",
    "Batterie": "Battery",
    "Energy Meter": "Energy meter",
    "Gerät": "Device",
    "Smart-Home-Zentrale": "Smart home hub",
    "Adresse: Rechnername oder IP, z. B. {}": "Address: host name or IP, e.g. {}",
    "Unbekannter Konnektor-Typ": "Unknown connector type",
    "Der Typ lässt sich nachträglich nicht ändern": "The type cannot be changed afterwards",
    "Name: 1 bis {} Zeichen": "Name: 1 to {} characters",
    "Abfrage-Intervall: {} bis {} Sekunden": "Poll interval: {} to {} seconds",
    "Abfrage-Intervall muss eine ganze Zahl sein": "Poll interval must be a whole number",
    "Unbekannter Konnektor": "Unknown connector",
    "Unerwarteter Fehler, siehe Protokoll": "Unexpected error, see the log",
    "Höchstens {} Konnektoren": "At most {} connectors",
    # ---------------------------------------------------------------- Deye
    "Deye Hybrid-Wechselrichter (Solarman-Logger oder RS485-Gateway)": (
        "Deye hybrid inverter (Solarman logger or RS485 gateway)"
    ),
    "Liest den Wechselrichter über den WLAN-Logger-Stick (Solarman, Port 8899) oder über ein RS485-Gateway am RS485-Anschluss (Modbus TCP oder RTU über TCP, Port 502). Werte: pv (Summe), pv1, pv2 (Hochvolt-Modelle auch pv3, pv4), battery (Entladen positiv, Laden negativ), soc, battery_voltage, grid (Bezug positiv, Einspeisung negativ) und load. Die Seriennummer des Loggers (nur beim Solarman-Logger nötig) steht auf dem Stick. Der Logger lässt nur eine Verbindung gleichzeitig zu. Die Vorzeichen folgen der Gerätebeschreibung; stimmt eines nicht, in den Quellen „Vorzeichen umkehren“ wählen.": (
        "Reads the inverter through the Wi-Fi logger stick (Solarman, port 8899) or through an RS485 gateway on the RS485 port (Modbus TCP or RTU over TCP, port 502). Values: pv (sum), pv1, pv2 (high-voltage models also pv3, pv4), battery (discharging positive, charging negative), soc, battery_voltage, grid (import positive, export negative) and load. The logger's serial number (only needed for the Solarman logger) is printed on the stick. The logger allows only one connection at a time. Signs follow the device description; if one is wrong, choose “Invert sign” in the sources."
    ),
    "RS485-Gateway: Modbus RTU über TCP (Port 502)": "RS485 gateway: Modbus RTU over TCP (port 502)",
    "Seriennummer des Loggers: nur die zehn Ziffern des Sticks (z. B. 2712345678). Eine Nummer mit Buchstaben wie „D…“ gehört zu einem Logger, der das Solarman-V5-Protokoll lokal vermutlich nicht anbietet": (
        "Logger serial number: only the ten digits of the stick (e.g. 2712345678). A number with letters such as “D…” belongs to a logger that probably does not offer the Solarman V5 protocol locally"
    ),
    "Seriennummer des Loggers: nur Ziffern, höchstens 10 und nicht über 4294967295": (
        "Logger serial number: digits only, at most 10 and not above 4294967295"
    ),
    "Neuere Logger mit „D“ in der Seriennummer (Modul DYDA_WiBLE) bieten Solarman lokal vermutlich nicht an; dann ein RS485-Gateway nehmen. „Modbus TCP“: das Gateway wandelt selbst. „RTU über TCP“: das Gateway reicht die Bytes unverändert durch.": (
        "Newer loggers with “D” in the serial number (module DYDA_WiBLE) probably do not offer Solarman locally; use an RS485 gateway then. “Modbus TCP”: the gateway converts by itself. “RTU over TCP”: the gateway passes the bytes through unchanged."
    ),
    "IP-Adresse des Loggers oder Gateways": "IP address of the logger or gateway",
    "Im Router unter den verbundenen Geräten (Logger oft „Solarman“ oder „LSW3“). Ein anderer Port steht hinter einem Doppelpunkt, z. B. 192.168.0.50:8502.": (
        "In the router under the connected devices (logger often “Solarman” or “LSW3”). A different port goes after a colon, e.g. 192.168.0.50:8502."
    ),
    "Seriennummer des Loggers (nur Solarman-Logger)": "Logger serial number (Solarman logger only)",
    "Die zehnstellige Nummer auf dem Logger-Stick, nicht die des Wechselrichters. Eine Nummer mit Buchstaben (z. B. „D…“) funktioniert nicht. Beim Gateway leer lassen.": (
        "The ten-digit number on the logger stick, not the inverter's. A number with letters (e.g. “D…”) does not work. Leave empty for the gateway."
    ),
    "Wechselrichter meldet Modbus-Fehler {}": "Inverter reports Modbus error {}",
    "Prüfsummenfehler in der Antwort des Wechselrichters": "Checksum error in the inverter's reply",
    "Ungültige Antwort des Loggers (Rahmen zu lang)": "Invalid reply from the logger (frame too long)",
    "Das Gateway hat die Verbindung beendet": "The gateway closed the connection",
    "Register nicht belegt": "Register not in use",
    "Keine Antwort vom Logger (Adresse, Seriennummer prüfen; läuft sonst noch ein Zugriff?)": (
        "No reply from the logger (check address and serial number; is another access running?)"
    ),
    "Keine Antwort vom Gateway (Adresse, Baudrate und Modbus-Adresse prüfen)": (
        "No reply from the gateway (check address, baud rate and Modbus address)"
    ),
    "Der Logger hat die Verbindung beendet": "The logger closed the connection",
    # ---------------------------------------------------------------- ESPHome Vue
    "Liest die Kreise und Hauptphasen direkt vom Vue, ohne Home Assistant. Im Vue muss in der ESPHome-Konfiguration `web_server:` aktiv sein. Werte: c01 bis c16 und main_l1 bis main_l3. Unter Quellen wählst du dann, dass die Vue-Werte von diesem Konnektor kommen.": (
        "Reads the circuits and main phases directly from the Vue, without Home Assistant. `web_server:` must be active in the Vue's ESPHome configuration. Values: c01 to c16 and main_l1 to main_l3. Under Sources you then choose that the Vue values come from this connector."
    ),
    "{}: genau ein {} für die Nummer, z. B. {}": "{}: exactly one {} for the number, e.g. {}",
    "Rechnername oder IP-Adresse. Wird der Name nicht gefunden, die IP eintragen.": (
        "Host name or IP address. If the name is not found, enter the IP."
    ),
    "Nur nötig, wenn im web_server ein `auth:` eingestellt ist.": (
        "Only needed if `auth:` is set in the web_server."
    ),
    "Name des Leistungssensors in ESPHome, {} steht für die Kreisnummer 1 bis 16.": (
        "Name of the power sensor in ESPHome, {} stands for the circuit number 1 to 16."
    ),
    "{} steht für 1 bis 3 (L1 bis L3).": "{} stands for 1 to 3 (L1 to L3).",
    "Sensor '{}' nicht gefunden": "Sensor '{}' not found",
    "Der Vue antwortet mit HTTP {}": "The Vue answers with HTTP {}",
    "Die Antwort des Vue ist kein JSON": "The Vue's reply is not JSON",
    "Anmeldung abgelehnt (Benutzer und Passwort prüfen)": "Login rejected (check user and password)",
    # ---------------------------------------------------------------- Home Assistant
    "Liest Sensoren aus Home Assistant. Pro Wert einen Namen und die Entität eintragen, z. B. sensor.sma_energy_meter_grid_power. Dazu ein langlebiges Zugriffstoken aus dem Profil in Home Assistant. Der Wert wird so übernommen, wie HA ihn meldet (Vorzeichen und Einheit bleiben, der Faktor rechnet z. B. kW in W um).": (
        "Reads sensors from Home Assistant. Enter a name and the entity for each value, e.g. sensor.sma_energy_meter_grid_power. Also a long-lived access token from the profile in Home Assistant. The value is taken as HA reports it (sign and unit stay, the factor converts e.g. kW to W)."
    ),
    "Adresse von Home Assistant": "Address of Home Assistant",
    "Entität": "Entity",
    "Eine Entität je Zeile. Faktor 1 lässt den Wert unverändert.": (
        "One entity per row. Factor 1 leaves the value unchanged."
    ),
    "Zugriffstoken fehlt": "Access token is missing",
    "Mindestens 1, höchstens {} Werte eintragen": "Enter at least 1 and at most {} values",
    "Wert '{}': Entität wie sensor.name erwartet": "Value '{}': entity like sensor.name expected",
    "Home Assistant antwortet mit HTTP {}": "Home Assistant answers with HTTP {}",
    "Die Antwort ist kein JSON": "The reply is not JSON",
    "'{}' nicht gefunden": "'{}' not found",
    "Home Assistant lehnt das Token ab (Token prüfen)": "Home Assistant rejects the token (check the token)",
    "'{}' ist {}": "'{}' is {}",
    "keine Zahl: {}": "not a number: {}",
    # ---------------------------------------------------------------- HTTP/JSON
    "Ruft eine Adresse im Heimnetz ab und liest Zahlen aus der JSON-Antwort, z. B. Shelly oder die lokale API einer Batterie.": (
        "Fetches an address on the home network and reads numbers from the JSON reply, e.g. Shelly or the local API of a battery."
    ),
    "Pfad z. B. apower oder meters[0].power. Faktor 1000 rechnet kW in W um. Die Einheit (W, kWh, %) ist optional; mit ihr schlägt die Quellen-Auswahl nur passende Werte vor.": (
        "Path e.g. apower or meters[0].power. Factor 1000 converts kW to W. The unit (W, kWh, %) is optional; with it the source selection only suggests matching values."
    ),
    "Ungültiger Wert": "Invalid value",
    "Wertname '{}': nur a–z, 0–9 und _, höchstens 32 Zeichen": (
        "Value name '{}': only a–z, 0–9 and _, at most 32 characters"
    ),
    "Wert '{}': Pfad fehlt": "Value '{}': path is missing",
    "Wert '{}': Faktor muss eine Zahl ungleich 0 sein": "Value '{}': factor must be a number other than 0",
    "Wert '{}': Einheit höchstens {} Zeichen": "Value '{}': unit at most {} characters",
    "Adresse muss mit http:// oder https:// beginnen": "Address must start with http:// or https://",
    "Antwort ist zu groß": "Reply is too large",
    "'{}' nicht in der Antwort": "'{}' not in the reply",
    "Das Gerät antwortet mit HTTP {}": "The device answers with HTTP {}",
    # ---------------------------------------------------------------- SMA Energy Meter
    "Liest den Zähler per Multicast, ohne Anmeldung. Werte: grid (Bezug positiv, Einspeisung negativ), consume, supply und l1, l2, l3. Der Rechner muss im selben Netz wie der Zähler sein. Unter Windows UDP 9522 eingehend in der Firewall für Python zulassen.": (
        "Reads the meter by multicast, without login. Values: grid (import positive, export negative), consume, supply and l1, l2, l3. The computer must be on the same network as the meter. On Windows allow incoming UDP 9522 in the firewall for Python."
    ),
    "Nur nötig, wenn mehrere Zähler im Netz senden. Leer = der erste gefundene.": (
        "Only needed if several meters transmit on the network. Empty = the first one found."
    ),
    "Nur bei mehreren Netzwerkkarten (z. B. VPN), wenn nichts empfangen wird.": (
        "Only with several network cards (e.g. VPN), if nothing is received."
    ),
    "Kein Paket vom Energy Meter empfangen (Netz, Firewall UDP 9522, Seriennummer prüfen)": (
        "No packet received from the Energy Meter (check network, firewall UDP 9522, serial number)"
    ),
    "Seriennummer: nur Ziffern": "Serial number: digits only",
    "Das Paket enthält keine Leistungswerte": "The packet contains no power values",
    "Multicast nicht möglich: {}": "Multicast not possible: {}",
    "Netzwerkadresse: IPv4-Adresse erwartet": "Network address: IPv4 address expected",
    # ---------------------------------------------------------------- sonnenBatterie
    "Liest die sonnenBatterie im Heimnetz über /api/v2/status. Werte: battery (Entladen positiv, Laden negativ), soc (nutzbarer Ladestand in %), soc_total, grid (Bezug positiv), pv, consumption sowie Netzfrequenz, Spannungen und Restenergie. Die lokale Schnittstelle muss in der Batterie freigegeben sein.": (
        "Reads the sonnenBatterie on the home network via /api/v2/status. Values: battery (discharging positive, charging negative), soc (usable state of charge in %), soc_total, grid (import positive), pv, consumption as well as grid frequency, voltages and remaining energy. The local interface must be enabled in the battery."
    ),
    "Adresse der Batterie": "Address of the battery",
    "IP-Adresse oder Rechnername der Batterie.": "IP address or host name of the battery.",
    "Nur nötig, wenn die Batterie „Unauthorized“ meldet. Den Token gibt es im Portal der Batterie.": (
        "Only needed if the battery reports “Unauthorized”. The token is in the battery's portal."
    ),
    "Unerwartete Antwort der Batterie": "Unexpected reply from the battery",
    "Die Antwort enthält keine Messwerte (ist das eine sonnenBatterie?)": (
        "The reply contains no measured values (is this a sonnenBatterie?)"
    ),
    "Die Batterie antwortet mit HTTP {}": "The battery answers with HTTP {}",
    "'{}' fehlt in der Antwort": "'{}' is missing in the reply",
    # ---------------------------------------------------------------- Home-Assistant-Import
    "Kein Token: Umgebungsvariable {} setzen oder --ha-db mit der Recorder-Datenbank angeben": (
        "No token: set the environment variable {} or give --ha-db with the recorder database"
    ),
    "Kein WebSocket von HA: {}": "No WebSocket from HA: {}",
    "HA hat die Verbindung beendet": "HA closed the connection",
    "HA hat die Verbindung geschlossen": "HA closed the connection",
    "Unerwartete Antwort von HA: {}": "Unexpected reply from HA: {}",
    "unbekannter Fehler": "unknown error",
    # ---------------------------------------------------------------- mDNS
    "{} ist im Netz nicht auflösbar. Automatischer Neustart {} von {}.": (
        "{} cannot be resolved on the network. Automatic restart {} of {}."
    ),
    "{} ist im Netz nicht auflösbar, auch nach {} automatischen Neustarts. Die Seite bleibt über die IP-Adresse erreichbar.": (
        "{} cannot be resolved on the network, even after {} automatic restarts. The page stays reachable via the IP address."
    ),
    "Paket zu kurz": "Packet too short",
    "Ungültiger Verweis": "Invalid pointer",
    # ---------------------------------------------------------------- Push, Berichte
    "Alarm {}": "Alarm {}",
    "Entwarnung {}": "All clear {}",
    "{}, Schwelle {}": "{}, threshold {}",
    "Wieder unter {} nach {}, Höchstwert {}": "Back below {} after {}, peak {}",
    "{} Meldung{} aus der Ruhezeit": "{} message{} from quiet hours",
    "… {} ältere Meldungen": "… {} older messages",
    "Am Ende der Adresse fehlt das Thema (Buchstaben, Ziffern, - und _)": (
        "The topic is missing at the end of the address (letters, digits, - and _)"
    ),
    "{}: Uhrzeit im Format HH:MM erwartet": "{}: time in the format HH:MM expected",
    "Ruhezeit ab": "Quiet hours from",
    "Ruhezeit bis": "Quiet hours until",
    "Berichte": "Reports",
    "Tagesbericht {} {}": "Daily report {} {}",
    "Wochenbericht {}–{}": "Weekly report {}–{}",
    "Monatsbericht {} {}": "Monthly report {} {}",
    "Aktueller Stand {} {} {} Uhr": "Current status {} {} {}",
    "Hausverbrauch: {} kWh": "House consumption: {} kWh",
    "Kosten: {} (Netzbezug {} minus Einspeisung {})": "Cost: {} (grid import {} minus feed-in {})",
    "PV-Ertrag: {} kWh{}": "PV yield: {} kWh{}",
    "Autarkie: {} %": "Self-sufficiency: {} %",
    "Netzbezug: {} kWh · Einspeisung: {} kWh": "Grid import: {} kWh · Feed-in: {} kWh",
    "Verbrauch (Summe der Hauptphasen): {} kWh": "Consumption (sum of the main phases): {} kWh",
    "Kosten: {}": "Cost: {}",
    "Größte Verbraucher: {}": "Largest consumers: {}",
    "Monatsende": "end of month",
    "Jahresende": "end of year",
    # ---------------------------------------------------------------- CSV
    "Gruppe": "Group",
    "Kreis": "Circuit",
    "Hauptphase": "Main phase",
    "Energie": "Energy",
    "Hausverbrauch": "House consumption",
    "Netzbezug": "Grid import",
    "Einspeisung": "Feed-in",
    "PV-Ertrag": "PV yield",
    "Batterie entladen": "Battery discharging",
    "Batterie laden": "Battery charging",
    "Bereich": "Section",
    "Name": "Name",
    "Kosten (€)": "Cost (€)",
    "Preis (€/kWh)": "Price (€/kWh)",
    "Von": "From",
    # ---------------------------------------------------------------- Auto-Update
    "Zugriffstoken ungültig oder abgelaufen": "Access token invalid or expired",
    "Zugriff verweigert oder Abruf-Limit erreicht": "Access denied or rate limit reached",
    "Repo nicht gefunden (oder das Token hat keinen Zugriff darauf)": (
        "Repo not found (or the token has no access to it)"
    ),
    "Repo im Format besitzer/name angeben, z. B. kayl-codes/Energy-Monitor": (
        "Give the repo as owner/name, e.g. kayl-codes/Energy-Monitor"
    ),
    "Release enthält kein Programm (app.py/energie fehlt)": "Release contains no program (app.py/energie missing)",
    "Version im Programm ({}) passt nicht zum Tag ({}), sonst würde das Update endlos wiederholt": (
        "Version in the program ({}) does not match the tag ({}), otherwise the update would repeat endlessly"
    ),
    "Syntaxfehler im Release": "Syntax error in the release",
    "Neue Version startete nicht stabil": "New version did not start stably",
    "Update auf {} fehlgeschlagen, die vorherige Version ist wiederhergestellt ({}).": (
        "Update to {} failed, the previous version has been restored ({})."
    ),
    "Auto-Update funktioniert nicht: {}": "Auto-update does not work: {}",
    "Neue Version antwortet nicht": "New version does not respond",
    "Dateien ließen sich nicht ersetzen: {}; Reste der neuen Fassung bleiben liegen: {}": (
        "Files could not be replaced: {}; leftovers of the new version stay in place: {}"
    ),
    "Update-Marke nicht schreibbar: {}; Reste der neuen Fassung bleiben liegen: {}": (
        "Update marker cannot be written: {}; leftovers of the new version stay in place: {}"
    ),
    "{}; Reste der neuen Fassung bleiben liegen: {}": (
        "{}; leftovers of the new version stay in place: {}"
    ),
    "Geschützte Pfade nicht bestimmbar: {}": "Protected paths cannot be determined: {}",
    "Ein Datenpfad liegt im Ordner {} des Updaters, der beim Update geleert wird": (
        "A data path lies in the updater folder {}, which is emptied during the update"
    ),
    "Ein Datenpfad liegt in '{}', das das Release mitbringt: Ordner für Datenbank oder Sicherungen außerhalb des Programms wählen": (
        "A data path lies in '{}', which the release ships: choose a folder for the database or backups outside the program"
    ),
    "Update-Marke beschädigt: geschützte Pfade unlesbar": (
        "Update marker damaged: protected paths unreadable"
    ),
    "Update-Marke unlesbar": "Update marker unreadable",
    "Die alte Fehlmarke ließ sich nicht entfernen, bitte .update/failed.json prüfen ({})": (
        "The old failure marker could not be removed, please check .update/failed.json ({})"
    ),
    "Bestätigung des Updates nicht gespeichert, bitte Speicherplatz und Rechte prüfen und .update/pending.json nicht löschen ({})": (
        "Update confirmation not saved, please check disk space and permissions and do not delete .update/pending.json ({})"
    ),
    "Die Update-Marke ließ sich nicht aufräumen, bitte .update/pending.json prüfen ({})": (
        "The update marker could not be cleaned up, please check .update/pending.json ({})"
    ),
    "Rückfall nicht vermerkt, der Neustart entfällt, bitte .update/pending.json prüfen": (
        "Rollback not recorded, the restart is skipped, please check .update/pending.json"
    ),
    "GitHub nicht erreichbar: {}": "GitHub not reachable: {}",
    "Importtest nicht ausführbar: {}": "Import test could not run: {}",
    "Importtest fehlgeschlagen: {}": "Import test failed: {}",
    "Dateien ließen sich nicht ersetzen: {}": "Files could not be replaced: {}",
    "Dateien ließen sich nicht ersetzen, der Rückweg ist unvollständig: {}": (
        "Files could not be replaced and the way back is incomplete: {}"
    ),
    "Dateien lassen sich nicht verschieben (Rechte?), nichts wurde verändert: {}": (
        "Files cannot be moved (permissions?), nothing was changed: {}"
    ),
    "Rückfall unvollständig, die alte Fassung liegt noch in .update/backup: {}": (
        "Rollback incomplete, the old version is still in .update/backup: {}"
    ),
    "Update-Marke nicht schreibbar: {}": "Update marker cannot be written: {}",
    "Die zuletzt eingespielte Version ist noch nicht bestätigt, ihre Vorgängerfassung bleibt gesichert": (
        "The version installed last is not confirmed yet, its predecessor stays backed up"
    ),
    "Rückfall auf die alte Version nicht möglich: {}": "Rollback to the old version not possible: {}",
    "Update auf {} fehlgeschlagen, das Programm ist unvollständig: die alte Fassung liegt in .update/backup ({}).": (
        "Update to {} failed, the program is incomplete: the old version is in .update/backup ({})."
    ),
    "Ungültiges Prüfintervall": "Invalid check interval",
    "Für das Auto-Update werden Repo und Zugriffstoken gebraucht": (
        "Auto-update needs a repo and an access token"
    ),
    "Eine Update-Prüfung läuft bereits": "An update check is already running",
    "Interner Fehler ({}), siehe Log": "Internal error ({}), see the log",
    "Repo und Zugriffstoken eintragen": "Enter repo and access token",
    "Archiv ist größer als 50 MB, abgebrochen": "Archive is larger than 50 MB, aborted",
    "Unzulässiger Eintrag im Archiv: {}": "Invalid entry in the archive: {}",
    "Keine gesicherte Fassung vorhanden": "No saved version available",
    "Rückfall nicht möglich, die alte Fassung ist nicht mehr vollständig, von Hand wiederherstellen: {}": (
        "Rollback not possible, the old version is no longer complete, restore it by hand: {}"
    ),
    "Reste der neuen Fassung bleiben liegen: {}": "Leftovers of the new version stay in place: {}",
    "früher gescheitert": "failed earlier",
    "keine Versionsnummer in {}": "no version number in {}",
    "Die zuletzt eingespielte Version ist noch nicht bestätigt, vorher wird nicht erneut eingespielt": (
        "The last installed version is not confirmed yet; nothing is installed again before that"
    ),
    "{}: fehlt im Backup und im Programm": "{}: missing from the backup and from the program",
    "Das Backup fehlt und das Programm ist unvollständig": (
        "The backup is missing and the program is incomplete"
    ),
    "Download fehlgeschlagen: {}": "Download failed: {}",
    "Archiv unbrauchbar: {}": "Archive unusable: {}",
    "unbekanntes Verfahren": "unknown method",
    "Unerwartete Antwort des Gateways": "Unexpected response from the gateway",
    "Antwort einer anderen Modbus-Adresse": "Response from a different Modbus address",
    "Unerwartete Antwort des Wechselrichters": "Unexpected response from the inverter",
    "Leere Antwort des Wechselrichters": "Empty response from the inverter",
    "Unbekannte Verbindungsart": "Unknown connection type",
    "Unbekanntes Modell": "Unknown model",
    "Modbus-Adresse: 1 bis 247": "Modbus address: 1 to 247",
    "Keine Verbindung: {}": "No connection: {}",
    "Wertname '{}' kommt doppelt vor": "Value name '{}' appears twice",
    "Netzwerkfehler: {}": "Network error: {}",
    "Die Batterie verlangt einen Auth-Token (Unauthorized)": "The battery requires an auth token (Unauthorized)",
    "HA hat den Token abgelehnt": "HA rejected the token",
    "HA-Statistik: {}": "HA statistics: {}",
    "falsches Geheimnis": "wrong secret",
    "Zugriff muss eine Liste von Kreisen sein": "Access must be a list of circuits",
    "Kreis-Schlüssel müssen Text sein": "Circuit keys must be text",
    "Unbekannter Kreis: {}": "Unknown circuit: {}",
    "Freigaben müssen ein Objekt sein": "Permissions must be an object",
    "Freigaben sind wahr oder falsch": "Permissions are true or false",
    "Unbekannte Freigabe: {}": "Unknown permission: {}",
}

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
