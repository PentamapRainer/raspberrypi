import serial
import pynmea2
import time
import smtplib
import os
import math
import socket
import subprocess
import shutil
from datetime import datetime

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage

# Zugangsdaten aus .env im Skriptordner laden
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(ENV_FILE):
    with open(ENV_FILE) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

# Kamera Einstellungen
CAMERA_ENABLED = True
IMAGE_WIDTH = 1920        # kleiner = weniger Datenverbrauch (z. B. 1280 x 720)
IMAGE_HEIGHT = 1080
IMAGE_QUALITY = 80        # JPEG-Qualität 1-100
IMAGE_PATH = "/tmp/gps-foto.jpg"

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

# Versand-Auslöser
SEND_MODE = "time"        # "time" = nach Zeit, "distance" = nach zurückgelegter Strecke
INTERVAL = 60             # Sekunden zwischen zwei Meldungen (bei SEND_MODE = "time")
DISTANCE_M = 25           # Meter zwischen zwei Meldungen (bei SEND_MODE = "distance")
MIN_PAUSE = 10            # Mindestabstand in Sekunden bei "distance", schützt vor Mail-Flut bei schneller Fahrt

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


def capture_image():
    """Nimmt ein Foto mit dem Kameramodul auf und gibt den Dateipfad zurück."""
    if not CAMERA_ENABLED:
        return None

    cmd = shutil.which("rpicam-still") or shutil.which("libcamera-still")
    if cmd is None:
        print("Kamera Fehler: rpicam-still nicht gefunden")
        return None

    try:
        subprocess.run(
            [
                cmd, "-n",                 # ohne Vorschaufenster
                "-t", "2000",              # 2 s für Belichtung und Autofokus
                "--width", str(IMAGE_WIDTH),
                "--height", str(IMAGE_HEIGHT),
                "-q", str(IMAGE_QUALITY),
                "-o", IMAGE_PATH,
            ],
            capture_output=True, text=True, timeout=30, check=True
        )
        return IMAGE_PATH
    except subprocess.CalledProcessError as e:
        print("Kamera Fehler:", e.stderr.strip()[-300:])
    except Exception as e:
        print("Kamera Fehler:", e)
    return None


def distance_m(lat1, lon1, lat2, lon2):
    """Entfernung zwischen zwei Koordinaten in Metern (Haversine-Formel)."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def send_email(lat, lon, sats, accuracy_text, image_path=None, trigger_text=""):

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

Auslöser: {trigger_text}
Versand über: {connection}
Foto: {"angehängt" if image_path else "nicht verfügbar"}

Google Maps:
{google_maps}
"""

    msg = MIMEMultipart()
    msg["Subject"] = "GPS Position Raspberry Pi"
    msg["From"] = SENDER
    msg["To"] = RECIPIENT
    msg.attach(MIMEText(message, "plain", "utf-8"))

    if image_path:
        try:
            with open(image_path, "rb") as f:
                img = MIMEImage(f.read(), _subtype="jpeg")
            filename = datetime.now().strftime("gps_%Y%m%d_%H%M%S.jpg")
            img.add_header("Content-Disposition", "attachment", filename=filename)
            msg.attach(img)
        except Exception as e:
            print("Bild konnte nicht angehängt werden:", e)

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

    if SEND_MODE not in ("time", "distance"):
        raise SystemExit(f'Ungültiger SEND_MODE "{SEND_MODE}" – erlaubt sind "time" oder "distance".')

    print(f"Modus: {'alle ' + str(DISTANCE_M) + ' m' if SEND_MODE == 'distance' else 'alle ' + str(INTERVAL) + ' s'}")

    last_email = 0
    last_wait_msg = 0
    last_sent_lat = None
    last_sent_lon = None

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

        now = time.time()

        # Noch kein GPS-Fix: höchstens alle 10 Sekunden eine Meldung ausgeben
        if latitude is None:
            if now - last_wait_msg >= 10:
                print("Warte auf GPS-Fix ...")
                last_wait_msg = now
            continue

        # Prüfen, ob eine Meldung fällig ist
        due = False
        trigger_text = ""

        if SEND_MODE == "distance":
            if last_sent_lat is None:
                due = True
                trigger_text = "erste Position nach dem Start"
            else:
                moved = distance_m(last_sent_lat, last_sent_lon, latitude, longitude)
                if moved >= DISTANCE_M and now - last_email >= MIN_PAUSE:
                    due = True
                    trigger_text = f"{moved:.0f} m seit letzter Meldung (Schwelle {DISTANCE_M} m)"
        else:
            if now - last_email >= INTERVAL:
                due = True
                trigger_text = f"Zeitintervall {INTERVAL} s"

        if due:

            accuracy_text = format_accuracy(accuracy_m, hdop)

            print("Neue Position:")
            print(f"{latitude:.5f}, {longitude:.5f}  Genauigkeit: {accuracy_text}  ({trigger_text})")

            image_path = capture_image()

            send_email(
                latitude,
                longitude,
                satellites,
                accuracy_text,
                image_path,
                trigger_text
            )

            last_email = time.time()
            last_sent_lat = latitude
            last_sent_lon = longitude

except KeyboardInterrupt:
    print("GPS-Tracker beendet.")

finally:
    if 'gps' in locals() and gps.is_open:
        gps.close()