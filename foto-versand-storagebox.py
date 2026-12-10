
import serial
import pynmea2
import time
import os
import math
import json
import socket
import subprocess
import shutil
from datetime import datetime, timezone

# Optionale Einstellungen aus .env im Skriptordner laden
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(SCRIPT_DIR, ".env")
if os.path.exists(ENV_FILE):
    with open(ENV_FILE) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

# Storage Box Einstellungen
STORAGEBOX_USER = os.environ.get("STORAGEBOX_USER", "u692247")
STORAGEBOX_HOST = os.environ.get("STORAGEBOX_HOST", f"{STORAGEBOX_USER}.your-storagebox.de")
STORAGEBOX_PORT = 23
REMOTE_DIR = "gps-fotos"          # Zielordner auf der Storage Box, darunter ein Ordner pro Tag

# Lokale Warteschlange: Fotos bleiben hier, bis der Upload geklappt hat
QUEUE_DIR = os.path.join(SCRIPT_DIR, "upload-queue")

# Kamera Einstellungen
CAMERA_ENABLED = True
IMAGE_WIDTH = 1920        # kleiner = weniger Datenverbrauch (z. B. 1280 x 720)
IMAGE_HEIGHT = 1080
IMAGE_QUALITY = 80        # JPEG-Qualität 1-100

# GPS Einstellungen
GPS_PORT = "/dev/ttyACM0"
BAUDRATE = 9600

# Versand-Auslöser
SEND_MODE = "time"        # "time" = nach Zeit, "distance" = nach zurückgelegter Strecke
INTERVAL = 60             # Sekunden zwischen zwei Aufnahmen (bei SEND_MODE = "time")
DISTANCE_M = 25           # Meter zwischen zwei Aufnahmen (bei SEND_MODE = "distance")
MIN_PAUSE = 10            # Mindestabstand in Sekunden bei "distance"
RETRY_INTERVAL = 120      # alle x Sekunden Upload noch wartender Dateien erneut versuchen

latitude = None
longitude = None
altitude = None
satellites = 0
hdop = None          # Horizontal Dilution of Precision (aus GGA)
accuracy_m = None    # Genauigkeit in Metern (aus GST, falls der Empfänger es sendet)


def format_accuracy(acc_m, hdop_value):
    if acc_m is not None:
        return f"ca. {acc_m:.1f} m"
    if hdop_value is not None:
        return f"ca. {hdop_value * 2.5:.0f} m (geschätzt aus HDOP {hdop_value:.1f})"
    return "unbekannt"


def accuracy_value(acc_m, hdop_value):
    """Genauigkeit als Zahl in Metern für die JSON-Datei."""
    if acc_m is not None:
        return round(acc_m, 1), "GST"
    if hdop_value is not None:
        return round(hdop_value * 2.5, 1), "HDOP-Schätzung"
    return None, None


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
    """Ermittelt, über welche Schnittstelle die Storage Box erreicht wird."""
    try:
        target = socket.gethostbyname(STORAGEBOX_HOST)
        out = subprocess.run(
            ["ip", "route", "get", target],
            capture_output=True, text=True, timeout=5
        ).stdout.split()
        dev = out[out.index("dev") + 1]
    except Exception:
        return "keine Verbindung"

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


def distance_m(lat1, lon1, lat2, lon2):
    """Entfernung zwischen zwei Koordinaten in Metern (Haversine-Formel)."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def capture_image(path):
    """Nimmt ein Foto mit dem Kameramodul auf. Gibt True bei Erfolg zurück."""
    if not CAMERA_ENABLED:
        return False

    cmd = shutil.which("rpicam-still") or shutil.which("libcamera-still")
    if cmd is None:
        print("Kamera Fehler: rpicam-still nicht gefunden")
        return False

    try:
        subprocess.run(
            [
                cmd, "-n",                 # ohne Vorschaufenster
                "-t", "2000",              # 2 s für Belichtung und Autofokus
                "--width", str(IMAGE_WIDTH),
                "--height", str(IMAGE_HEIGHT),
                "-q", str(IMAGE_QUALITY),
                "-o", path,
            ],
            capture_output=True, text=True, timeout=30, check=True
        )
        return True
    except subprocess.CalledProcessError as e:
        print("Kamera Fehler:", e.stderr.strip()[-300:])
    except Exception as e:
        print("Kamera Fehler:", e)
    return False


def create_record(trigger_text):
    """Macht Foto + JSON-Datei in der lokalen Warteschlange."""
    now_local = datetime.now().astimezone()
    lat_str = f"{latitude:.5f}"
    lon_str = f"{longitude:.5f}"
    base = f"gps_{now_local:%Y%m%d_%H%M%S}_{lat_str}_{lon_str}"
    day_dir = os.path.join(QUEUE_DIR, f"{now_local:%Y-%m-%d}")
    os.makedirs(day_dir, exist_ok=True)

    image_file = os.path.join(day_dir, base + ".jpg")
    json_file = os.path.join(day_dir, base + ".json")

    has_image = capture_image(image_file)
    acc, acc_source = accuracy_value(accuracy_m, hdop)

    data = {
        "zeit": now_local.isoformat(timespec="seconds"),
        "zeit_utc": now_local.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "breitengrad": round(latitude, 5),
        "laengengrad": round(longitude, 5),
        "hoehe_m": altitude,
        "genauigkeit_m": acc,
        "genauigkeit_quelle": acc_source,
        "hdop": hdop,
        "satelliten": satellites,
        "ausloeser": trigger_text,
        "verbindung": get_connection_text(),
        "bild": base + ".jpg" if has_image else None,
        "bild_breite": IMAGE_WIDTH if has_image else None,
        "bild_hoehe": IMAGE_HEIGHT if has_image else None,
        "google_maps": f"https://www.google.com/maps?q={lat_str},{lon_str}",
    }

    # JSON zuletzt schreiben: ist sie da, ist der Datensatz vollständig
    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"Gespeichert: {base} (Foto: {'ja' if has_image else 'nein'})")


def upload_pending():
    """Lädt alle wartenden Dateien per SFTP hoch und löscht sie danach lokal.
    Gibt die Anzahl der noch wartenden Datensätze zurück."""
    if not os.path.isdir(QUEUE_DIR):
        return 0

    for day in sorted(os.listdir(QUEUE_DIR)):
        day_dir = os.path.join(QUEUE_DIR, day)
        if not os.path.isdir(day_dir):
            continue

        json_files = sorted(f for f in os.listdir(day_dir) if f.endswith(".json"))
        if not json_files:
            try:
                os.rmdir(day_dir)
            except OSError:
                pass
            continue

        # Bild zuerst, JSON danach: die WebApp sieht einen Datensatz erst, wenn er komplett ist
        files = []
        for j in json_files:
            jpg = j[:-5] + ".jpg"
            if os.path.exists(os.path.join(day_dir, jpg)):
                files.append(jpg)
            files.append(j)

        batch = [f"-mkdir {REMOTE_DIR}", f"-mkdir {REMOTE_DIR}/{day}"]
        for name in files:
            batch.append(f'put "{os.path.join(day_dir, name)}" "{REMOTE_DIR}/{day}/{name}"')

        try:
            result = subprocess.run(
                [
                    "sftp", "-b", "-",
                    "-P", str(STORAGEBOX_PORT),
                    "-o", "BatchMode=yes",
                    "-o", "ConnectTimeout=15",
                    f"{STORAGEBOX_USER}@{STORAGEBOX_HOST}",
                ],
                input="\n".join(batch) + "\n",
                capture_output=True, text=True, timeout=300
            )
        except Exception as e:
            print("Upload Fehler:", e)
            return count_pending()

        if result.returncode != 0:
            print("Upload Fehler:", result.stderr.strip()[-300:])
            return count_pending()

        for name in files:
            os.remove(os.path.join(day_dir, name))
        print(f"Hochgeladen: {len(json_files)} Datensatz/-sätze nach {REMOTE_DIR}/{day}")

    return count_pending()


def count_pending():
    total = 0
    if os.path.isdir(QUEUE_DIR):
        for day in os.listdir(QUEUE_DIR):
            day_dir = os.path.join(QUEUE_DIR, day)
            if os.path.isdir(day_dir):
                total += sum(1 for f in os.listdir(day_dir) if f.endswith(".json"))
    return total


print("GPS-Foto-Tracker (Storage Box) gestartet ...")

try:
    if SEND_MODE not in ("time", "distance"):
        raise SystemExit(f'Ungültiger SEND_MODE "{SEND_MODE}" – erlaubt sind "time" oder "distance".')

    print(f"Modus: {'alle ' + str(DISTANCE_M) + ' m' if SEND_MODE == 'distance' else 'alle ' + str(INTERVAL) + ' s'}")
    print(f"Ziel: {STORAGEBOX_USER}@{STORAGEBOX_HOST}:{REMOTE_DIR}/")

    # Reste vom letzten Lauf hochladen
    pending = upload_pending()
    if pending:
        print(f"{pending} Datensatz/-sätze warten noch auf Upload.")

    gps = serial.Serial(GPS_PORT, BAUDRATE, timeout=2)

    last_record = 0
    last_retry = time.time()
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
                        altitude = float(msg.altitude) if msg.altitude else None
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

        # Wartende Uploads regelmäßig erneut versuchen (z. B. nach Funkloch)
        if now - last_retry >= RETRY_INTERVAL:
            last_retry = now
            if count_pending():
                upload_pending()

        # Noch kein GPS-Fix: höchstens alle 10 Sekunden eine Meldung ausgeben
        if latitude is None:
            if now - last_wait_msg >= 10:
                print("Warte auf GPS-Fix ...")
                last_wait_msg = now
            continue

        # Prüfen, ob eine Aufnahme fällig ist
        due = False
        trigger_text = ""

        if SEND_MODE == "distance":
            if last_sent_lat is None:
                due = True
                trigger_text = "erste Position nach dem Start"
            else:
                moved = distance_m(last_sent_lat, last_sent_lon, latitude, longitude)
                if moved >= DISTANCE_M and now - last_record >= MIN_PAUSE:
                    due = True
                    trigger_text = f"{moved:.0f} m seit letzter Aufnahme (Schwelle {DISTANCE_M} m)"
        else:
            if now - last_record >= INTERVAL:
                due = True
                trigger_text = f"Zeitintervall {INTERVAL} s"

        if due:

            accuracy_text = format_accuracy(accuracy_m, hdop)

            print("Neue Position:")
            print(f"{latitude:.5f}, {longitude:.5f}  Genauigkeit: {accuracy_text}  ({trigger_text})")

            create_record(trigger_text)
            pending = upload_pending()
            if pending:
                print(f"{pending} Datensatz/-sätze warten auf Upload (keine Verbindung?).")

            last_record = time.time()
            last_retry = last_record
            last_sent_lat = latitude
            last_sent_lon = longitude

except KeyboardInterrupt:
    print("GPS-Tracker beendet.")

finally:
    if 'gps' in locals() and gps.is_open:
        gps.close()
