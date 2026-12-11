
import serial
import pynmea2
import time
import os
import math
import json
import socket
import subprocess
import shutil
from datetime import datetime, timedelta, timezone

try:
    import piexif          # für GPS-Daten im Foto (EXIF): venv/bin/pip install piexif
except ImportError:
    piexif = None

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

# Aufnahme-Einstellungen aus der Web-App (Einstellungen -> GPS-Kamera):
# Die Web-App legt sie als gps-config.json in REMOTE_CONFIG_DIR ab. Das Skript holt die Datei bei
# jedem Upload (spätestens alle EXCHANGE_INTERVAL Sekunden) ab und legt dort seinen Status als
# status-<geraet>.json ab. Die zuletzt geholte Einstellung bleibt lokal gespeichert und gilt
# auch nach einem Neustart ohne Netz.
REMOTE_CONFIG_DIR = "gps-config"
REMOTE_CONFIG_FILE = "gps-config.json"

# Lokale Warteschlange: Fotos bleiben hier, bis der Upload geklappt hat
QUEUE_DIR = os.path.join(SCRIPT_DIR, "upload-queue")
LOCAL_CONFIG_FILE = os.path.join(SCRIPT_DIR, "gps-config.json")
# Kurzlebige Dateien in den Arbeitsspeicher statt auf die SD-Karte (schont die Karte)
RAM_DIR = "/dev/shm" if os.path.isdir("/dev/shm") else SCRIPT_DIR
LOCAL_STATUS_FILE = os.path.join(RAM_DIR, "gps-foto-status.json")
CAMERA_META_FILE = os.path.join(RAM_DIR, "gps-foto-kamera-meta.json")

# Kamera Einstellungen
CAMERA_ENABLED = True
IMAGE_WIDTH = 1920        # kleiner = weniger Datenverbrauch (z. B. 1280 x 720)
IMAGE_HEIGHT = 1080
IMAGE_QUALITY = 80        # JPEG-Qualität 1-100

# Bildwinkel der Kamera in Grad (horizontal, vertikal, bezogen auf den ganzen Sensor).
# None = automatisch anhand des erkannten Sensors (siehe SENSOR_FOV). Für die HQ-Kamera
# oder eigene Objektive hier die Werte des Objektivs eintragen.
CAMERA_HFOV_DEG = None
CAMERA_VFOV_DEG = None

# Wohin die Kamera relativ zur Fahrtrichtung schaut:
# 0 = nach vorne, 90 = nach rechts, 180 = nach hinten, 270 = nach links
CAMERA_MOUNT_OFFSET_DEG = 0

# Unter dieser Geschwindigkeit ist der GPS-Kurs unzuverlässig und wird nicht gespeichert
MIN_SPEED_FOR_COURSE_KMH = 2.0

# Bekannte Raspberry-Pi-Kameramodule: Sensorname -> (horizontaler, vertikaler Bildwinkel)
SENSOR_FOV = {
    "imx708": (66.0, 41.0),             # Camera Module 3
    "imx708_noir": (66.0, 41.0),
    "imx708_wide": (102.0, 67.0),       # Camera Module 3 Wide
    "imx708_wide_noir": (102.0, 67.0),
    "imx219": (62.2, 48.8),             # Camera Module 2
    "ov5647": (53.5, 41.4),             # Camera Module 1
}

# GPS Einstellungen
GPS_PORT = "/dev/ttyACM0"
BAUDRATE = 9600

# Versand-Auslöser (Startwerte – werden von der Einstellung aus der Web-App überschrieben)
CAPTURE_ACTIVE = True     # False = keine Fotos (Status und Einstellungen werden weiter ausgetauscht)
SEND_MODE = "time"        # "time" = nach Zeit, "distance" = nach Strecke, "both" = was zuerst eintritt
INTERVAL = 60             # Sekunden zwischen zwei Aufnahmen (bei "time"/"both")
DISTANCE_M = 25           # Meter zwischen zwei Aufnahmen (bei "distance"/"both")
MIN_PAUSE = 10            # Mindestabstand in Sekunden bei Auslösung nach Strecke
MIN_SPEED_FOR_DISTANCE_KMH = 2.0  # darunter keine Auslösung nach Strecke (GPS-Springen im Stand)
EXCHANGE_INTERVAL = 120   # spätestens alle x Sekunden: wartende Uploads, Einstellung holen, Status senden
config_version = None     # Version der aktiven Einstellung aus der Web-App (None = Startwerte oben)

# Namen der Modi in den JSON-Dateien
MODE_NAMES = {"time": "zeit", "distance": "strecke", "both": "beides"}

latitude = None
longitude = None
altitude = None
satellites = 0
hdop = None          # Horizontal Dilution of Precision (aus GGA)
accuracy_m = None    # Genauigkeit in Metern (aus GST, falls der Empfänger es sendet)
speed_kmh = None     # Geschwindigkeit (aus RMC oder VTG)
course_deg = None    # Kurs über Grund, 0 = Nord, 90 = Ost (aus RMC oder VTG)
fix_quality = None   # GGA-Fix-Qualität: 1 = GPS, 2 = DGPS, 4 = RTK fix, 5 = RTK float
fix_type = None      # GSA: 2 = 2D-Fix, 3 = 3D-Fix
pdop = None
vdop = None
gps_time_utc = None  # Uhrzeit laut GPS (aus RMC)
gps_clock = None     # (GPS-Zeit als datetime UTC, time.monotonic() beim Empfang) für local_now()
clock_source = None  # zuletzt verwendete Uhr: "System" oder "GPS" (für die Meldung beim Wechsel)

# Weicht die Systemuhr mehr als so viele Sekunden von der GPS-Zeit ab, wird die GPS-Zeit verwendet.
# Der Pi hat keine eingebaute Uhr: nach dem Einschalten läuft die Systemuhr ab dem Stand beim letzten
# Ausschalten weiter, bis sie übers Netz gestellt wird.
CLOCK_MAX_DIFF_S = 5
GPS_CLOCK_MAX_AGE_S = 600   # GPS-Zeit nur verwenden, wenn die letzte RMC-Meldung nicht älter ist
last_fix_time = None # time.time() des letzten gültigen GGA-Satzes
camera_sensor = None # z. B. "imx708", wird beim Start ermittelt
metadata_supported = True  # wird False, falls rpicam-still --metadata nicht kennt

FIX_QUALITY_NAMES = {
    1: "GPS", 2: "DGPS", 3: "PPS", 4: "RTK fix", 5: "RTK float",
    6: "geschätzt", 7: "manuell", 8: "Simulation",
}


def to_float(value):
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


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


def camera_command():
    return shutil.which("rpicam-still") or shutil.which("libcamera-still")


def detect_camera_sensor():
    """Liest den Sensornamen der ersten Kamera aus, z. B. "imx708_wide"."""
    cmd = camera_command()
    if cmd is None:
        return None
    try:
        r = subprocess.run([cmd, "--list-cameras"], capture_output=True, text=True, timeout=15)
        for line in (r.stdout + r.stderr).splitlines():
            parts = line.split(":", 1)
            if len(parts) == 2 and parts[0].strip() == "0":
                return parts[1].split()[0]
    except Exception:
        pass
    return None


def field_of_view(width, height):
    """Tatsächlicher Bildwinkel (h, v, diagonal) in Grad für das gespeicherte Bildformat.
    rpicam schneidet den Sensor auf das Seitenverhältnis des Bildes zu."""
    if CAMERA_HFOV_DEG and CAMERA_VFOV_DEG:
        h_deg, v_deg = CAMERA_HFOV_DEG, CAMERA_VFOV_DEG
    elif camera_sensor in SENSOR_FOV:
        h_deg, v_deg = SENSOR_FOV[camera_sensor]
    else:
        return None, None, None

    th = math.tan(math.radians(h_deg) / 2)
    tv = math.tan(math.radians(v_deg) / 2)
    ratio = width / height
    if ratio >= th / tv:
        tv = th / ratio      # Bild breiter als Sensor: oben/unten wird abgeschnitten
    else:
        th = tv * ratio      # Bild schmaler als Sensor: links/rechts wird abgeschnitten

    def deg(t):
        return round(math.degrees(2 * math.atan(t)), 1)

    return deg(th), deg(tv), deg(math.hypot(th, tv))


def jpeg_dimensions(path):
    """Liest Breite und Höhe direkt aus dem JPEG-Header (ohne zusätzliche Bibliothek)."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None, None
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None, None
                if marker[1] in (0xD8, 0x01) or 0xD0 <= marker[1] <= 0xD7:
                    continue
                length = int.from_bytes(f.read(2), "big")
                if marker[1] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                                 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    f.read(1)  # Bittiefe
                    h = int.from_bytes(f.read(2), "big")
                    w = int.from_bytes(f.read(2), "big")
                    return w, h
                f.seek(length - 2, 1)
    except Exception:
        return None, None


def capture_image(path):
    """Nimmt ein Foto mit dem Kameramodul auf.
    Gibt (Erfolg, Kamera-Metadaten als dict oder None) zurück."""
    global metadata_supported

    if not CAMERA_ENABLED:
        return False, None

    cmd = camera_command()
    if cmd is None:
        print("Kamera Fehler: rpicam-still nicht gefunden")
        return False, None

    meta_file = CAMERA_META_FILE
    args = [
        cmd, "-n",                 # ohne Vorschaufenster
        "-t", "2000",              # 2 s für Belichtung und Autofokus
        "--width", str(IMAGE_WIDTH),
        "--height", str(IMAGE_HEIGHT),
        "-q", str(IMAGE_QUALITY),
        "-o", path,
    ]

    for with_meta in ([True, False] if metadata_supported else [False]):
        run_args = args + (["--metadata", meta_file, "--metadata-format", "json"] if with_meta else [])
        try:
            subprocess.run(run_args, capture_output=True, text=True, timeout=30, check=True)
        except subprocess.CalledProcessError as e:
            if with_meta:
                # Ältere rpicam-Version kennt --metadata nicht: ohne erneut versuchen
                metadata_supported = False
                continue
            print("Kamera Fehler:", e.stderr.strip()[-300:])
            return False, None
        except Exception as e:
            print("Kamera Fehler:", e)
            return False, None

        meta = None
        if with_meta and os.path.exists(meta_file):
            try:
                with open(meta_file, encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                pass
            os.remove(meta_file)
        return True, meta

    return False, None


def camera_settings(meta):
    """Wichtigste Aufnahmewerte aus den rpicam-Metadaten."""
    if not meta:
        return {}
    exposure_us = meta.get("ExposureTime")
    gain = meta.get("AnalogueGain")
    lens = meta.get("LensPosition")  # Dioptrien, 0 = unendlich
    return {
        "belichtungszeit_s": round(exposure_us / 1e6, 6) if exposure_us else None,
        "belichtungszeit_text": f"1/{round(1e6 / exposure_us)} s" if exposure_us else None,
        "iso_ca": round(gain * 100) if gain else None,
        "helligkeit_lux": round(meta["Lux"], 1) if meta.get("Lux") is not None else None,
        "farbtemperatur_k": meta.get("ColourTemperature"),
        "fokus_distanz_m": (round(1 / lens, 2) if lens else "unendlich") if lens is not None else None,
    }


def _rational(value, precision=100):
    return (int(round(abs(value) * precision)), precision)


def _dms(value):
    """Dezimalgrad -> EXIF-Grad/Minuten/Sekunden."""
    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = (value - deg - minutes / 60) * 3600
    return ((deg, 1), (minutes, 1), _rational(seconds, 10000))


def write_exif_gps(path, utc_time, course, view_dir):
    """Schreibt Position, Höhe, Zeit, Geschwindigkeit und Richtung in die EXIF-Daten
    des Fotos. Vorhandene Kamera-EXIF-Daten (Belichtung usw.) bleiben erhalten.
    Gibt True bei Erfolg zurück."""
    if piexif is None:
        return False

    gps = {
        piexif.GPSIFD.GPSVersionID: (2, 3, 0, 0),
        piexif.GPSIFD.GPSLatitudeRef: "N" if latitude >= 0 else "S",
        piexif.GPSIFD.GPSLatitude: _dms(latitude),
        piexif.GPSIFD.GPSLongitudeRef: "E" if longitude >= 0 else "W",
        piexif.GPSIFD.GPSLongitude: _dms(longitude),
        piexif.GPSIFD.GPSTimeStamp: ((utc_time.hour, 1), (utc_time.minute, 1), (utc_time.second, 1)),
        piexif.GPSIFD.GPSDateStamp: utc_time.strftime("%Y:%m:%d"),
        piexif.GPSIFD.GPSSatellites: str(satellites),
        piexif.GPSIFD.GPSMapDatum: "WGS-84",
    }
    if altitude is not None:
        gps[piexif.GPSIFD.GPSAltitudeRef] = 0 if altitude >= 0 else 1
        gps[piexif.GPSIFD.GPSAltitude] = _rational(altitude)
    if fix_type in (2, 3):
        gps[piexif.GPSIFD.GPSMeasureMode] = str(fix_type)
    if hdop is not None:
        gps[piexif.GPSIFD.GPSDOP] = _rational(hdop)
    if speed_kmh is not None:
        gps[piexif.GPSIFD.GPSSpeedRef] = "K"
        gps[piexif.GPSIFD.GPSSpeed] = _rational(speed_kmh)
    if course is not None:
        gps[piexif.GPSIFD.GPSTrackRef] = "T"
        gps[piexif.GPSIFD.GPSTrack] = _rational(course)
    if view_dir is not None:
        gps[piexif.GPSIFD.GPSImgDirectionRef] = "T"
        gps[piexif.GPSIFD.GPSImgDirection] = _rational(view_dir)

    try:
        exif = piexif.load(path)
        exif["GPS"] = gps
        try:
            exif_bytes = piexif.dump(exif)
        except Exception:
            # Ungewöhnliche Kamera-Tags, die piexif nicht schreiben kann: nur das Nötigste behalten
            exif_bytes = piexif.dump({"0th": exif.get("0th", {}), "GPS": gps})
        piexif.insert(exif_bytes, path)
        return True
    except Exception as e:
        print("EXIF Fehler:", e)
        return False


def local_now():
    """Aktuelle Zeit (mit lokaler Zeitzone): Systemuhr, solange sie stimmt, sonst GPS-Zeit.
    Gibt (datetime, Quelle) zurück, Quelle = "System" oder "GPS"."""
    global clock_source
    system = datetime.now().astimezone()
    source, result = "System", system
    if gps_clock is not None:
        gps_dt, mono = gps_clock
        age = time.monotonic() - mono
        if age <= GPS_CLOCK_MAX_AGE_S:
            gps_now = (gps_dt + timedelta(seconds=age)).astimezone()
            diff = (system - gps_now).total_seconds()
            if abs(diff) > CLOCK_MAX_DIFF_S:
                source, result = "GPS", gps_now
                if clock_source != "GPS":
                    print(f"Systemuhr weicht {diff:+.0f} s von der GPS-Zeit ab – verwende GPS-Zeit.")
            elif clock_source == "GPS":
                print("Systemuhr stimmt wieder – verwende Systemzeit.")
    clock_source = source
    return result, source


def cpu_temperature():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read().strip()) / 1000, 1)
    except Exception:
        return None


def fsync_file(path):
    """Zwingt das Betriebssystem, die Datei jetzt auf die SD-Karte zu schreiben."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path, data):
    """Schreibt erst eine .tmp-Datei und benennt sie dann um. Bei Stromausfall gibt es
    danach entweder die alte/keine Datei oder die vollständige neue, nie eine halbe."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_file(os.path.dirname(path))   # auch die Umbenennung festschreiben


def is_record_json(name):
    return name.startswith("gps_") and name.endswith(".json") and ".jpg." not in name


def cleanup_queue():
    """Räumt beim Start auf, was ein Stromausfall mitten in einer Aufnahme hinterlassen hat:
    halbe .tmp-Dateien, Fotos ohne JSON (Aufnahme nicht fertig) und unlesbare JSON-Dateien."""
    if not os.path.isdir(QUEUE_DIR):
        return
    removed = 0
    for day in os.listdir(QUEUE_DIR):
        day_dir = os.path.join(QUEUE_DIR, day)
        if not os.path.isdir(day_dir):
            continue
        # 1. Durchgang: alles außer Fotos prüfen (JSON lesbar? sonst weg, ebenso .tmp usw.)
        for name in os.listdir(day_dir):
            if name.endswith(".jpg"):
                continue
            path = os.path.join(day_dir, name)
            ok = False
            if is_record_json(name):
                try:
                    with open(path, encoding="utf-8") as f:
                        json.load(f)
                    ok = True
                except Exception:
                    pass
            if not ok:
                os.remove(path)
                removed += 1
        # 2. Durchgang: Fotos ohne (gültige) JSON gehören zu keiner fertigen Aufnahme
        names = set(os.listdir(day_dir))
        for name in names:
            if name.endswith(".jpg") and name[:-4] + ".json" not in names:
                os.remove(os.path.join(day_dir, name))
                removed += 1
    if removed:
        print(f"Aufgeräumt: {removed} unvollständige Datei(en) vom letzten Stromausfall entfernt")


def create_record(trigger_text, record_no, moved_m):
    """Macht Foto + JSON-Datei in der lokalen Warteschlange."""
    now_local, time_source = local_now()
    lat_str = f"{latitude:.5f}"
    lon_str = f"{longitude:.5f}"
    base = f"gps_{now_local:%Y%m%d_%H%M%S}_{lat_str}_{lon_str}"
    day_dir = os.path.join(QUEUE_DIR, f"{now_local:%Y-%m-%d}")
    os.makedirs(day_dir, exist_ok=True)

    image_file = os.path.join(day_dir, base + ".jpg")
    json_file = os.path.join(day_dir, base + ".json")

    has_image, cam_meta = capture_image(image_file)
    acc, acc_source = accuracy_value(accuracy_m, hdop)

    # Kurs nur bei Bewegung sinnvoll, im Stand springt er zufällig herum
    moving = speed_kmh is not None and speed_kmh >= MIN_SPEED_FOR_COURSE_KMH
    course = round(course_deg, 1) if moving and course_deg is not None else None
    view_dir = round((course + CAMERA_MOUNT_OFFSET_DEG) % 360, 1) if course is not None else None

    img_w = img_h = img_bytes = None
    exif_gps = False
    if has_image:
        exif_gps = write_exif_gps(image_file, now_local.astimezone(timezone.utc), course, view_dir)
        img_w, img_h = jpeg_dimensions(image_file)
        img_w, img_h = img_w or IMAGE_WIDTH, img_h or IMAGE_HEIGHT
        img_bytes = os.path.getsize(image_file)   # nach dem EXIF-Schreiben messen
    fov_h, fov_v, fov_d = field_of_view(img_w, img_h) if has_image else (None, None, None)

    data = {
        "zeit": now_local.isoformat(timespec="seconds"),
        "zeit_utc": now_local.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "zeit_quelle": time_source,
        "breitengrad": round(latitude, 5),
        "laengengrad": round(longitude, 5),
        "hoehe_m": altitude,
        "genauigkeit_m": acc,
        "genauigkeit_quelle": acc_source,
        "hdop": hdop,
        "pdop": pdop,
        "vdop": vdop,
        "satelliten": satellites,
        "fix_art": {2: "2D", 3: "3D"}.get(fix_type),
        "fix_qualitaet": FIX_QUALITY_NAMES.get(fix_quality),
        "fix_alter_s": round(time.time() - last_fix_time, 1) if last_fix_time else None,
        "gps_zeit_utc": gps_time_utc,
        "geschwindigkeit_kmh": round(speed_kmh, 1) if speed_kmh is not None else None,
        "kurs_grad": course,
        "kamera_blickrichtung_grad": view_dir,
        "strecke_seit_letzter_aufnahme_m": round(moved_m, 1) if moved_m is not None else None,
        "aufnahme_nr": record_no,
        "ausloeser": trigger_text,
        "aufnahme_modus": MODE_NAMES[SEND_MODE],
        "einstellungen_version": config_version,
        "verbindung": get_connection_text(),
        "bild": base + ".jpg" if has_image else None,
        "bild_breite": img_w,
        "bild_hoehe": img_h,
        "bild_groesse_kb": round(img_bytes / 1024, 1) if img_bytes else None,
        "bild_qualitaet": IMAGE_QUALITY if has_image else None,
        "bild_exif_gps": exif_gps,
        "kamera_sensor": camera_sensor if has_image else None,
        "kamera_montage_grad": CAMERA_MOUNT_OFFSET_DEG,
        "bildwinkel_horizontal_grad": fov_h,
        "bildwinkel_vertikal_grad": fov_v,
        "bildwinkel_diagonal_grad": fov_d,
        **camera_settings(cam_meta),
        "geraet": socket.gethostname(),
        "cpu_temperatur_c": cpu_temperature(),
        "google_maps": f"https://www.google.com/maps?q={lat_str},{lon_str}",
    }

    # Foto sicher auf die Karte bringen, dann JSON zuletzt schreiben:
    # ist sie da, ist der Datensatz vollständig – auch nach einem Stromausfall
    if has_image:
        fsync_file(image_file)
    write_json_atomic(json_file, data)

    print(f"Gespeichert: {base} (Foto: {'ja' if has_image else 'nein'})")


def apply_config(path):
    """Übernimmt eine Einstellungsdatei aus der Web-App. Gibt True zurück, wenn sich etwas geändert hat.
    Ungültige Werte werden ignoriert, die bisherige Einstellung bleibt dann aktiv."""
    global CAPTURE_ACTIVE, SEND_MODE, INTERVAL, DISTANCE_M, MIN_PAUSE, MIN_SPEED_FOR_DISTANCE_KMH, config_version

    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        modes = {v: k for k, v in MODE_NAMES.items()}
        mode = modes[cfg["modus"]]
        interval = int(cfg["intervall_s"])
        distance = int(cfg["abstand_m"])
        pause = int(cfg.get("min_pause_s", MIN_PAUSE))
        min_speed = float(cfg.get("min_geschwindigkeit_kmh", MIN_SPEED_FOR_DISTANCE_KMH))
        version = int(cfg["version"])
        active = cfg.get("aktiv", True) is not False
        if not (5 <= interval <= 3600 and 1 <= distance <= 10000 and 0 <= pause <= 3600 and min_speed >= 0):
            raise ValueError("Wert außerhalb des erlaubten Bereichs")
    except Exception as e:
        print("Einstellung aus der Web-App ungültig, bleibe bei der bisherigen:", e)
        return False

    new = (active, mode, interval, distance, pause, min_speed, version)
    old = (CAPTURE_ACTIVE, SEND_MODE, INTERVAL, DISTANCE_M, MIN_PAUSE, MIN_SPEED_FOR_DISTANCE_KMH, config_version)
    if new == old:
        return False
    CAPTURE_ACTIVE, SEND_MODE, INTERVAL, DISTANCE_M, MIN_PAUSE, MIN_SPEED_FOR_DISTANCE_KMH, config_version = new
    print(f"Einstellung Version {version} übernommen: {mode_text()}")
    return True


def mode_text():
    if not CAPTURE_ACTIVE:
        return "Aufnahme pausiert"
    parts = []
    if SEND_MODE in ("time", "both"):
        parts.append(f"alle {INTERVAL} s")
    if SEND_MODE in ("distance", "both"):
        parts.append(f"alle {DISTANCE_M} m (ab {MIN_SPEED_FOR_DISTANCE_KMH:g} km/h, mind. {MIN_PAUSE} s Pause)")
    return " oder ".join(parts)


def write_status_file():
    """Status für die Web-App (wird beim nächsten Upload als status-<geraet>.json abgelegt)."""
    acc, _ = accuracy_value(accuracy_m, hdop)
    fix = latitude is not None and last_fix_time is not None and time.time() - last_fix_time < 10
    status = {
        "geraet": socket.gethostname(),
        "zeit": local_now()[0].isoformat(timespec="seconds"),
        "zeit_quelle": clock_source,
        "gestartet": started_at,
        "einstellungen_version": config_version,
        "aktiv": CAPTURE_ACTIVE,
        "modus": MODE_NAMES[SEND_MODE],
        "intervall_s": INTERVAL,
        "abstand_m": DISTANCE_M,
        "min_pause_s": MIN_PAUSE,
        "min_geschwindigkeit_kmh": MIN_SPEED_FOR_DISTANCE_KMH,
        "gps_fix": fix,
        "satelliten": satellites if fix else None,
        "genauigkeit_m": acc if fix else None,
        "breitengrad": round(latitude, 5) if fix else None,
        "laengengrad": round(longitude, 5) if fix else None,
        "geschwindigkeit_kmh": round(speed_kmh, 1) if fix and speed_kmh is not None else None,
        "aufnahmen_seit_start": record_no,
        "letzte_aufnahme": last_record_at,
        "letzter_upload": last_upload_at,
        "warteschlange": pending_after_upload,   # nach dem letzten Upload-Versuch noch nicht übertragen
        "kamera_sensor": camera_sensor,
        "verbindung": get_connection_text(),
        "cpu_temperatur_c": cpu_temperature(),
    }
    with open(LOCAL_STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)


def status_remote_name():
    host = "".join(c if c.isalnum() or c in "-_." else "_" for c in socket.gethostname())
    return f"status-{host}.json"


def upload_pending():
    """Eine SFTP-Sitzung für alles: wartende Fotos hochladen (danach lokal löschen), Status ablegen,
    Einstellung aus der Web-App holen und übernehmen.
    Gibt die Anzahl der noch wartenden Datensätze zurück."""
    global last_exchange, last_upload_at, pending_after_upload
    last_exchange = time.time()

    batch = [f"-mkdir {REMOTE_DIR}", f"-mkdir {REMOTE_CONFIG_DIR}"]
    uploaded = []   # (lokaler Pfad, ist JSON)
    if os.path.isdir(QUEUE_DIR):
        for day in sorted(os.listdir(QUEUE_DIR)):
            day_dir = os.path.join(QUEUE_DIR, day)
            if not os.path.isdir(day_dir):
                continue

            json_files = sorted(f for f in os.listdir(day_dir) if is_record_json(f))
            if not json_files:
                try:
                    os.rmdir(day_dir)
                except OSError:
                    pass
                continue

            batch.append(f"-mkdir {REMOTE_DIR}/{day}")
            # Bild zuerst, JSON danach: die WebApp sieht einen Datensatz erst, wenn er komplett ist
            for j in json_files:
                for name in (j[:-5] + ".jpg", j):
                    local = os.path.join(day_dir, name)
                    if os.path.exists(local):
                        batch.append(f'put "{local}" "{REMOTE_DIR}/{day}/{name}"')
                        uploaded.append((local, name.endswith(".json")))

    # Status und Einstellung: Fehler hier ("-") sollen den Foto-Upload nicht abbrechen
    try:
        write_status_file()
        batch.append(f'-put "{LOCAL_STATUS_FILE}" "{REMOTE_CONFIG_DIR}/{status_remote_name()}"')
    except Exception as e:
        print("Status Fehler:", e)
    download = LOCAL_CONFIG_FILE + ".download"
    if os.path.exists(download):
        os.remove(download)
    batch.append(f'-get "{REMOTE_CONFIG_DIR}/{REMOTE_CONFIG_FILE}" "{download}"')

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
        ok = result.returncode == 0
        if not ok:
            print("Upload Fehler:", result.stderr.strip()[-300:])
    except Exception as e:
        print("Upload Fehler:", e)
        ok = False

    if ok:
        for local, _ in uploaded:
            os.remove(local)
        records = sum(1 for _, is_json in uploaded if is_json)
        if records:
            print(f"Hochgeladen: {records} Datensatz/-sätze nach {REMOTE_DIR}/")
        last_upload_at = local_now()[0].isoformat(timespec="seconds")

    # Neue Einstellung übernehmen und lokal für den nächsten Start behalten
    if os.path.exists(download):
        if apply_config(download):
            os.replace(download, LOCAL_CONFIG_FILE)
            last_exchange = 0   # gleich nochmal melden, damit die Web-App die neue Version sieht
        else:
            os.remove(download)

    pending_after_upload = count_pending()
    return pending_after_upload


def count_pending():
    total = 0
    if os.path.isdir(QUEUE_DIR):
        for day in os.listdir(QUEUE_DIR):
            day_dir = os.path.join(QUEUE_DIR, day)
            if os.path.isdir(day_dir):
                total += sum(1 for f in os.listdir(day_dir) if is_record_json(f))
    return total


print("GPS-Foto-Tracker (Storage Box) gestartet ...")

started_at = datetime.now().astimezone().isoformat(timespec="seconds")
record_no = 0
last_record = 0
last_record_at = None
last_upload_at = None
last_exchange = 0
pending_after_upload = 0

try:
    if SEND_MODE not in MODE_NAMES:
        raise SystemExit(f'Ungültiger SEND_MODE "{SEND_MODE}" – erlaubt sind "time", "distance" oder "both".')

    # Zuletzt aus der Web-App geholte Einstellung (gilt auch ohne Netz)
    if os.path.exists(LOCAL_CONFIG_FILE):
        apply_config(LOCAL_CONFIG_FILE)

    print(f"Modus: {mode_text()}" + (f" (Einstellung Version {config_version})" if config_version else " (Startwerte aus dem Skript)"))
    print(f"Ziel: {STORAGEBOX_USER}@{STORAGEBOX_HOST}:{REMOTE_DIR}/")

    if CAMERA_ENABLED:
        camera_sensor = detect_camera_sensor()
        fov = field_of_view(IMAGE_WIDTH, IMAGE_HEIGHT)
        print(f"Kamera: {camera_sensor or 'nicht erkannt'}, Bildwinkel: "
              + (f"{fov[0]}° x {fov[1]}°" if fov[0] else "unbekannt (CAMERA_HFOV_DEG/VFOV_DEG setzen)"))
        if piexif is None:
            print("Hinweis: piexif fehlt, Fotos bekommen keine GPS-EXIF-Daten "
                  "(installieren mit: venv/bin/pip install piexif)")

    # Reste vom letzten Lauf aufräumen und hochladen, Einstellung holen, Status melden
    cleanup_queue()
    pending = upload_pending()
    if pending:
        print(f"{pending} Datensatz/-sätze warten noch auf Upload.")

    gps = serial.Serial(GPS_PORT, BAUDRATE, timeout=2)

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
                        fix_quality = int(msg.gps_qual)
                        last_fix_time = time.time()

                elif isinstance(msg, pynmea2.types.talker.RMC):

                    if msg.status == "A":
                        knots = to_float(msg.spd_over_grnd)
                        if knots is not None:
                            speed_kmh = knots * 1.852
                        course_deg = to_float(msg.true_course)
                        if msg.datestamp and msg.timestamp:
                            gps_dt = datetime.combine(
                                msg.datestamp, msg.timestamp
                            ).replace(tzinfo=timezone.utc)
                            gps_time_utc = gps_dt.isoformat(timespec="seconds")
                            gps_clock = (gps_dt, time.monotonic())

                elif isinstance(msg, pynmea2.types.talker.VTG):

                    kmh = to_float(msg.spd_over_grnd_kmph)
                    if kmh is not None:
                        speed_kmh = kmh
                    track = to_float(msg.true_track)
                    if track is not None:
                        course_deg = track

                elif isinstance(msg, pynmea2.types.talker.GSA):

                    fix_type = int(msg.mode_fix_type) if msg.mode_fix_type else None
                    pdop = to_float(msg.pdop)
                    vdop = to_float(msg.vdop)

                elif isinstance(msg, pynmea2.types.talker.GST):

                    if msg.std_dev_latitude and msg.std_dev_longitude:
                        accuracy_m = math.hypot(
                            float(msg.std_dev_latitude),
                            float(msg.std_dev_longitude)
                        )

            except (pynmea2.ParseError, ValueError):
                pass

        now = time.time()

        # Regelmäßig: wartende Uploads erneut versuchen (z. B. nach Funkloch),
        # neue Einstellung aus der Web-App holen, Status melden – auch im Stand und ohne GPS-Fix
        if now - last_exchange >= EXCHANGE_INTERVAL:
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
        moved = None
        if last_sent_lat is not None:
            moved = distance_m(last_sent_lat, last_sent_lon, latitude, longitude)

        if not CAPTURE_ACTIVE:
            pass  # pausiert über die Web-App

        elif SEND_MODE in ("distance", "both") and last_sent_lat is None:
            due = True
            trigger_text = "erste Position nach dem Start"

        else:
            # Nach Strecke nur bei Fahrt: im Stand springt die GPS-Position um einige Meter
            # (ohne Geschwindigkeitsangabe vom Empfänger wird nicht geprüft)
            moving = speed_kmh is None or speed_kmh >= MIN_SPEED_FOR_DISTANCE_KMH
            if (SEND_MODE in ("distance", "both") and moved is not None and moved >= DISTANCE_M
                    and moving and now - last_record >= MIN_PAUSE):
                due = True
                trigger_text = f"{moved:.0f} m seit letzter Aufnahme (Schwelle {DISTANCE_M} m)"
            elif SEND_MODE in ("time", "both") and now - last_record >= INTERVAL:
                due = True
                trigger_text = f"Zeitintervall {INTERVAL} s"

        if due:

            accuracy_text = format_accuracy(accuracy_m, hdop)

            print("Neue Position:")
            print(f"{latitude:.5f}, {longitude:.5f}  Genauigkeit: {accuracy_text}  ({trigger_text})")

            record_no += 1
            create_record(trigger_text, record_no, moved)
            pending = upload_pending()
            if pending:
                print(f"{pending} Datensatz/-sätze warten auf Upload (keine Verbindung?).")

            last_record = time.time()
            last_record_at = local_now()[0].isoformat(timespec="seconds")
            last_sent_lat = latitude
            last_sent_lon = longitude

except KeyboardInterrupt:
    print("GPS-Tracker beendet.")

finally:
    if 'gps' in locals() and gps.is_open:
        gps.close()
