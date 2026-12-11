# Verbindung aufbauen
Voraussetzung: Raspberry Pi ist im WLAN pentamap CORE

ssh pi@raspberrypi.local
pEntA:3000!

## Keine Verbindung möglich
### IP-Adresse abfragen
arp -a 
Bsp.: 192.168.178.55

### Neue Verbindung aufbauen
1. 1 min lang vom Strom nehmen
2. ping 192.168.178.55
3. ssh pi@192.168.178.55

### automatisches Verbinden sicherstellen und Energiesparen abschalten
sudo nmcli connection modify "pentamap GmbH | CORE" connection.autoconnect yes 802-11-wireless.powersave 2

# Python am Raspberry
## Virtuelle Python Umgebung installieren & aktivieren
cd /raspberrypi
python3 -m venv .venv
source .venv/bin/activate

## Repository auf den Rasperry clonen
git clone https://github.com/PentamapRainer/raspberrypi.git

## Änderungen vom Mac auf GitHub pushen
git commit -m "..."
git push

## Änderungen auf den Pi holen
cd ~/raspberrypi && git pull && sudo systemctl restart gps-foto

## Änderungen auf dem Pi pullen - Langversion
1. Skript mit Strg+C stoppen
2. cd ~/raspberrypi
   git pull
4. python3 -m venv .venv
   source .venv/bin/activate
   venv/bin/pip install piexif   # einmalig, für GPS-Daten im Foto (EXIF)
3. Neu starten mit
    d ~/raspberrypi
    set -a; source .env; set +a
    venv/bin/python gps-versand-mail.py
    venv/bin/python foto-versand-mail.py
    venv/bin/python foto-versand-storagebox.py



## GPS-Skript starten
cd rasperrypi
venv/bin/python gps-versand.py

## GPS-Skript stoppen
CTRL + C

## Raspberry Pi herunterfahren
sudo shutdown now

# Bilder aud Storage-Box überprüfen
echo "ls gps-fotos/*" | sftp -P 23 u692247@u692247.your-storagebox.de
# Aufnahme-Einstellungen aus der Web-App (foto-versand-storagebox.py)
In der SmartMowAI-Web-App unter *Einstellungen → GPS-Kamera* werden Modus (nach Zeit, nach Strecke oder beides),
Intervall (z. B. 10/30/60/120 s), Abstand (z. B. 5/10/25/50/100 m) eingestellt und die Aufnahme pausiert.

- Die Web-App legt die Einstellung als `gps-config/gps-config.json` auf der Storage Box ab.
- Das Skript holt sie bei jedem Upload ab, spätestens alle 2 Minuten (`EXCHANGE_INTERVAL`), und übernimmt sie ohne Neustart.
- Die zuletzt geholte Einstellung liegt lokal in `gps-config.json` und gilt auch nach einem Neustart ohne Netz.
  Ohne diese Datei gelten die Startwerte oben im Skript (`SEND_MODE`, `INTERVAL`, `DISTANCE_M` …).
- Im selben Upload legt das Skript `gps-config/status-<hostname>.json` ab (GPS-Fix, Warteschlange, CPU-Temperatur …);
  die Web-App zeigt das unter *Einstellungen → GPS-Kamera → Geräte* an.
- Nach Strecke wird nur ausgelöst, wenn das Fahrzeug schneller als die Mindestgeschwindigkeit fährt (Standard 2 km/h),
  damit das Springen der GPS-Position im Stand keine Fotos auslöst.

# Automatischer Start (sobald der Pi Strom hat)
`foto-versand-storagebox.py` läuft als systemd-Dienst `gps-foto`: Er startet beim Hochfahren,
nach einem Absturz nach 10 s neu (z. B. wenn der GPS-Empfänger beim Booten noch nicht bereit ist)
und braucht kein Netz zum Start – Fotos warten in `upload-queue/`, bis der Upload klappt.

## Einmalig einrichten (am Pi)
    cd ~/raspberrypi
    git pull
    chmod +x start-storagebox.sh
    sudo cp systemd/gps-foto.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now gps-foto

Vorher ein von Hand gestartetes Skript mit Strg+C beenden, sonst laufen zwei Instanzen.
Der Dienst läuft als Benutzer `pi` im Ordner `/home/pi/raspberrypi` (sonst in `systemd/gps-foto.service` anpassen)
und verwendet `venv/` oder `.venv/`. Der SSH-Schlüssel für die Storage Box muss in `/home/pi/.ssh` liegen
(wie beim Start von Hand).

## Bedienung
    sudo systemctl status gps-foto       # läuft er?
    journalctl -u gps-foto -f            # Ausgaben live ansehen (Strg+C beendet nur die Anzeige)
    sudo systemctl restart gps-foto      # nach git pull neu starten
    sudo systemctl stop gps-foto         # anhalten (z. B. um das Skript von Hand zu testen)
    sudo systemctl disable gps-foto      # automatischen Start abschalten

## Nach Änderungen am Skript
    cd ~/raspberrypi && git pull && sudo systemctl restart gps-foto

## Uhrzeit nach dem Einschalten
Der Pi hat keine eingebaute Uhr. Bis er übers Netz die Zeit holt, läuft die Systemuhr ab dem Stand beim letzten
Ausschalten weiter. Weicht sie mehr als 5 s von der GPS-Zeit ab, verwendet das Skript die GPS-Zeit
(für Dateinamen, Tagesordner, JSON und EXIF). Im JSON steht dann `"zeit_quelle": "GPS"`, sonst `"System"`.

