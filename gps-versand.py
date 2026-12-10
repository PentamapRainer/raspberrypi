
import serial
import pynmea2
import time
import smtplib
import os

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


def send_email(lat, lon, sats):

    google_maps = (
        f"https://www.google.com/maps?q={lat},{lon}"
    )

    message = f"""
Neue GPS-Position:

Breitengrad: {lat}°
Längengrad: {lon}°
Satelliten: {sats}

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

            except pynmea2.ParseError:
                pass

        # Alle 60 Sekunden eine E-Mail
        if time.time() - last_email >= INTERVAL:

            if latitude is not None:

                print("Neue Position:")
                print(latitude, longitude)

                send_email(
                    latitude,
                    longitude,
                    satellites
                )

                last_email = time.time()

            else:
                print("Warte auf GPS-Fix ...")

except KeyboardInterrupt:
    print("GPS-Tracker beendet.")

finally:
    if 'gps' in locals() and gps.is_open:
        gps.close()
