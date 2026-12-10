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

## Änderungen vom Mac auf GIT pushen
git commit -m "..."
git push

## Änderungen auf dem Mac pullen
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