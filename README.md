# Verbindung aufbauen über Remote Explorer Extension
Voraussetzung: Raspberry Pi ist im WLAN pentamap CORE

ssh pi@raspberrypi.local
pEntA:3000!

# Python am Raspberry
## Virtuelle Python Umgebung installieren & aktivieren
cd /home/pi
python3 -m venv .venv
source .venv/bin/activate

## GPS-Skript starten
python gps_test.py

## GPS-Skript stoppen
CTRL + C

# GPS-Tracker
mkdir -p ~/gps-tracker && cd ~/gps-tracker
python3 -m venv venv
source venv/bin/activate
pip install pyserial pynmea2