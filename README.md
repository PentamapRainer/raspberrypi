# Verbindung aufbauen
Voraussetzung: Raspberry Pi ist im WLAN pentamap CORE

ssh pi@raspberrypi.local
pEntA:3000!

# Python am Raspberry
## Virtuelle Python Umgebung installieren & aktivieren
cd /raspberrypi
python3 -m venv .venv
source .venv/bin/activate

## Repository auf den Rasperry clonen
git clone https://github.com/PentamapRainer/raspberrypi.git

## GPS-Skript starten
cd rasperrypi
python gps_test.py

## GPS-Skript stoppen
CTRL + C

# GPS-Tracker
mkdir -p ~/gps-tracker && cd ~/gps-tracker
python3 -m venv venv
source venv/bin/activate
pip install pyserial pynmea2