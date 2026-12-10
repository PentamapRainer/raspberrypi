
import serial
import pynmea2
import time
import smtplib
import os
import math
import socket
import subprocess

from email.mime.text import MIMEText

# GPS Einstellungen
GPS_PORT = "/dev/ttyACM0"
BAUDRATE = 9600

# E-Mail Einstellungen
SMTP_SERVER = os.environ["SMTP_SERVER"]
SMTP_PORT = 587
SMTP_USER = os.environ["SMTP_USER"]
SMTP_PASSWORD = os.environ["SMTP_PASSWORD"]

SENDER = SMTP_USER
RECIPIENT = "rainer.prueller@pentamap.com"

INTERVAL = 60

latitude = None
longitude = None
satellites = 0
hdop = None          # Horizontal Dilution of Precision (aus GGA)
accuracy_m = None    # Genauigkeit in Metern (aus GST, falls der Empfänger es sendet)


def format_accuracy(acc_m, hdop_value):
    if acc_m is not None:
        return f"ca. {acc_m:.1f} m"
    if hdop_value is not None:
        # grobe Schätzung: HDOP x typischer Messfehler (~2,5 m)
        return f"ca. {hdop_value * 2.5:.0f} m (geschätzt aus HDOP {hdop_value:.1f})"
    return "unbekannt"


# Zuordnung Netzwerkschnittstelle -> Beschreibung
# Mit "ip -br addr" siehst du, wie dein USB-Modem heißt, und kannst es hier eintragen.
INTERFACE_NAMES = {
    "wlan0": "WLAN",
    "eth0": "LAN-Kabel",
    "wwan0": "USB-Modem (A1)",
    "ppp0": "USB-Modem (A1)",
    "usb0": "USB-Modem (A1)",
    "eth1": "USB-Modem (A1)",
}


def get_wifi_ssid():
    try:
        out = subprocess.run(
            ["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"],
            capture_output=True, text=True, timeout=5
        ).stdout
        for line in out.splitlines():
            if line.startswith("yes:"):
                return line[4:]
    except Exception:
        pass
    return None


def get_connection_text():
    """Ermittelt, über welche Schnittstelle der Mailserver erreicht wird."""
    try:
        target = socket.gethostbyname(SMTP_SERVER)
        out = subprocess.run(
            ["ip", "route", "get", target],
            capture_output=True, text=True, timeout=5
        ).stdout.split()
        dev = out[out.index("dev") + 1]
    except Exception:
        return "unbekannt"

    if dev in INTERFACE_NAMES:
        name = INTERFACE_NAMES[dev]
    elif dev.startswith("enx") or dev.startswith("wwan"):
        name = "USB-Modem (A1)"
    else:
        name = "unbekannt"

    if dev.startswith("wlan"):
        ssid = get_wifi_ssid()
        if ssid:
            name += f" ({ssid})"

    return f"{name} [{dev}]"


def send_email(lat, lon, sats, accuracy_text):

    connection = get_connection_text()

    lat_str = f"{lat:.5f}"
    lon_str = f"{lon:.5f}"

    google_maps = (
        f"https://www.google.com/maps?q={lat_str},{lon_str}"
    )

    message = f"""
Neue GPS-Position:

Breitengrad: {lat_str}°
Längengrad: {lon_str}°
Genauigkeit: {accuracy_text}
Satelliten: {sats}

Versand über: {connection}

Google Maps:
{google_maps}
"""

    msg = MIMEText(message)
    msg["Subject"] = "GPS Position Raspberry Pi"
    msg["From"] = SENDER
    msg["To"] = RECIPIENT

    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)

        print("E-Mail erfolgreich versendet!")

    except Exception as e:
        print("E-Mail Fehler:", e)


print("GPS-Tracker gestartet ...")

try:
    gps = serial.Serial(GPS_PORT, BAUDRATE, timeout=2)

    last_email = 0

    while True:

        line = gps.readline().decode(
            "ascii", errors="replace"
        ).strip()

        if line.startswith("$"):

            try:
                msg = pynmea2.parse(line)

                if isinstance(msg, pynmea2.types.talker.GGA):

                    if int(msg.gps_qual or 0) > 0:
                        latitude = msg.latitude
                        longitude = msg.longitude
                        satellites = int(msg.num_sats or 0)
                        hdop = float(msg.horizontal_dil) if msg.horizontal_dil else None

                elif isinstance(msg, pynmea2.types.talker.GST):

                    if msg.std_dev_latitude and msg.std_dev_longitude:
                        accuracy_m = math.hypot(
                            float(msg.std_dev_latitude),
                            float(msg.std_dev_longitude)
                        )

            except (pynmea2.ParseError, ValueError):
                pass

        # Alle 60 Sekunden eine E-Mail
        if time.time() - last_email >= INTERVAL:

            if latitude is not None:

                accuracy_text = format_accuracy(accuracy_m, hdop)

                print("Neue Position:")
                print(f"{latitude:.5f}, {longitude:.5f}  Genauigkeit: {accuracy_text}")

                send_email(
                    latitude,
                    longitude,
                    satellites,
                    accuracy_text
                )

                last_email = time.time()

            else:
                print("Warte auf GPS-Fix ...")

except KeyboardInterrupt:
    print("GPS-Tracker beendet.")

finally:
    if 'gps' in locals() and gps.is_open:
        gps.close()
