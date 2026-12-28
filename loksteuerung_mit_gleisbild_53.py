import json
import logging
import os
import queue
import re
import shutil
import socket
import struct
import sys
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from tkinter import filedialog, font as tkfont, messagebox, simpledialog, ttk

# Optionales Pillow-Paket für JPG/WEBP/BMP-Unterstützung (Fallback auf PNG/GIF über Tkinter)
try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Verzeichnis des laufenden Programms ermitteln
# Als fertiges Programm (PyInstaller) gelten die Dateien neben der Programmdatei
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    # Unter macOS liegt sys.executable in "Loksteuerung.app/Contents/MacOS" -> 3 Ebenen hoch gehen
    if sys.platform == "darwin" and APP_DIR.endswith(os.path.join("Contents", "MacOS")):
        APP_DIR = os.path.abspath(os.path.join(APP_DIR, "../../.."))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(APP_DIR, "loksteuerung_config.json")
MAPS_DIR = os.path.join(APP_DIR, "Maps")
IMAGES_DIR = os.path.join(APP_DIR, "Images")
LOG_DIR = os.path.join(APP_DIR, "Log")
log = logging.getLogger("loksteuerung")


def setup_logging():
    """Schreibt nach Log/loksteuerung.log (max. 1 MB, 5 ältere Dateien bleiben erhalten)."""
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        handler = RotatingFileHandler(
            os.path.join(LOG_DIR, "loksteuerung.log"), maxBytes=1_000_000, backupCount=5, encoding="utf-8"
        )
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%d.%m.%Y %H:%M:%S"))
    log.addHandler(handler)

    def log_crash(exc_type, value, tb):
        log.critical("Unbehandelter Fehler", exc_info=(exc_type, value, tb))
        sys.__excepthook__(exc_type, value, tb)

    sys.excepthook = log_crash
    threading.excepthook = lambda a: log_crash(a.exc_type, a.exc_value, a.exc_traceback)

MAX_FUNC_NUM = 39  # F0 bis F39
GRID_ROWS = 20
GRID_COLS = 20
CELL_SIZE = 32
# Elemente mit Besetztmeldung (Modul/Eingang statt DCC-Adresse)
RAIL_TYPES = ("straight_h", "curve_diag_l", "curve_short", "curve_l", "curve_r")
TURNOUT_TYPES = ("turnout_r1", "turnout_l2", "turnout_3way", "double_slip")
# Alle Elemente, die zusätzlich oder ausschließlich Modul/Eingang für Besetztmeldung nutzen
OCCUPANCY_TYPES = RAIL_TYPES + TURNOUT_TYPES + ("buffer_l", "train")
# 0x01 Fahren/Schalten, 0x02 R-Bus, 0x04 RailCom, 0x80000 CAN-Besetztmelder
BROADCAST_FLAGS = 0x00080007
# Spalten der Lokverwaltung (Titel, Breite in Pixeln)
LOCO_COLUMNS = (("Adresse", 70), ("Lokname", 180), ("Hersteller", 140), ("Artikel-Nr.", 110), ("Funktionen", 320))
LOCO_ROW_HEIGHT = 26

AVAILABLE_SYMBOLS = [
    ("", "Kein Symbol"),
    ("📢", "📢 Bahnhofsansage"),
    ("🔋", "🔋 Batterie / Hauptschalter"),
    ("🛑", "🛑 Bremse"),
    ("💨", "💨 Dampf"),
    ("🌬️", "🌬️ Druckluft"),
    ("🪟", "🪟 Fenster"),
    ("🔦", "🔦 Fernlicht"),
    ("🔥", "🔥 Feuerbüchse"),
    ("🕯️", "🕯️ Führerstandsbeleuchtung"),
    ("📻", "📻 Funk / Zugfunk"),
    ("🔔", "🔔 Glocke / Läutewerk"),
    ("📯", "📯 Horn / Typhon"),
    ("🛋️", "🛋️ Innenbeleuchtung"),
    ("⚙️", "⚙️ Kompressor / Luftpumpe"),
    ("⛓️", "⛓️ Kuppeln"),
    ("🔗", "🔗 Kupplungswalzer"),
    ("〰️", "〰️ Kurvenquietschen"),
    ("🔊", "🔊 Lauter"),
    ("🔇", "🔇 Lautlos (Mute, Tunnel)"),
    ("🔉", "🔉 Leiser"),
    ("❄️", "❄️ Lüfter"),
    ("🛢️", "🛢️ Öl / Betriebsstoffe"),
    ("⚡", "⚡ Pantograph"),
    ("🐢", "🐢 Rangiergang"),
    ("💨", "💨 Rauchgenerator / Dampf"),
    ("⏳", "⏳ Sanden"),
    ("😙", "😙 Schaffnerpfiff"),
    ("🛤️", "🛤️ Schienenstoß"),
    ("🔴", "🔴 Schlusslicht"),
    ("🔊", "🔊 Sound / Motor"),
    ("💡", "💡 Spitzenlicht"),
    ("🚪", "🚪 Türen öffnen/schließen"),
]


TRACK_ELEMENTS = [
    ("empty", "Leer (löschen)"),
    ("straight_h", "Schiene"),
    ("train", "Zug"),
    ("curve_diag_l", "Kurve (╲)"),
    ("curve_short", "Kurve kurz"),
    ("curve_l", "Kurve L"),
    ("curve_r", "Kurve R"),
    ("turnout_r1", "Weiche rechts"),
    ("turnout_l2", "Weiche links"),
    ("turnout_3way", "Dreiwegeweiche"),
    ("double_slip", "Kreuzungsweiche (DKW)"),
    ("buffer_l", "Prellbock links (├)"),
    ("circle", "Rundes Symbol"),
    ("lamp", "Lampe"),
    ("signal", "Signal (Rot/Grün)"),
]



# Fenstersymbol: Diesellok V100 der DR in Seitenansicht, 64x64 (x1, y1, x2, y2, Farbe)
V100_ICON_RECTS = [
    # Vorbauten (links lang, rechts kurz) mit Dach
    (3, 27, 36, 41, "#b3261e"), (49, 27, 61, 41, "#b3261e"),
    (4, 25, 36, 27, "#6b6f73"), (49, 25, 60, 27, "#6b6f73"),
    (10, 21, 14, 25, "#3a3d40"),
    # Außermittiges Führerhaus
    (36, 19, 49, 41, "#b3261e"), (35, 16, 50, 19, "#6b6f73"),
    (38, 21, 42, 28, "#a9d4f5"), (43, 21, 47, 28, "#a9d4f5"),
    # Zierstreifen und Lüftergitter
    (3, 34, 61, 37, "#f2e8c9"),
    (8, 29, 9, 33, "#5c120e"), (12, 29, 13, 33, "#5c120e"),
    (16, 29, 17, 33, "#5c120e"), (20, 29, 21, 33, "#5c120e"),
    # Lampen
    (3, 29, 5, 31, "#ffe066"), (59, 29, 61, 31, "#ffe066"),
    # Rahmen, Puffer, Tank
    (2, 41, 62, 44, "#222222"), (0, 41, 2, 44, "#555555"), (62, 41, 64, 44, "#555555"),
    (26, 44, 39, 50, "#333333"),
    # Drehgestelle
    (5, 44, 24, 48, "#222222"), (41, 44, 60, 48, "#222222"),
]
V100_ICON_WHEELS = [9, 19, 45, 55]  # Mittelpunkte x, gemeinsame Höhe y = 49


def create_v100_icon(root):
    icon = tk.PhotoImage(master=root, width=64, height=64)
    for x1, y1, x2, y2, color in V100_ICON_RECTS:
        icon.put(color, to=(x1, y1, x2, y2))
    for cx in V100_ICON_WHEELS:
        for dy in range(-4, 5):
            half = int((20 - dy * dy) ** 0.5)
            icon.put("#111111", to=(cx - half, 49 + dy, cx + half + 1, 50 + dy))
        icon.put("#9a9a9a", to=(cx - 1, 48, cx + 2, 51))
    return icon


PROTOCOLS = ("Z21", "Piko", "ESU ECoS", "WiThrottle")  # Z21-LAN (UDP 21105)
ECOS_PROTOCOL = "ESU ECoS"
ECOS_PORT = 15471
WITHROTTLE_PROTOCOL = "WiThrottle"
WITHROTTLE_PORT = 12090  # abweichender Port im IP-Feld möglich: 192.168.0.5:12091
PIKO_PROTOCOL = "Piko"
PIKO_PORT = 55566


class PikoClient:
    """Übersetzt die Z21-Befehle des Programms in das TCP-Protokoll der PIKO SmartBox wlan."""

    def __init__(self, app, target):
        host, _, port = target.partition(":")
        self.app, self.host = app, host
        self.port = int(port) if port.isdigit() else PIKO_PORT
        self.out = queue.Queue()
        self.alive = True
        self.answered = False
        self.locos = {}       # DCC-Adresse (int) -> interne PIKO-ID (z. B. "00A7")
        self.loco_names = {}  # interne PIKO-ID -> Lokname
        self.current_id = None
        self.state = [1, 0, {}]  # [Richtung (1=Vorwärts), Fahrstufe (0..28), Funktionen]

        # Beim Verbinden Geräte-Info und gespeicherte Lok-Datenbank abfragen
        self.send("FEFE00")
        self.send("0B0200")
        threading.Thread(target=self.run, daemon=True).start()

    def send(self, payload_ascii: str):
        self.out.put(payload_ascii)

    def close(self):
        self.alive = False

    def ui(self, func, *args):
        self.app.root.after(0, lambda: self.alive and func(*args))

    def run(self):
        try:
            with socket.create_connection((self.host, self.port), timeout=3) as sock:
                sock.settimeout(0.05)
                buffer, last_beat = b"", time.monotonic()
                while self.alive or not self.out.empty():
                    # Alle 3 Sekunden Keep-Alive (0E0000) wie der SmartController senden
                    if time.monotonic() - last_beat >= 3.0:
                        self.send("0E0000")
                        last_beat = time.monotonic()

                    while not self.out.empty():
                        cmd = self.out.get()
                        sock.sendall(b"\x02" + cmd.encode("ascii") + b"\x03")

                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break

                    self.app.last_rx_time = time.monotonic()
                    buffer += data
                    while b"\x03" in buffer:
                        raw_pkt, buffer = buffer.split(b"\x03", 1)
                        if b"\x02" in raw_pkt:
                            msg = raw_pkt.split(b"\x02")[-1].decode("ascii", errors="ignore")
                            if msg:
                                self.ui(self.handle, msg)
        except OSError as e:
            if self.alive:
                self.ui(self.app.log_once, f"PIKO {self.host}:{self.port}: {e}")
        finally:
            self.app.root.after(0, self.closed)

    def closed(self):
        self.alive = False

    def handle(self, msg: str):
        app = self.app
        if not self.answered:
            self.answered = True
            app.central_serial = "PIKO"
            app.confirm_connection()

        # Geräte-Info / Seriennummer (FEFE0D...)
        if msg.startswith("FEFE0D") and len(msg) >= 22:
            app.central_serial = msg[14:22]
            app.update_status_label("Status: Verbunden", "green")

        # Gleisspannung aus Keep-Alive (0E0003...) oder Schaltantwort (FE0203... / FE0204...)
        elif msg.startswith("0E0003") and len(msg) >= 10:
            power_on = 1 if msg[8:10] == "09" else 0
            app.parse_z21_packets(struct.pack("<HHBB", 7, 0x40, 0x61, power_on) + b"\0")
        elif msg.startswith(("FE0203", "FE0204")) and len(msg) >= 10:
            power_on = 1 if msg[8:10] == "09" else 0
            app.parse_z21_packets(struct.pack("<HHBB", 7, 0x40, 0x61, power_on) + b"\0")

        # Lok-ID aus Datenbank-Übersicht (0B010E...) -> Name & DCC-Adresse anfordern
        elif msg.startswith("0B010E") and len(msg) >= 14:
            lok_id = msg[10:14].upper()
            self.send(f"0B0D02{lok_id}")
            self.send(f"0B0B02{lok_id}")

        # Lokname auslesen (0B0D1F...)
        elif msg.startswith("0B0D1F") and len(msg) >= 16:
            lok_id = msg[10:14].upper()
            try:
                name = bytes.fromhex(msg[14:]).split(b"\x00")[0].decode("utf-8", errors="ignore").strip()
                if name:
                    self.loco_names[lok_id] = name
            except ValueError:
                pass

        # Lok-Parameter inkl. DCC-Adresse auslesen (0B0B97...)
        elif msg.startswith("0B0B97") and len(msg) >= 18:
            lok_id = msg[10:14].upper()
            try:
                dcc_addr = int(msg[16:18], 16)
                if 1 <= dcc_addr <= 9999:
                    self.locos[dcc_addr] = lok_id
                    if str(dcc_addr) not in app.config_data.get("locos", {}):
                        app.config_data.setdefault("locos", {})[str(dcc_addr)] = {
                            "name": self.loco_names.get(lok_id, f"PIKO {lok_id}"),
                            "manufacturer": "PIKO",
                            "article_no": "",
                            "image": "",
                            "functions": {},
                        }
                        app.refresh_loco_dropdown()
            except ValueError:
                pass

        # Rückmeldung Lok-Fahrt vom Handregler (0B0304...)
        elif msg.startswith("0B0304") and len(msg) >= 16:
            if msg[10:14].upper() == self.current_id:
                val = int(msg[14:16], 16)
                self.state[0] = (val >> 7) & 1
                step28 = val & 0x7F
                self.state[1] = min(126, round(step28 * 126 / 28))
                app.apply_loco_feedback(self.state[0], self.state[1], self.state[2])
                
        # Rückmeldung Lok-Funktion EIN/AUS vom Handregler oder Statusabfrage
        elif msg.startswith(("0B0604", "0B0704")) and len(msg) >= 16:
            if msg[10:14].upper() == self.current_id:
                f_num = int(msg[14:16], 16)
                self.state[2][f_num] = msg.startswith("0B0604")
                app.apply_loco_feedback(self.state[0], self.state[1], self.state[2])

        # Funktions-Bitmaske aus Statusantwort (0B31...)
        elif msg.startswith("0B31") and len(msg) >= 22:
            if msg[10:14].upper() == self.current_id:
                try:
                    mask = int(msg[14:22], 16)
                    for f_num in range(29):
                        self.state[2][f_num] = bool((mask >> f_num) & 1)
                    app.apply_loco_feedback(self.state[0], self.state[1], self.state[2])
                except ValueError:
                    pass
                

    def z21(self, header: int, data: bytes):
        """Nimmt Z21-Pakete der Hauptanwendung entgegen und übersetzt sie für PIKO."""
        if header == 0x0010:
            self.send("FEFE00")
        elif header == 0x0030:
            self.close()
        elif header == 0x0040 and len(data) >= 2:
            x = data[:-1]
            # Gleisspannung EIN (0x81) / AUS (0x80)
            if x[:1] == b"\x21" and x[1] in (0x80, 0x81):
                self.send("FE02020902" if x[1] == 0x81 else "FE02020000")
            # Weiche / Schaltartikel schalten (0x53)
            elif x[:1] == b"\x53" and (x[3] & 0x08):
                addr = ((x[1] << 8) | x[2]) + 1
                stellung = "01" if (x[3] & 0x01) else "00"
                self.send(f"0B0A03{addr:04X}{stellung}")
            # Lok-Steuerung (0xE3 = Info abfragen, 0xE4 = Fahren / Funktionen)
            elif x[:1] in (b"\xe3", b"\xe4") and len(x) >= 4:
                self.loco_command(x)

    def loco_command(self, x: bytes):
        dcc_addr = ((x[2] & 0x3F) << 8) | x[3]
        # Falls DCC-Adresse in der PIKO-Datenbank bekannt ist -> interne ID nutzen, sonst Hex-Adresse
        lok_id = self.locos.get(dcc_addr, f"{dcc_addr:04X}")

        if x[0] == 0xE3:
            if self.current_id != lok_id:
                self.state = [1, 0, {}]
            self.current_id = lok_id
            self.send(f"0E0802{lok_id}")
            self.send(f"0B3102{lok_id}")
            return

        self.current_id = lok_id
        # Fahrstufe & Richtung (0xE4 0x13)
        if x[1] == 0x13 and len(x) >= 5:
            direction = (x[4] >> 7) & 1
            speed126 = max(0, (x[4] & 0x7F) - 1)
            step28 = 0 if speed126 == 0 else max(1, min(28, round(speed126 * 28 / 126)))
            wert = (0x80 if direction else 0x00) | step28
            self.state[0], self.state[1] = direction, speed126
            self.send(f"0B0303{lok_id}{wert:02X}")

        # Funktionen F0–F28 (0xE4 0xF8) -> Handregler-Logik: 0B06 = EIN, 0B07 = AUS
        elif x[1] == 0xF8 and len(x) >= 5:
            num, mode = x[4] & 0x3F, x[4] >> 6
            on = (not self.state[2].get(num, False)) if mode == 2 else (mode == 1)
            self.state[2][num] = on
            if num <= 28:
                cmd = "0B0603" if on else "0B0703"
                self.send(f"{cmd}{lok_id}{num:02X}")


class EcosClient:
    """Übersetzt die Z21-Befehle des Programms in das Textprotokoll der ECoS (TCP)."""

    def __init__(self, app, ip):
        self.app, self.ip = app, ip
        self.out = queue.Queue()
        self.alive = True
        self.answered = False
        self.locos = {}      # DCC-Adresse -> Objekt-ID
        self.modules = {}    # Modul-ID -> (erster Kontakt ab 0, Anzahl Ports)
        self.current = None  # [ID, Richtung, Fahrstufe, Funktionen]
        self.wanted = None
        for cmd in ("request(1, view)", "get(1, status)", "queryObjects(10, addr)",
                    "request(11, view)", "queryObjects(26, ports)"):
            self.send(cmd)
        threading.Thread(target=self.run, daemon=True).start()

    def send(self, cmd):
        self.out.put(cmd)

    def close(self):
        self.alive = False

    def ui(self, func, *args):
        self.app.root.after(0, lambda: self.alive and func(*args))

    def run(self):
        try:
            with socket.create_connection((self.ip, ECOS_PORT), timeout=3) as sock:
                sock.settimeout(0.05)
                buffer, block = b"", None
                while self.alive or not self.out.empty():
                    while not self.out.empty():
                        sock.sendall((self.out.get() + "\n").encode("utf-8"))
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    self.app.last_rx_time = time.monotonic()
                    *lines, buffer = (buffer + data).split(b"\n")
                    for line in (x.decode("utf-8", "replace").strip() for x in lines):
                        if line.startswith(("<REPLY", "<EVENT")):
                            block = [line]
                        elif line.startswith("<END") and block:
                            self.ui(self.handle, block[0], block[1:], line)
                            block = None
                        elif block:
                            block.append(line)
        except OSError as e:
            if self.alive:
                self.ui(self.app.log_once, f"ECoS {self.ip}: {e}")
        finally:
            self.app.root.after(0, self.closed)

    def closed(self):
        self.alive = False

    def handle(self, head, lines, end):
        app = self.app
        if not self.answered:
            self.answered = True
            app.central_serial = "ECoS"
            app.confirm_connection()
        if not end.startswith("<END 0"):
            app.log_once(f"ECoS meldet Fehler: {head} {end}")
            return
        for line in lines:
            first, _, rest = line.partition(" ")
            if not first.isdigit():
                continue
            oid = int(first)
            values = re.findall(r"(\w+)\[([^\]]*)\]", rest)
            for key, value in values:
                if oid == 1 and key == "status":
                    app.parse_z21_packets(struct.pack("<HHBB", 7, 0x40, 0x61, int(value == "GO")) + b"\0")
                elif oid == 11 and key == "switch":
                    match = re.fullmatch(r"DCC(\d+)([rg])", value)
                    if match:
                        app.sync_turnout_from_feedback(match[1], int(match[2] == "g"))
                elif key == "addr" and "queryObjects(10" in head and value.isdigit():
                    self.locos[int(value)] = oid
                    if self.wanted == int(value):
                        self.select_loco(self.wanted)
                elif key == "ports" and value.isdigit():
                    start = sum(count for _, count in self.modules.values())
                    self.modules[oid] = (start, int(value))
                    self.send(f"request({oid}, view)")
                    self.send(f"get({oid}, state)")
                elif key == "state" and oid in self.modules:
                    self.feedback(oid, int(value, 16))
                elif self.current and oid == self.current[0]:
                    self.loco_value(key, value)
        if self.current and any(x.startswith(f"{self.current[0]} ") for x in lines):
            app.apply_loco_feedback(self.current[1], self.current[2], self.current[3])

    def feedback(self, oid, mask):
        """Kontakte fortlaufend zählen und in Modul/Eingang (je 8) umrechnen."""
        start, count = self.modules[oid]
        changed = set()
        for bit in range(count):
            key = ((start + bit) // 8 + 1, (start + bit) % 8 + 1)
            value = bool(mask >> bit & 1)
            if self.app.rbus_occupied.get(key, False) != value:
                self.app.rbus_occupied[key] = value
                changed.add(key)
        if changed:
            self.app.redraw_feedback(changed)

    def loco_value(self, key, value):
        if key == "speedstep" and value.isdigit():
            self.current[2] = min(126, int(value))
        elif key == "dir":
            self.current[1] = 0 if value == "1" else 1
        elif key == "func":
            parts = [p.strip() for p in value.split(",")]
            if len(parts) == 2 and all(p.isdigit() for p in parts):
                self.current[3][int(parts[0])] = parts[1] == "1"

    def select_loco(self, addr):
        self.wanted = addr
        oid = self.locos.get(addr)
        if oid is None:
            self.current = None
            return
        if self.current and self.current[0] != oid:
            self.send(f"release({self.current[0]}, view, control)")
        self.current = [oid, 1, 0, {}]
        self.send(f"request({oid}, view, control, force)")
        self.send(f"get({oid}, speedstep, dir)")
        for num in range(MAX_FUNC_NUM + 1):
            self.send(f"get({oid}, func[{num}])")

    def z21(self, header, data):
        """Nimmt ein Z21-Paket des Programms entgegen."""
        if header == 0x0010:
            self.send("get(1, status)")
        elif header == 0x0081 and data[:1] == b"\0":
            for oid in self.modules:
                self.send(f"get({oid}, state)")
        elif header == 0x0030:
            self.close()
        elif header == 0x0040:
            x = data[:-1]
            if x[:1] == b"\x21" and x[1] in (0x80, 0x81):
                self.send("set(1, go)" if x[1] == 0x81 else "set(1, stop)")
            elif x[:1] == b"\x53" and x[3] & 0x08:
                addr = ((x[1] << 8) | x[2]) + 1
                self.send(f"set(11, switch[DCC{addr}{'g' if x[3] & 1 else 'r'}])")
            elif x[:1] in (b"\xe3", b"\xe4"):
                self.loco_command(x)

    def loco_command(self, x):
        addr = ((x[2] & 0x3F) << 8) | x[3]
        if x[0] == 0xE3:
            self.select_loco(addr)
            return
        if addr not in self.locos:
            self.app.log_once(f"Lok {addr} ist in der ECoS nicht angelegt")
            self.app.read_status_label.config(text=f"Lok {addr} fehlt in der ECoS", foreground="red")
            return
        if not self.current or self.current[0] != self.locos[addr]:
            self.select_loco(addr)
        oid = self.current[0]
        if x[1] == 0x13:
            self.current[1], self.current[2] = x[4] >> 7, max(0, (x[4] & 0x7F) - 1)
            self.send(f"set({oid}, dir[{0 if self.current[1] else 1}])")
            self.send(f"set({oid}, speedstep[{self.current[2]}])")
        elif x[1] == 0xF8:
            num, mode = x[4] & 0x3F, x[4] >> 6
            state = not self.current[3].get(num, False) if mode == 2 else mode == 1
            self.current[3][num] = state
            self.send(f"set({oid}, func[{num}, {int(state)}])")


class WiThrottleClient:
    """Übersetzt die Z21-Befehle des Programms in das WiThrottle-Protokoll (TCP)."""

    def __init__(self, app, target):
        host, _, port = target.partition(":")
        self.app, self.host = app, host
        self.port = int(port) if port.isdigit() else WITHROTTLE_PORT
        self.out = queue.Queue()
        self.alive = True
        self.answered = False
        self.interval = 0
        self.key = None  # übernommene Lok, z. B. "S3" oder "L1234"
        self.state = [1, 0, {}]  # Richtung, Fahrstufe, Funktionen
        self.send("NLoksteuerung")
        self.send(f"HULoksteuerung-{os.getpid()}")
        threading.Thread(target=self.run, daemon=True).start()

    def send(self, cmd):
        self.out.put(cmd)

    def close(self):
        if self.alive:
            if self.key:
                self.send("M0-*<;>r")
            self.send("Q")
        self.alive = False

    def ui(self, func, *args):
        self.app.root.after(0, lambda: self.alive and func(*args))

    def run(self):
        try:
            with socket.create_connection((self.host, self.port), timeout=3) as sock:
                sock.settimeout(0.05)
                buffer, last_beat = b"", time.monotonic()
                while self.alive or not self.out.empty():
                    if self.interval and time.monotonic() - last_beat > self.interval / 2:
                        self.send("*")
                        last_beat = time.monotonic()
                    while not self.out.empty():
                        sock.sendall((self.out.get() + "\n").encode("utf-8"))
                    # Server schweigen oft lange: offene Verbindung gilt als erreichbar
                    if self.answered:
                        self.app.last_rx_time = time.monotonic()
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    *lines, buffer = (buffer + data).split(b"\n")
                    for line in lines:
                        text = line.decode("utf-8", "replace").strip()
                        if text:
                            self.answered = True
                            self.ui(self.handle, text)
        except OSError as e:
            if self.alive:
                self.ui(self.app.log_once, f"WiThrottle {self.host}:{self.port}: {e}")
        finally:
            self.app.root.after(0, self.closed)

    def closed(self):
        self.alive = False

    def handle(self, line):
        app = self.app
        if not app.is_connected:
            app.central_serial = "WiThrottle"
            app.confirm_connection()
        if line.startswith("*") and line[1:].isdigit():
            self.interval = int(line[1:])
            if self.interval:
                self.send("*+")
        elif line in ("PPA0", "PPA1"):
            app.parse_z21_packets(struct.pack("<HHBB", 7, 0x40, 0x61, int(line[-1])) + b"\0")
        elif line.startswith("PTA") and line[3:4] in ("2", "4"):
            match = re.search(r"(\d+)$", line[4:])
            if match:
                app.sync_turnout_from_feedback(match[1], int(line[3] == "2"))
        elif line.startswith("M0S"):
            app.log_once(f"Lok {self.key} wird von einem anderen Regler benutzt")
            app.read_status_label.config(text=f"Lok {self.key} ist belegt", foreground="red")
            self.key = None
        elif line.startswith("M0A") and "<;>" in line:
            key, value = line[3:].split("<;>", 1)
            if key == self.key and self.loco_value(value):
                app.apply_loco_feedback(*self.state)
        elif line.startswith("HM"):
            app.log_once(f"WiThrottle: {line[2:]}")

    def loco_value(self, value) -> bool:
        kind, number = value[:1], value[1:]
        if kind == "V" and number.lstrip("-").isdigit():
            self.state[1] = min(126, max(0, int(number)))
        elif kind == "R" and number in ("0", "1"):
            self.state[0] = int(number)
        elif kind == "F" and number.isdigit() and len(number) > 1:
            self.state[2][int(number[1:])] = number[0] == "1"
        else:
            return False
        return True

    def acquire(self, addr):
        key = f"{'L' if addr > 127 else 'S'}{addr}"
        if key == self.key:
            self.send(f"M0A{key}<;>qV")
            self.send(f"M0A{key}<;>qR")
            self.app.apply_loco_feedback(*self.state)
            return
        if self.key:
            self.send("M0-*<;>r")
        self.key, self.state = key, [1, 0, {}]
        self.send(f"M0+{key}<;>{key}")

    def z21(self, header, data):
        """Nimmt ein Z21-Paket des Programms entgegen."""
        if header == 0x0030:
            self.close()
            return
        if header != 0x0040:
            return  # Rückmelder und Seriennummer kennt WiThrottle nicht
        x = data[:-1]
        if x[:1] == b"\x21" and x[1] in (0x80, 0x81):
            self.send(f"PPA{x[1] & 1}")
        elif x[:1] == b"\x53" and x[3] & 0x08:
            addr = ((x[1] << 8) | x[2]) + 1
            self.send(f"PTA{'C' if x[3] & 1 else 'T'}{addr}")
        elif x[:1] == b"\xe3":
            self.acquire(((x[2] & 0x3F) << 8) | x[3])
        elif x[:1] == b"\xe4":
            addr = ((x[2] & 0x3F) << 8) | x[3]
            if self.key is None or int(self.key[1:]) != addr:
                self.acquire(addr)
            prefix = f"M0A{self.key}<;>"
            if x[1] == 0x13:
                self.state[0], self.state[1] = x[4] >> 7, max(0, (x[4] & 0x7F) - 1)
                self.send(f"{prefix}R{self.state[0]}")
                self.send(f"{prefix}V{self.state[1]}")
            elif x[1] == 0xF8:
                num, mode = x[4] & 0x3F, x[4] >> 6
                on = not self.state[2].get(num, False) if mode == 2 else mode == 1
                self.state[2][num] = on
                self.send(f"{prefix}f{int(on)}{num}")


# Protokolle, die nicht über Z21-UDP laufen
TCP_CLIENTS = {
       PIKO_PROTOCOL: PikoClient,
       ECOS_PROTOCOL: EcosClient,
       WITHROTTLE_PROTOCOL: WiThrottleClient,
   }


# Gleisverbindungen je Element auf einem 2x2-Punktraster (ungedreht), je Weichenstellung
_W, _E, _N = (0, 1), (2, 1), (1, 0)
_NW, _NE, _SE, _SW = (0, 0), (2, 0), (2, 2), (0, 2)
TRACK_LINKS = {
    "straight_h": [[(_W, _E)]],
    "train": [[(_W, _E)]],
    "curve_diag_l": [[(_NW, _SE)]],
    "curve_short": [[(_W, _N)]],
    "curve_l": [[(_NW, _E)]],
    "curve_r": [[(_SW, _E)]],
    "turnout_r1": [[(_W, _E)], [(_NW, _E)]],
    "turnout_l2": [[(_W, _E)], [(_SW, _E)]],
    "turnout_3way": [[(_W, _E)], [(_W, _NE)], [(_W, _SE)]],
    "double_slip": [[(_W, _E), (_NW, _SE)], [(_NW, _E), (_W, _SE)]],
}


SWITCH_TYPES = ("turnout_r1", "turnout_l2", "turnout_3way", "double_slip", "lamp", "signal", "circle")


class TrackTileData:
    """Reines Datenobjekt für ein Feld im Gleisbild (ohne eigenes Widget)."""

    def __init__(self, row: int, col: int):
        self.row = row
        self.col = col
        self.element_type = "empty"
        self.state = 0
        self.rotation = 0
        self.name = ""
        self.dcc_addr = ""
        self.dcc_addr2 = ""
        self.modul = ""
        self.eingang = ""
        self.link_addr = ""  # schaltet mit: weitere DCC-Adressen, durch Komma getrennt
        self.present = False  # zuletzt bei eingeschalteter Gleisspannung besetzt
        self.inverted = False

    def set_element(
        self,
        elem_type: str,
        state: int = 0,
        rotation: int = 0,
        name: str = "",
        dcc_addr: str = "",
        inverted: bool = False,
        dcc_addr2: str = "",
        modul: str = "",
        eingang: str = "",
    ):
        legacy_map = {
            "straight_v": ("straight_h", 90),
            "curve_diag_r": ("curve_diag_l", 90),
            "buffer_r": ("buffer_l", 180),
        }
        if elem_type in legacy_map:
            elem_type, rotation = legacy_map[elem_type]

        self.element_type = elem_type
        self.state = state
        self.rotation = rotation % 360
        self.name = name
        self.dcc_addr = dcc_addr
        self.dcc_addr2 = dcc_addr2
        self.modul = modul
        self.eingang = eingang
        self.inverted = bool(inverted)


class Z21ControllerApp:
    def __init__(self, root):
        self.root = root
        self.block_addr = {}  # Lok in einem Meldeabschnitt ohne Zugfeld
        self.loco_speed = {}  # DCC-Adresse -> zuletzt bekannte Fahrstufe
        self.loco_moved = {}  # DCC-Adresse -> Zeitpunkt der letzten Fahrt
        self.reset_routes()
        self.ecos = None
        setup_logging()
        log.info("Programm gestartet")
        self.logged_errors = set()
        self.track_state = None
        self.deleted_addr = None
        self.query_jobs = []
        self.root.report_callback_exception = lambda t, v, tb: log.error("Fehler im Programm", exc_info=(t, v, tb))
        self.root.title("Modellbahn Lok-Steuerung (verschiedener Zentralen)")
        self.base_width = 950
        self.base_height = 1015
        self.trackplan_visible = False
        self.root.geometry(f"{self.base_width}x{self.base_height}")
        self.root.resizable(True, True)
        self.app_icon = create_v100_icon(self.root)  # Referenz behalten
        self.root.iconphoto(True, self.app_icon)
        self.root.minsize(self.base_width, 700)

        # Images-Unterordner neben dem Programm sicherstellen
        os.makedirs(IMAGES_DIR, exist_ok=True)

        # UDP Socket einrichten
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(0.5)
        self.port = 21105

        self.running = True
        self.is_connected = False
        self.central_serial = None
        self.last_rx_time = 0.0
        self.is_connecting = False
        self.connect_timeout_job = None
        self.heartbeat_job = None
        self.updating_from_feedback = False
        self.reading_cv_state = None
        self.cv_values = {}
        self.loaded_config_addr = None
        self.speed_send_job = None

        # Gespeicherte Konfiguration laden
        self.config_data = self.load_config()
        self.init_maps()
        self.protocol = self.config_data.get("protocol", PROTOCOLS[0])
        start_addr = self.config_data.get("last_addr", 3)
        if not isinstance(start_addr, int) or not (1 <= start_addr <= 9999):
            start_addr = 3

        # Lok- und Funktionszustände (F0 bis F39)
        self.direction = 1
        self.func_states = {i: False for i in range(MAX_FUNC_NUM + 1)}
        self.func_is_momentary = {i: False for i in range(MAX_FUNC_NUM + 1)}
        self.func_symbols = {i: ("💡" if i == 0 else "") for i in range(MAX_FUNC_NUM + 1)}
        self.func_buttons = {}
        self.current_image_rel_path = ""
        self.loco_photo_image = None
        self.track_tiles = {}
        self.rbus_occupied = {}  # (Modul, Eingang) -> bool
        self.can_occupied = {}
        self.can_locos = {}      # (Modul, Eingang) -> erkannte Lokadressen (RailCom)
        self.loco_window = self.monitor_window = self.help_window = None
        self.hovered_tile = None
        self.selected_tile = None
        self.hovered_func = None

        self.create_menu()
        self.create_widgets(start_addr)
        self.update_direction_ui()

        # Konfiguration für zuletzt genutzte DCC-Adresse und Gleisbild laden
        self.apply_loco_config(start_addr)
        self.refresh_loco_dropdown()
        self.load_track_plan()

        # Empfangs-Thread starten
        self.rx_thread = threading.Thread(target=self.receive_loop, daemon=True)
        self.rx_thread.start()

        self.root.after(300, self.connect_and_poll)
        self.root.bind("<KeyPress-r>", self.on_rotate_key)
        self.root.bind("<KeyPress-R>", self.on_rotate_key)
        self.root.bind("<KeyPress-e>", self.on_edit_tile_key)
        self.root.bind("<KeyPress-E>", self.on_edit_tile_key)
        self.root.bind_all("<KeyPress-t>", self.on_toggle_func_mode_key)
        self.root.bind_all("<KeyPress-T>", self.on_toggle_func_mode_key)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        

    # --- Konfigurations-Management (JSON pro DCC-Adresse & Gleisbild) ---

    def load_config(self) -> dict:
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        data.setdefault("presets", {})
                        data.setdefault("locos", {})
                        data.setdefault("track_plan", {})
                        return data
            except Exception:
                log.exception("Konfiguration konnte nicht gelesen werden")
        return {"presets": {}, "locos": {}, "track_plan": {}}

    def save_config(self):
        self.config_data["presets"] = {}
        self.config_data["preset_names"] = {}
        self.config_data["protocol"] = self.protocol
        self.config_data["preset_protocols"] = {str(i): c.get() for i, c in self.preset_protocols.items()}
        for idx, entry in self.preset_entries.items():
            self.config_data["presets"][str(idx)] = entry.get().strip()
            self.config_data["preset_names"][str(idx)] = self.preset_buttons[idx].cget("text")

        self.config_data["last_ip"] = self.ip_entry.get().strip()

        addr = self.get_current_addr()
        if addr is not None:
            self.config_data["last_addr"] = addr

        try:
            self.write_map()
        except Exception as e:
            self.log_once(f"Gleisbild konnte nicht gespeichert werden: {e}")
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config_data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.log_once(f"Konfiguration konnte nicht gespeichert werden: {e}")
  
    # --- Gleisbilder im Ordner "Maps" ---

    def map_path(self, name: str) -> str:
        return os.path.join(MAPS_DIR, f"{name}.json")

    def list_maps(self) -> list:
        return sorted(
            (f[:-5] for f in os.listdir(MAPS_DIR) if f.lower().endswith(".json")),
            key=str.lower,
        )

    def write_map(self):
        """Speichert das aktive Gleisbild (erst in eine Hilfsdatei, dann ersetzen)."""
        data = {
            "track_grid_size": self.config_data.get("track_grid_size"),
            "track_plan": self.config_data.get("track_plan", {}),
        }
        tmp = self.map_path(self.current_map) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.map_path(self.current_map))

    def read_map(self, name: str) -> bool:
        """Lädt eine Map in den Arbeitsspeicher. Bei Fehlern bleibt alles unverändert."""
        try:
            with open(self.map_path(name), "r", encoding="utf-8") as f:
                data = json.load(f)
            plan = data["track_plan"]
            if not isinstance(plan, dict):
                raise ValueError("track_plan ist ungültig")
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.error(f"Gleisbild '{name}' konnte nicht geladen werden: {e}")
            return False
        self.current_map = name
        log.info(f"Gleisbild '{name}' geladen")
        self.config_data["last_map"] = name
        self.config_data["track_plan"] = plan
        self.config_data["track_grid_size"] = data.get("track_grid_size") or {
            "mode": "Klein (20x20)", "rows": 20, "cols": 20
        }
        return True

    def init_maps(self):
        os.makedirs(MAPS_DIR, exist_ok=True)
        names = self.list_maps()
        last = self.config_data.get("last_map")
        for name in ([last] if last in names else []) + names:
            if self.read_map(name):
                return
        # Noch keine lesbare Map: bisheriges Gleisbild aus der Konfiguration übernehmen
        name, n = "Standard", 2
        while os.path.exists(self.map_path(name)):
            name, n = f"Standard {n}", n + 1
        self.current_map = name
        self.config_data["last_map"] = name
        if not self.config_data.get("track_grid_size"):
            self.config_data["track_grid_size"] = {"mode": "Klein (20x20)", "rows": 20, "cols": 20}
        self.write_map()

    def refresh_map_dropdown(self):
        self.map_combo.config(values=self.list_maps())
        self.map_var.set(self.current_map)

    def show_current_map(self):
        """Zeichnet die geladene Map neu, ohne alte Felder in sie zu übernehmen."""
        self.block_addr = {}
        self.reset_routes()
        size = self.config_data["track_grid_size"]
        self.track_tiles.clear()
        self.rebuild_track_grid(int(size.get("rows", 20)), int(size.get("cols", 20)))
        self.save_config()
        self.refresh_map_dropdown()
        if self.trackplan_visible:
            self.sync_trackplan_accessories()

    def store_current_map(self):
        if self.selected_tile is not None:
            self.save_tile_properties()
            self.close_tile_properties()
        self.save_track_plan()

    def on_map_selected(self, event=None):
        name = self.map_var.get()
        if name == self.current_map:
            return
        self.store_current_map()
        if self.read_map(name):
            self.show_current_map()
        else:
            messagebox.showerror("Gleisbild", f"'{name}' konnte nicht geladen werden.", parent=self.root)
            self.refresh_map_dropdown()

    def ask_map_name(self, title: str, initial: str = "", allow: str = ""):
        name = simpledialog.askstring(title, "Name des Gleisbilds:", initialvalue=initial, parent=self.root)
        if name is None:
            return None
        name = name.strip().rstrip(". ")
        if not name or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
            messagebox.showerror(title, "Der Name ist leer oder enthält unzulässige Zeichen.", parent=self.root)
            return None
        if any(m.lower() == name.lower() and m != allow for m in self.list_maps()):
            messagebox.showerror(title, "Ein Gleisbild mit diesem Namen gibt es schon.", parent=self.root)
            return None
        return name

    def new_map(self):
        name = self.ask_map_name("Neues Gleisbild")
        if name is None:
            return
        self.store_current_map()
        size = dict(self.config_data.get("track_grid_size") or {"mode": "Klein (20x20)", "rows": 20, "cols": 20})
        previous = self.current_map, self.config_data.get("track_plan", {})
        self.current_map = name
        self.config_data.update(last_map=name, track_plan={}, track_grid_size=size)
        try:
            self.write_map()
        except OSError as e:
            self.current_map, self.config_data["track_plan"] = previous
            self.config_data["last_map"] = self.current_map
            messagebox.showerror("Neues Gleisbild", f"Speichern fehlgeschlagen: {e}", parent=self.root)
            return
        log.info(f"Gleisbild '{name}' angelegt")
        self.show_current_map()

    def rename_map(self):
        old = self.current_map
        name = self.ask_map_name("Gleisbild umbenennen", old, allow=old)
        if name is None or name == old:
            return
        self.store_current_map()
        try:
            os.rename(self.map_path(old), self.map_path(name))
            log.info(f"Gleisbild '{old}' in '{name}' umbenannt")
        except OSError as e:
            log.error(f"Umbenennen von '{old}' fehlgeschlagen: {e}")
            messagebox.showerror("Gleisbild umbenennen", f"Umbenennen fehlgeschlagen: {e}", parent=self.root)
            return
        self.current_map = name
        self.config_data["last_map"] = name
        self.save_config()
        self.refresh_map_dropdown()

    def save_track_plan(self):
        plan = self.config_data.setdefault("track_plan", {})
        for (r, c), tile in self.track_tiles.items():
            key = f"{r},{c}"
            if tile.element_type != "empty":
                plan[key] = {
                    "type": tile.element_type,
                    "state": tile.state,
                    "rotation": tile.rotation,
                    "name": tile.name,
                    "dcc_addr": tile.dcc_addr,
                    "dcc_addr2": tile.dcc_addr2,
                    "modul": tile.modul,
                    "eingang": tile.eingang,
                    "present": tile.present,
                    "link_addr": tile.link_addr,
                    "inverted": tile.inverted,
                }
            else:
                plan.pop(key, None)
        self.save_config()
        
    # --- Performantes Einzel-Canvas Gleisbild ---    
  
    def _tile_from_event(self, event) -> TrackTileData | None:
        cx = self.tp_canvas.canvasx(event.x)
        cy = self.tp_canvas.canvasy(event.y)
        col = int(cx // CELL_SIZE)
        row = int(cy // CELL_SIZE)
        return self.track_tiles.get((row, col))

    def _rot_point(self, x: float, y: float, rotation: int) -> tuple[float, float]:
        w = CELL_SIZE
        if rotation == 90:
            return w - y, x
        elif rotation == 180:
            return w - x, w - y
        elif rotation == 270:
            return y, w - x
        return x, y

    def feedback_key(self, tile: TrackTileData):
        if tile.modul.isdigit() and tile.eingang.isdigit():
            return int(tile.modul), int(tile.eingang)
        return None

    def is_occupied(self, tile: TrackTileData) -> bool:
        key = self.feedback_key(tile)
        return bool(self.rbus_occupied.get(key) or self.can_occupied.get(key))

    def train_group(self, tile: TrackTileData) -> list:
        """Alle waagerecht direkt aneinandergrenzenden Zug-Felder."""
        def is_train(col):
            other = self.track_tiles.get((tile.row, col))
            return other is not None and other.element_type == "train"

        first = last = tile.col
        while is_train(first - 1):
            first -= 1
        while is_train(last + 1):
            last += 1
        return [self.track_tiles[(tile.row, c)] for c in range(first, last + 1)]

    def group_value(self, group: list, attr: str) -> str:
        return next((getattr(t, attr) for t in group if getattr(t, attr)), "")

    def train_text(self, group: list):
        """Liefert (Adresstext, Lokname, per RailCom erkannt)."""
        addrs, detected = [], False
        key = (group[0].row, group[0].col)
        has_sensor = any(self.feedback_key(t) for t in group)
        if has_sensor and not any(t.present for t in group):
            return "", "", False  # frei: Anzeige leer, Adresse bleibt gemerkt
        for t in group:
            found = self.can_locos.get(self.feedback_key(t))
            if found:
                addrs, detected = found, True
                break
        if not addrs:
            manual = self.group_value(group, "dcc_addr") or self.train_tail.get(("Z",) + key, "")
            addrs = [manual] if manual else []
        locos = self.config_data.get("locos", {})
        names = [locos.get(str(a), {}).get("name", "") for a in addrs]
        return " + ".join(map(str, addrs)), " + ".join(filter(None, names)), detected

    def draw_train_group(self, tile: TrackTileData):
        group = self.train_group(tile)
        occupied = any(self.is_occupied(t) for t in group)
        color = "red" if occupied else "#1565c0"
        addr, name, _ = self.train_text(group)
        label = f"{addr} {name}".strip() if len(group) > 1 else addr
        max_chars = max(4, len(group) * CELL_SIZE // 6)
        if len(label) > max_chars:
            label = label[:max_chars - 1] + "…"

        for t in group:
            self.tp_canvas.delete(f"tile_{t.row}_{t.col}")
            self.tp_canvas.delete(f"txt_{t.row}_{t.col}")
        y0 = group[0].row * CELL_SIZE
        top, bottom = y0 + 6, y0 + CELL_SIZE - 6
        for t in group:
            tags = (f"tile_{t.row}_{t.col}", "tile_gfx")
            x0 = t.col * CELL_SIZE
            left = x0 + (2 if t is group[0] else 0)
            right = x0 + CELL_SIZE - (2 if t is group[-1] else -1)
            fill = "#e8eef5" if t is self.hovered_tile else "#fff8e1"
            self.tp_canvas.create_rectangle(left, top, right, bottom, fill=fill, outline="", tags=tags)
            for y in (top, bottom):
                self.tp_canvas.create_line(left, y, right, y, width=2, fill=color, tags=tags)
            if t is group[0]:
                self.tp_canvas.create_line(left, top, left, bottom, width=2, fill=color, tags=tags)
            if t is group[-1]:
                self.tp_canvas.create_line(right, top, right, bottom, width=2, fill=color, tags=tags)
        text_tags = tuple(f"txt_{t.row}_{t.col}" for t in group) + ("tile_gfx",)
        center = (group[0].col + group[-1].col + 1) * CELL_SIZE / 2
        self.tp_canvas.create_text(
            center, y0 + CELL_SIZE / 2, text=label or "   ", font=("Arial", 8, "bold"), tags=text_tags
        )

    def redraw_trains(self):
        for t in self.track_tiles.values():
            if t.element_type == "train" and self.train_group(t)[0] is t:
                self.draw_train_group(t)

    # --- Rückmeldungen (R-Bus und CAN-Besetztmelder) ---

    # --- Fahrstreckenlogik ---

    def reset_routes(self):
        self.block_occupied = None  # None: nächste Auswertung ist nur die Bestandsaufnahme
        self.block_stamp = {}       # Abschnitt -> laufende Nummer der letzten Belegung/Freigabe
        self.departed = {}          # verlassener Abschnitt -> damals erreichbare Abschnitte
        self.train_tail = {}        # schon übergeben, aber noch besetzt
        self.recent_free = {}       # Abschnitt -> Zeitpunkt der Freimeldung
        self.route_counter = 0
        self.hold_until = 0.0

    def routes_active(self) -> bool:
        return getattr(self, "is_connected", False) and self.track_state == "Gleisspannung EIN"

    def tile_links(self, tile) -> list:
        """Verbundene Punktpaare eines Feldes in Koordinaten des gesamten Gleisbilds."""
        variants = TRACK_LINKS.get(tile.element_type)
        if not variants:
            return []
        rotation = 0 if tile.element_type == "train" else tile.rotation

        def place(point):
            x, y = point
            for _ in range(rotation // 90):
                x, y = 2 - y, x
            return 2 * tile.col + x, 2 * tile.row + y

        return [(place(a), place(b)) for a, b in variants[min(tile.state, len(variants) - 1)]]

    def blocks(self) -> dict:
        """Meldeabschnitte: ("Z", Zeile, Spalte) für Zugfelder, sonst ("S", Modul, Eingang)."""
        blocks, zug_keys = {}, {}
        for tile in self.track_tiles.values():
            if tile.element_type == "train":
                group = self.train_group(tile)
                if group[0] is tile and any(self.feedback_key(t) for t in group):
                    bid = ("Z", tile.row, tile.col)
                    blocks[bid] = list(group)
                    zug_keys.update({self.feedback_key(t): bid for t in group if self.feedback_key(t)})
        for tile in self.track_tiles.values():
            key = self.feedback_key(tile)
            if key and tile.element_type != "train" and tile.element_type in OCCUPANCY_TYPES:
                blocks.setdefault(zug_keys.get(key, ("S",) + key), []).append(tile)
        return blocks

    def neighbors(self, start, blocks: dict) -> set:
        """Nächste Abschnitte bei den aktuellen Weichenstellungen (Felder ohne Melder zählen nicht)."""
        points = {}
        for tile in self.track_tiles.values():
            for a, b in self.tile_links(tile):
                points.setdefault(a, []).append((tile, b))
                points.setdefault(b, []).append((tile, a))
        member = {(t.row, t.col): bid for bid, tiles in blocks.items() for t in tiles}
        todo = [(point, t) for t in blocks[start] for pair in self.tile_links(t) for point in pair]
        seen, found = set(), set()
        while todo:
            point, came_from = todo.pop()
            for tile, other in points.get(point, []):
                if tile is came_from or (tile.row, tile.col, point) in seen:
                    continue
                seen.add((tile.row, tile.col, point))
                bid = member.get((tile.row, tile.col))
                if bid is None or bid == start:
                    todo.append((other, tile))
                else:
                    found.add(bid)
        return found

    def set_group_addr(self, group: list, addr: str):
        for t in group:
            t.dcc_addr = addr

    def block_get(self, bid, blocks: dict) -> str:
        if bid[0] == "Z":
            return self.group_value([t for t in blocks[bid] if t.element_type == "train"], "dcc_addr")
        return self.block_addr.get(bid, "")

    def block_set(self, bid, blocks: dict, addr: str):
        if bid[0] == "Z":
            self.set_group_addr([t for t in blocks[bid] if t.element_type == "train"], addr)
        elif addr:
            self.block_addr[bid] = addr
        else:
            self.block_addr.pop(bid, None)

    def update_routes(self):
        """Verfolgt die Loks von Abschnitt zu Abschnitt. Ohne Gleisspannung bleibt alles stehen."""
        if not self.routes_active() or time.monotonic() < self.hold_until:
            return
        blocks = self.blocks()
        now = {b: any(self.is_occupied(t) for t in tiles) for b, tiles in blocks.items()}
        state = lambda: ([(t.dcc_addr, t.present) for ts in blocks.values() for t in ts], dict(self.block_addr))
        before = state()
        first = self.block_occupied is None
        old = now if first else self.block_occupied
        freed = [b for b in blocks if old.get(b) and not now[b]]
        entered = [b for b in blocks if now[b] and not old.get(b)]
        if first:
            self.block_stamp = {b: 0 for b in blocks if now[b]}
        for bid in freed + entered:
            self.route_counter += 1
            self.block_stamp[bid] = self.route_counter

        for bid in freed:
            self.recent_free[bid] = time.monotonic()
            if self.train_tail.pop(bid, None):
                continue
            addr = self.block_get(bid, blocks)
            if not addr:
                continue
            back = next((k for k, a in self.train_tail.items() if a == addr and now.get(k)), None)
            if back:  # zurückgesetzt: Lok steht wieder nur im vorherigen Abschnitt
                self.block_set(back, blocks, addr)
                self.block_set(bid, blocks, "")
                del self.train_tail[back]
            else:  # Fahrweg beim Verlassen merken, falls Weichen danach umgestellt werden
                self.departed[bid] = self.neighbors(bid, blocks)

        for bid in blocks:
            if not now[bid]:
                continue
            if bid in entered:
                self.departed.pop(bid, None)
                self.recent_free.pop(bid, None)
            found = next((self.can_locos[k] for k in map(self.feedback_key, blocks[bid]) if k in self.can_locos), None)
            if found:  # RailCom hat Vorrang
                addr = str(found[0])
                for other in blocks:
                    if other != bid and self.block_get(other, blocks) == addr:
                        self.block_set(other, blocks, "")
                        self.departed.pop(other, None)
                self.block_set(bid, blocks, addr)
                self.train_tail.pop(bid, None)
            elif bid in entered and bid not in self.train_tail:
                near = self.neighbors(bid, blocks)
                sources = [
                    k for k in blocks
                    if k != bid and self.is_moving(self.block_get(k, blocks)) and (
                        (k in self.departed and (bid in self.departed[k] or k in near))
                        or (k in near and now[k] and k in self.block_stamp)
                    )
                ]
                if self.block_get(bid, blocks):  # eigene Nummer nur durch eine fahrende Lok ersetzen
                    sources = [k for k in sources if k in self.departed or self.block_stamp[k] > 0]
                if sources:
                    source = max(sources, key=lambda k: (k in self.departed, self.block_stamp.get(k, 0)))
                    addr = self.block_get(source, blocks)
                    self.block_set(bid, blocks, addr)
                    self.block_set(source, blocks, "")
                    self.departed.pop(source, None)
                    if now[source]:
                        self.train_tail[source] = addr
                    log.info(f"Fahrstrecke: Lok {addr} von {source} nach {bid}")

        for bid, tiles in blocks.items():
            for t in tiles:
                t.present = now[bid]
        self.block_occupied = now

        if state() != before:
            # Offenes Eigenschaftenfeld nachführen, sonst schreibt es die alte Adresse zurück
            sel = self.selected_tile
            if sel is not None and sel.element_type == "train":
                self.prop_addr_entry.delete(0, tk.END)
                self.prop_addr_entry.insert(0, self.group_value(self.train_group(sel), "dcc_addr"))
            self.save_track_plan()

    def on_track_power(self, state: str):
        if state == "Gleisspannung EIN":
            # Meldern Zeit geben, ihre Belegung nach dem Einschalten neu zu melden
            self.hold_until = time.monotonic() + 1.5
            if self.is_connected:
                self.query_feedback()
            self.root.after(1600, lambda: self.redraw_feedback(set()))
            return
        if self.block_occupied is None:
            return
        # Freimeldungen, die kurz vor der Abschaltmeldung kamen, zurücknehmen
        blocks = self.blocks()
        for bid, when in self.recent_free.items():
            if bid in blocks and time.monotonic() - when < 2.0:
                self.block_occupied[bid] = True
                self.departed.pop(bid, None)
                for t in blocks[bid]:
                    t.present = True
        self.recent_free.clear()
        self.save_track_plan()
        self.redraw_trains()

    def redraw_feedback(self, keys: set):
        self.update_monitor()
        self.update_routes()
        self.redraw_trains()
        for tile in self.track_tiles.values():
            if tile.element_type in OCCUPANCY_TYPES and self.feedback_key(tile) in keys:
                self.draw_tile(tile)

    def apply_rbus(self, group: int, status: bytes):
        changed = set()
        for i, byte in enumerate(status):
            for bit in range(8):
                key = (group * 10 + i + 1, bit + 1)
                value = bool(byte & (1 << bit))
                if self.rbus_occupied.get(key, False) != value:
                    self.rbus_occupied[key] = value
                    changed.add(key)
        if changed:
            self.redraw_feedback(changed)

    def apply_can_detector(self, module: int, port: int, kind: int, value1: int, value2: int):
        key = (module, port + 1)
        if kind == 0x01:
            occupied = bool(value1 & 0x1000)
            self.can_occupied[key] = occupied
            if not occupied:
                self.can_locos.pop(key, None)
        elif kind == 0x11:
            addrs = []
            for value in (value1, value2):
                if value & 0x3FFF == 0:
                    break
                addrs.append(value & 0x3FFF)
            if addrs != self.can_locos.get(key, []):
                log.info(f"RailCom Modul {key[0]} Eingang {key[1]}: Lokadresse(n) {addrs or '-'}")
            if addrs:
                self.can_locos[key] = addrs
            else:
                self.can_locos.pop(key, None)
        else:
            return
        self.redraw_feedback({key})

    def reset_feedback(self):
        """Veraltete Besetztmeldungen entfernen (neue Verbindung oder Verbindung weg)."""
        keys = set(self.rbus_occupied) | set(self.can_occupied) | set(self.can_locos)
        self.reset_routes()
        self.rbus_occupied.clear()
        self.can_occupied.clear()
        self.can_locos.clear()
        if keys:
            self.redraw_feedback(keys)

    def query_feedback(self):
        for group in (0, 1):
            self.send_z21_packet(0x0081, bytes([group]))
        self.send_z21_packet(0x00C4, struct.pack("<BH", 0, 0xD000))

    def draw_tile(self, tile: TrackTileData):
        """Zeichnet genau eine Kachel neu auf dem Haupt-Canvas."""
        tag = f"tile_{tile.row}_{tile.col}"
        self.tp_canvas.delete(tag)
        self.tp_canvas.delete(f"txt_{tile.row}_{tile.col}")
        if tile.element_type != "train":
            # Nachbar-Zugfelder neu zeichnen, falls eine Gruppe geteilt wurde
            for dc in (-1, 1):
                neighbor = self.track_tiles.get((tile.row, tile.col + dc))
                if neighbor is not None and neighbor.element_type == "train":
                    self.draw_train_group(neighbor)

        x0 = tile.col * CELL_SIZE
        y0 = tile.row * CELL_SIZE
        w = CELL_SIZE
        h = CELL_SIZE
        cx = w / 2
        cy = h / 2
        lw = 4

        # Hintergrund bei Hover einfärben
        if self.hovered_tile is tile:
            self.tp_canvas.create_rectangle(
                x0 + 1, y0 + 1, x0 + w, y0 + h,
                fill="#e8eef5", outline="", tags=(tag, "tile_gfx")
            )

        def line(x1, y1, x2, y2, **kwargs):
            rx1, ry1 = self._rot_point(x1, y1, tile.rotation)
            rx2, ry2 = self._rot_point(x2, y2, tile.rotation)
            self.tp_canvas.create_line(
                x0 + rx1, y0 + ry1, x0 + rx2, y0 + ry2,
                tags=(tag, "tile_gfx"), **kwargs
            )

        def oval(x1, y1, x2, y2, **kwargs):
            rx1, ry1 = self._rot_point(x1, y1, tile.rotation)
            rx2, ry2 = self._rot_point(x2, y2, tile.rotation)
            self.tp_canvas.create_oval(
                x0 + min(rx1, rx2), y0 + min(ry1, ry2),
                x0 + max(rx1, rx2), y0 + max(ry1, ry2),
                tags=(tag, "tile_gfx"), **kwargs
            )

        def rect(x1, y1, x2, y2, **kwargs):
            rx1, ry1 = self._rot_point(x1, y1, tile.rotation)
            rx2, ry2 = self._rot_point(x2, y2, tile.rotation)
            self.tp_canvas.create_rectangle(
                x0 + min(rx1, rx2), y0 + min(ry1, ry2),
                x0 + max(rx1, rx2), y0 + max(ry1, ry2),
                tags=(tag, "tile_gfx"), **kwargs
            )

        t = tile.element_type
        if t == "train":
            self.draw_train_group(tile)
            return
        occupied = t in OCCUPANCY_TYPES and self.is_occupied(tile)
        rail_color = "red" if occupied else "black"

        if t == "straight_h":
            line(0, cy, w, cy, width=lw, fill=rail_color)

        elif t == "curve_diag_l":
            line(4, 4, w - 4, h - 4, width=lw, fill=rail_color, capstyle=tk.ROUND)

        elif t == "curve_short":
            # Von der Mitte der linken Kante zur Mitte der oberen Kante
            line(0, cy, cx, 0, width=lw, fill=rail_color)

        elif t == "curve_l":
            # Von der Ecke oben links diagonal zur Mitte, dann gerade zur rechten Kante
            line(4, 4, cx, cy, width=lw, fill=rail_color, capstyle=tk.ROUND)
            line(cx, cy, w, cy, width=lw, fill=rail_color)

        elif t == "curve_r":
            # Spiegelbild von Kurve L: von der Ecke unten links zur Mitte der rechten Kante
            line(4, h - 4, cx, cy, width=lw, fill=rail_color, capstyle=tk.ROUND)
            line(cx, cy, w, cy, width=lw, fill=rail_color)

        elif t == "turnout_r1":
            c_straight = "#00ff88" if tile.state == 0 else "#9e9e9e"
            c_branch = "#00ff88" if tile.state == 1 else "#9e9e9e"
            line(0, cy, w, cy, width=lw, fill=c_straight)
            line(cx, cy, 2, 2, width=lw, fill=c_branch)
            line(cx, cy, w, cy, width=lw, fill=rail_color)

        elif t == "turnout_l2":
            c_straight = "#00ff88" if tile.state == 0 else "#9e9e9e"
            c_branch = "#00ff88" if tile.state == 1 else "#9e9e9e"
            line(0, cy, w, cy, width=lw, fill=c_straight)
            line(cx, cy, 2, h - 2, width=lw, fill=c_branch)
            line(cx, cy, w, cy, width=lw, fill=rail_color)

        elif t == "turnout_3way":
            c0 = "#00ff88" if tile.state == 0 else "#9e9e9e"
            c1 = "#00ff88" if tile.state == 1 else "#9e9e9e"
            c2 = "#00ff88" if tile.state == 2 else "#9e9e9e"
            line(cx, cy, w, cy, width=lw, fill=c0)
            line(cx, cy, w - 2, 2, width=lw, fill=c1)
            line(cx, cy, w - 2, h - 2, width=lw, fill=c2)
            line(0, cy, cx, cy, width=lw, fill=rail_color)
            
        elif t == "double_slip":
            # Zustand 0: Gerade/Kreuzung aktiv | Zustand 1: Abzweig (Bogen) aktiv
            c_cross = "#00ff88" if tile.state == 0 else "#9e9e9e"
            c_diverge = "#00ff88" if tile.state == 1 else "#9e9e9e"
            # Durchgehende Kreuzung (Horizontal + Diagonal)
            line(0, cy, w, cy, width=lw, fill=c_cross)
            line(3, 3, w - 3, h - 3, width=lw, fill=c_cross)
            # Abzweigende Verbindungen
            line(3, 3, w, cy, width=2.5, fill=c_diverge)
            line(0, cy, w - 3, h - 3, width=2.5, fill=c_diverge)    

        elif t == "buffer_l":
            line(8, 6, 8, h - 6, width=lw, fill=rail_color)
            line(8, cy, w, cy, width=lw, fill=rail_color)

        elif t == "circle":
            fill_col = "#42a5f5" if tile.state == 1 else "#ffffff"
            oval(6, 6, w - 6, h - 6, width=2.5, outline="black", fill=fill_col)

        elif t == "lamp":
            fill_col = "#fdd835" if tile.state == 1 else "#cfd8dc"
            oval(6, 6, w - 6, h - 6, width=2, outline="#37474f", fill=fill_col)
            if tile.state == 1:
                line(cx, 1, cx, 4, width=1.5, fill="#f9a825")
                line(cx, h - 4, cx, h - 1, width=1.5, fill="#f9a825")
                line(1, cy, 4, cy, width=1.5, fill="#f9a825")
                line(w - 4, cy, w - 1, cy, width=1.5, fill="#f9a825")

        elif t == "signal":
            rect(9, 3, w - 9, h - 3, fill="#263238", outline="black", width=1.5)
            red_fill = "#e53935" if tile.state == 0 else "#5c1919"
            green_fill = "#43a047" if tile.state == 1 else "#1b3b1e"
            oval(12, 6, w - 12, 14, fill=red_fill, outline="")
            oval(12, 18, w - 12, 26, fill=green_fill, outline="")

        # Auswahlrahmen zeichnen
        if self.selected_tile is tile:
            self.tp_canvas.create_rectangle(
                x0 + 2, y0 + 2, x0 + w - 1, y0 + h - 1,
                outline="#1565c0", width=2, dash=(3, 2), tags=(tag, "tile_gfx")
            )

    def draw_grid_lines(self):
        """Zeichnet das gesamte Gitter mit nur N+M Linien (extrem schnell)."""
        self.tp_canvas.delete("grid_line")
        total_w = self.grid_cols * CELL_SIZE
        total_h = self.grid_rows * CELL_SIZE

        for c in range(self.grid_cols + 1):
            x = c * CELL_SIZE
            self.tp_canvas.create_line(x, 0, x, total_h, fill="#b0bec5", tags="grid_line")

        for r in range(self.grid_rows + 1):
            y = r * CELL_SIZE
            self.tp_canvas.create_line(0, y, total_w, y, fill="#b0bec5", tags="grid_line")

        self.tp_canvas.configure(scrollregion=(0, 0, total_w + 1, total_h + 1))

    def rebuild_track_grid(self, rows: int, cols: int):
        """Baut das Gleisbild-Raster neu auf, ohne tausende Einzel-Widgets anzulegen."""
        if self.track_tiles:
            self.save_track_plan()

        self.hovered_tile = None
        self.selected_tile = None
        self.hovered_func = None
        self.tp_canvas.delete("all")
        self.track_tiles.clear()

        self.grid_rows = max(5, min(150, rows))
        self.grid_cols = max(5, min(150, cols))

        for r in range(self.grid_rows):
            for c in range(self.grid_cols):
                self.track_tiles[(r, c)] = TrackTileData(r, c)

        self.draw_grid_lines()
        self.load_track_plan()

    def load_track_plan(self):
        size_cfg = self.config_data.get("track_grid_size")
        if isinstance(size_cfg, dict):
            target_r = int(size_cfg.get("rows", 20))
            target_c = int(size_cfg.get("cols", 20))
            mode = size_cfg.get("mode", "Klein (20x20)")
            self.grid_size_var.set(mode)
            if mode == "Benutzer":
                self.custom_size_frame.pack(side="left", padx=(0, 8))
                self.custom_rows_entry.delete(0, tk.END)
                self.custom_rows_entry.insert(0, str(target_r))
                self.custom_cols_entry.delete(0, tk.END)
                self.custom_cols_entry.insert(0, str(target_c))
            else:
                self.custom_size_frame.pack_forget()

            if (target_r, target_c) != (self.grid_rows, self.grid_cols):
                # Noch nicht geladene (leere) Felder dürfen das Gleisbild nicht überschreiben
                self.track_tiles.clear()
                self.rebuild_track_grid(target_r, target_c)
                return

        self.tp_canvas.delete("tile_gfx")
        plan = self.config_data.get("track_plan", {})
        for (r, c), tile in self.track_tiles.items():
            cell_data = plan.get(f"{r},{c}")
            if isinstance(cell_data, dict):
                tile.set_element(
                    cell_data.get("type", "empty"),
                    cell_data.get("state", 0),
                    cell_data.get("rotation", 0),
                    cell_data.get("name", ""),
                    cell_data.get("dcc_addr", ""),                    
                    cell_data.get("inverted", False),
                    cell_data.get("dcc_addr2", ""),
                    cell_data.get("modul", ""),
                    cell_data.get("eingang", ""),
                )
                tile.present = bool(cell_data.get("present", False))
                tile.link_addr = str(cell_data.get("link_addr", ""))
                if tile.element_type != "empty":
                    self.draw_tile(tile)
            else:
                tile.set_element("empty", 0, 0)

    def clear_track_plan(self):
        for tile in self.track_tiles.values():
            tile.set_element("empty", 0, 0)
        self.tp_canvas.delete("tile_gfx")
        self.close_tile_properties()
        self.config_data["track_plan"] = {}
        self.save_config()
        log.info(f"Gleisbild '{self.current_map}' geleert")

    # --- Maus- & Tastatur-Interaktionen auf dem Gleisbild ---

    def on_canvas_motion(self, event):
        if self.root.focus_get() is not self.tp_canvas:
            self.tp_canvas.focus_set()

        tile = self._tile_from_event(event)
        if tile is self.hovered_tile:
            return

        old_tile = self.hovered_tile
        self.hovered_tile = tile
        if old_tile is not None:
            self.draw_tile(old_tile)
        if tile is not None:
            self.draw_tile(tile)
            if tile.element_type != "empty":
                parts = [f"Feld ({tile.row + 1},{tile.col + 1})"]
                if tile.name:
                    parts.append(tile.name)
                if tile.element_type in RAIL_TYPES:
                    if tile.modul or tile.eingang:
                        parts.append(f"Modul {tile.modul or '-'} / Eingang {tile.eingang or '-'}")
                if tile.element_type == "train":
                    addr, name, detected = self.train_text(self.train_group(tile))
                    if addr:
                        parts.append(f"DCC {addr} {name}".strip() + (" (RailCom)" if detected else ""))
                elif tile.dcc_addr:
                    if tile.element_type in ("turnout_3way", "double_slip") and tile.dcc_addr2:
                        parts.append(f"DCC {tile.dcc_addr} / {tile.dcc_addr2}")
                    else:
                        parts.append(f"DCC {tile.dcc_addr}")

                if tile.element_type in OCCUPANCY_TYPES and tile.element_type != "train":
                    if tile.modul or tile.eingang:
                        parts.append(f"Modul {tile.modul or '-'} / Eingang {tile.eingang or '-'}")
                self.tp_info_label.config(text=" | ".join(parts))
            else:
                self.tp_info_label.config(text="")
        else:
            self.tp_info_label.config(text="")

    def on_canvas_leave(self, event=None):
        old_tile = self.hovered_tile
        self.hovered_tile = None
        if old_tile is not None:
            self.draw_tile(old_tile)
        self.tp_info_label.config(text="")

    def on_canvas_left_click(self, event):
        tile = self._tile_from_event(event)
        if tile is None:
            return
        if tile.element_type in ("turnout_r1", "turnout_l2", "double_slip", "lamp", "signal", "circle"):
            tile.state = 1 - tile.state
            self.draw_tile(tile)
            self.send_accessory_command(tile)
            self.switch_linked(tile)
            self.save_track_plan()
        elif tile.element_type == "turnout_3way":
            tile.state = (tile.state + 1) % 3
            self.draw_tile(tile)
            self.send_accessory_command(tile)
            self.switch_linked(tile)
            self.save_track_plan()

    def rotate_tile_cw(self, tile: TrackTileData):
        if tile is not None and tile.element_type != "empty":
            tile.rotation = (tile.rotation + 90) % 360
            self.draw_tile(tile)
            self.save_track_plan()

    def on_canvas_middle_click(self, event):
        tile = self._tile_from_event(event)
        if tile is not None:
            self.rotate_tile_cw(tile)

    def on_canvas_side_click(self, event):
        tile = self._tile_from_event(event)
        if tile is not None:
            self.open_tile_properties(tile)

    def on_canvas_right_click(self, event):
        tile = self._tile_from_event(event)
        if tile is None:
            return

        menu = tk.Menu(self.root, tearoff=0)
        if tile.element_type != "empty":
            menu.add_command(
                label="⚙ Eigenschaften bearbeiten (E)",
                command=lambda t=tile: self.open_tile_properties(t),
            )
            menu.add_command(
                label=f"↻ Um 90° drehen (aktuell {tile.rotation}°)",
                command=lambda t=tile: self.rotate_tile_cw(t),
            )
            menu.add_separator()

        for elem_id, label in TRACK_ELEMENTS:
            menu.add_command(
                label=label,
                command=lambda t=tile, eid=elem_id: self.select_element_for_tile(t, eid),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def select_element_for_tile(self, tile: TrackTileData, elem_id: str):
        tile.set_element(elem_id, 0, 0)
        if elem_id == "empty" and self.selected_tile is tile:
            self.close_tile_properties()
        self.draw_tile(tile)
        if self.selected_tile is tile:
            self.open_tile_properties(tile)
        self.save_track_plan()

    def _scroll_units(self, delta: int) -> int:
        if sys.platform == "darwin":
            return -delta if delta != 0 else 0
        return int(-1 * (delta / 120))

    def on_canvas_mousewheel(self, event):
        self.tp_canvas.yview_scroll(self._scroll_units(event.delta), "units")

    def on_canvas_shift_mousewheel(self, event):
        self.tp_canvas.xview_scroll(self._scroll_units(event.delta), "units")


    def on_rotate_key(self, event=None):
        if isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        if self.hovered_tile is not None:
            self.rotate_tile_cw(self.hovered_tile)

    def on_edit_tile_key(self, event=None):
        if isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        if self.trackplan_visible and self.hovered_tile is not None:
            self.open_tile_properties(self.hovered_tile)

    def on_toggle_func_mode_key(self, event=None):
        if isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        if self.hovered_func is not None:
            self.toggle_func_mode(self.hovered_func)

    def open_tile_properties(self, tile: TrackTileData):
        if not self.trackplan_visible or tile.element_type == "empty":
            return

        old_selected = self.selected_tile
        self.selected_tile = tile
        if old_selected is not None and old_selected is not tile:
            self.draw_tile(old_selected)
        self.draw_tile(tile)

        self.prop_pos_label.config(text=f"Feld ({tile.row + 1}, {tile.col + 1})")
        self.prop_name_entry.delete(0, tk.END)
        self.prop_name_entry.insert(0, tile.name)

        # Zug-Felder zeigen die Werte der gesamten Gruppe
        kind = tile.element_type
        group = self.train_group(tile) if kind == "train" else [tile]
        for entry, attr in (
            (self.prop_addr_entry, "dcc_addr"),
            (self.prop_modul_entry, "modul"),
            (self.prop_eingang_entry, "eingang"),
        ):
            entry.delete(0, tk.END)
            entry.insert(0, self.group_value(group, attr))
        self.prop_addr2_entry.delete(0, tk.END)
        self.prop_addr2_entry.insert(0, tile.dcc_addr2)

        for widget in (
            self.prop_addr_label, self.prop_addr_entry, self.prop_addr2_frame,
            self.prop_fb_frame, self.prop_invert_label, self.prop_invert_combo,
        ):
            widget.pack_forget()
        if kind not in RAIL_TYPES:
            self.prop_addr_label.pack(side="left")
            self.prop_addr_entry.pack(side="left", padx=(4, 6))
        if kind in ("turnout_3way", "double_slip"):
            self.prop_addr2_frame.pack(side="left")
        if kind in OCCUPANCY_TYPES:
            self.prop_fb_frame.pack(side="left")
        if kind not in RAIL_TYPES and kind != "train":
            self.prop_invert_label.pack(side="left", padx=(4, 0))
            self.prop_invert_combo.pack(side="left", padx=(4, 10))

        self.prop_invert_var.set("invertiert" if tile.inverted else "normal")
        self.prop_link_entry.delete(0, tk.END)
        self.prop_link_entry.insert(0, tile.link_addr)
        self.prop_link_frame.pack_forget()
        if kind in SWITCH_TYPES:
            self.prop_link_frame.pack(side="bottom", fill="x", pady=(6, 0), before=self.prop_pos_label)
        self.tile_props_frame.pack(fill="x", padx=15, pady=(0, 10))
        if kind in SWITCH_TYPES:  # unter "DCC-Adr." ausrichten
            self.root.update_idletasks()
            self.prop_link_frame.pack_configure(padx=(max(0, self.prop_addr_label.winfo_x() - 8), 0))


    def save_tile_properties(self):
        if self.selected_tile is None:
            return
        old_addrs = (self.selected_tile.dcc_addr, self.selected_tile.dcc_addr2)
        if self.selected_tile.element_type in SWITCH_TYPES:
            link = self.prop_link_entry.get().strip()
            if link != self.selected_tile.link_addr:
                log.info(f"Feld ({self.selected_tile.row + 1},{self.selected_tile.col + 1}) schaltet mit: '{link}'")
                self.selected_tile.link_addr = link
        old_fb = (self.selected_tile.modul, self.selected_tile.eingang)
        self.selected_tile.name = self.prop_name_entry.get().strip()
        self.selected_tile.dcc_addr = self.prop_addr_entry.get().strip()
        if self.selected_tile.element_type in ("turnout_3way", "double_slip"):
            self.selected_tile.dcc_addr2 = self.prop_addr2_entry.get().strip()
        else:
            self.selected_tile.dcc_addr2 = ""
        self.selected_tile.inverted = self.prop_invert_var.get() == "invertiert"
        sel = self.selected_tile
        if sel.element_type in OCCUPANCY_TYPES:
            sel.modul = self.prop_modul_entry.get().strip()
            sel.eingang = self.prop_eingang_entry.get().strip()
            if (sel.modul, sel.eingang) != old_fb:
                log.info(f"Feld ({sel.row + 1},{sel.col + 1}): Modul '{sel.modul}', Eingang '{sel.eingang}'")
        if sel.element_type == "train":
            group = self.train_group(sel)
            if sel.dcc_addr != self.group_value([t for t in group if t is not sel] or [sel], "dcc_addr"):
                self.train_tail.pop(("Z", group[0].row, group[0].col), None)
                if sel.dcc_addr:
                    for t in self.track_tiles.values():
                        if t.element_type == "train" and t not in group and t.dcc_addr == sel.dcc_addr:
                            t.dcc_addr = ""
            for t in group:
                t.dcc_addr, t.modul, t.eingang = sel.dcc_addr, sel.modul, sel.eingang
            self.update_routes()
            self.subscribe_train_locos()
        self.draw_tile(sel)
        new_addrs = (self.selected_tile.dcc_addr, self.selected_tile.dcc_addr2)
        if new_addrs != old_addrs:
            t = self.selected_tile
            log.info(
                f"Schaltartikel Feld ({t.row + 1},{t.col + 1}) '{t.name}': Adresse "
                f"{' / '.join(filter(None, old_addrs)) or '-'} -> {' / '.join(filter(None, new_addrs)) or '-'}"
            )
        self.save_track_plan()

    def close_tile_properties(self):
        old_selected = self.selected_tile
        self.selected_tile = None
        if old_selected is not None:
            self.draw_tile(old_selected)
        self.tile_props_frame.pack_forget()

    def on_grid_preset_changed(self, event=None):
        choice = self.grid_size_var.get()
        if choice == "Benutzer":
            self.custom_size_frame.pack(side="left", padx=(0, 8))
            return

        self.custom_size_frame.pack_forget()
        presets = {
            "Klein (20x20)": (20, 20),
            "Mittel (40x40)": (40, 40),
            "Groß (80x80)": (80, 80),
        }
        rows, cols = presets.get(choice, (20, 20))
        self.config_data["track_grid_size"] = {"mode": choice, "rows": rows, "cols": cols}
        self.rebuild_track_grid(rows, cols)
        self.save_config()

    def apply_custom_grid_size(self):
        try:
            rows = int(self.custom_rows_entry.get())
            cols = int(self.custom_cols_entry.get())
        except ValueError:
            return
        rows = max(5, min(150, rows))
        cols = max(5, min(150, cols))
        self.custom_rows_entry.delete(0, tk.END)
        self.custom_rows_entry.insert(0, str(rows))
        self.custom_cols_entry.delete(0, tk.END)
        self.custom_cols_entry.insert(0, str(cols))

        self.config_data["track_grid_size"] = {"mode": "Benutzer", "rows": rows, "cols": cols}
        self.rebuild_track_grid(rows, cols)
        self.save_config()

    def save_current_loco_config(self):
        addr = self.get_current_addr()
        if addr is None:
            return
        addr_key = str(addr)
        if addr == self.deleted_addr:
            untouched = not any(self.func_is_momentary.values()) and all(
                sym == ("💡" if n == 0 else "") for n, sym in self.func_symbols.items()
            )
            texts = (self.loco_name_entry, self.manufacturer_entry, self.article_no_entry)
            if untouched and not self.current_image_rel_path and not any(e.get().strip() for e in texts):
                return  # gerade gelöschte Lok nicht leer wieder anlegen
            self.deleted_addr = None
        old_loco = self.config_data["locos"].get(addr_key)
        funcs_cfg = {}
        for f_num in range(MAX_FUNC_NUM + 1):
            funcs_cfg[str(f_num)] = {
                "momentary": self.func_is_momentary[f_num],
                "symbol": self.func_symbols[f_num],
            }

        self.config_data["locos"][addr_key] = {
            "name": self.loco_name_entry.get().strip(),
            "manufacturer": self.manufacturer_entry.get().strip(),
            "article_no": self.article_no_entry.get().strip(),
            "image": self.current_image_rel_path,
            "functions": funcs_cfg,
        }
        new_name = self.config_data["locos"][addr_key]["name"]
        if old_loco is None:
            log.info(f"Lok angelegt: Adresse {addr} '{new_name}'")
        elif old_loco.get("name", "") != new_name:
            log.info(f"Lok {addr} umbenannt: '{old_loco.get('name', '')}' -> '{new_name}'")
        self.loaded_config_addr = addr
        self.save_config()
        self.refresh_loco_dropdown()

    def apply_loco_config(self, addr: int):
        """Lädt Name, Hersteller, Artikelnr., Bild, Taster- und Symbol-Einstellungen."""
        addr_key = str(addr)
        if self.loaded_config_addr is not None and addr != self.loaded_config_addr:
            log.info(f"Lok-Adresse gewechselt: {self.loaded_config_addr} -> {addr}")
        loco_cfg = self.config_data.get("locos", {}).get(addr_key, {})

        if "functions" in loco_cfg:
            funcs_cfg = loco_cfg.get("functions", {})
            loco_name = loco_cfg.get("name", "")
            manufacturer = loco_cfg.get("manufacturer", "")
            article_no = loco_cfg.get("article_no", "")
            image_path = loco_cfg.get("image", "")
        else:
            funcs_cfg = loco_cfg
            loco_name = ""
            manufacturer = ""
            article_no = ""
            image_path = ""

        self.loco_name_entry.delete(0, tk.END)
        self.loco_name_entry.insert(0, loco_name)

        self.manufacturer_entry.delete(0, tk.END)
        self.manufacturer_entry.insert(0, manufacturer)

        self.article_no_entry.delete(0, tk.END)
        self.article_no_entry.insert(0, article_no)

        self.current_image_rel_path = image_path
        self.display_loco_image(image_path)

        for f_num in range(MAX_FUNC_NUM + 1):
            f_data = funcs_cfg.get(str(f_num), {})
            self.func_is_momentary[f_num] = bool(f_data.get("momentary", False))
            default_sym = "💡" if f_num == 0 else ""
            self.func_symbols[f_num] = f_data.get("symbol", default_sym)
            self.func_states[f_num] = False
            self.update_func_button_ui(f_num)

        self.loaded_config_addr = addr

    def delete_current_loco(self):
        self.delete_loco(self.get_current_addr(), self.root)

    def delete_loco(self, addr, parent):
        loco = self.config_data.get("locos", {}).get(str(addr))
        if loco is None:
            messagebox.showinfo("Lok löschen", "Zu dieser Adresse ist keine Lok gespeichert.", parent=parent)
            return
        name = loco.get("name", "")
        if not messagebox.askyesno("Lok löschen", f"Lok {addr} '{name}' wirklich löschen?", parent=parent):
            return
        del self.config_data["locos"][str(addr)]
        if addr == self.get_current_addr():
            self.deleted_addr = addr
            self.apply_loco_config(addr)
        self.save_config()
        self.refresh_loco_dropdown()
        log.info(f"Lok gelöscht: Adresse {addr} '{name}'")

    def refresh_loco_dropdown(self):
        """Aktualisiert das Dropdown mit allen gespeicherten Loks (DCC-Nummer und Lokname)."""
        locos = self.config_data.get("locos", {})
        sorted_addrs = sorted(
            [int(k) for k in locos.keys() if k.isdigit()],
            key=lambda x: x
        )
        items = []
        self.dropdown_addr_map = {}
        current_display = ""
        current_addr = self.get_current_addr()

        for a in sorted_addrs:
            info = locos.get(str(a), {})
            name = info.get("name", "").strip() if isinstance(info, dict) else ""
            label = f"{a} - {name}" if name else f"{a}"
            items.append(label)
            self.dropdown_addr_map[label] = a
            if a == current_addr:
                current_display = label

        self.redraw_trains()
        self.refresh_loco_table()
        self.loco_dropdown["values"] = items
        if current_display:
            self.loco_dropdown.set(current_display)
        elif current_addr is not None:
            self.loco_dropdown.set(str(current_addr))

    def poll_current_loco(self):
        """Fragt den aktuellen Fahr- und Funktionszustand der gewählten Lok ab."""
        if not self.is_connected:
            return
        self.request_loco_info()
        if self.protocol not in TCP_CLIENTS:
            self.root.after(150, self.request_loco_info)

    def on_loco_dropdown_selected(self, event=None):
        selected = self.loco_dropdown.get()
        addr = self.dropdown_addr_map.get(selected)
        if addr is None and selected.split(" - ")[0].isdigit():
            addr = int(selected.split(" - ")[0])
        if addr is not None:
            self.addr_entry.delete(0, tk.END)
            self.addr_entry.insert(0, str(addr))
            self.apply_loco_config(addr)
            self.save_config()
            self.poll_current_loco()

    def on_address_changed(self, event=None):
        addr = self.get_current_addr()
        if addr is not None and addr != self.loaded_config_addr:
            self.apply_loco_config(addr)
            self.save_config()
            self.refresh_loco_dropdown()
            self.poll_current_loco()


    # --- Gleisbild ein-/ausblenden ---

    def toggle_track_plan(self):
        if not self.trackplan_visible:
            self.trackplan_visible = True
            self.btn_trackplan.config(text="Gleisbild ◀")
            self.trackplan_outer_frame.pack(side="left", fill="both", expand=True, padx=(0, 15), pady=10)
            self.root.geometry(f"{self.base_width + 680}x{self.base_height}")
            self.sync_trackplan_accessories()
        else:
            self.trackplan_visible = False
            for job in self.query_jobs:
                self.root.after_cancel(job)
            self.query_jobs = []    
            self.btn_trackplan.config(text="Gleisbild ▶")
            self.close_tile_properties()
            self.trackplan_outer_frame.pack_forget()
            self.root.geometry(f"{self.base_width}x{self.base_height}")
            self.accessory_status_label.config(text="")

    def accessory_addresses(self) -> list:
        """Alle DCC-Adressen der Schaltartikel im aktuellen Gleisbild."""
        found = set()
        for tile in self.track_tiles.values():
            two = tile.element_type in ("turnout_3way", "double_slip")
            if not two and tile.element_type not in ("turnout_r1", "turnout_l2", "lamp", "signal", "circle"):
                continue
            first = tile.dcc_addr.strip()
            if not first.isdigit():
                continue
            found.add(int(first))
            if two:
                second = tile.dcc_addr2.strip()
                found.add(int(second) if second.isdigit() else int(first) + 1)
        return sorted(a for a in found if 1 <= a <= 2048)

    def query_accessory_states(self):
        """Fragt die Stellungen nacheinander ab (LAN_X_GET_TURNOUT_INFO), 50 ms Abstand."""
        for job in self.query_jobs:
            self.root.after_cancel(job)
        self.query_jobs = []
        if not self.is_connected:
            self.accessory_status_label.config(text="Schaltartikel: Nicht überprüft (getrennt)", foreground="red")
            log.warning("Schaltartikel nicht abgefragt: keine Verbindung zur Zentrale")
            return

        self.query_feedback()
        addresses = self.accessory_addresses()
        total = len(addresses)
        if total == 0:
            self.accessory_status_label.config(text="Schaltartikel: Keine im Gleisbild", foreground="gray")
            return

        self.accessory_status_label.config(
            text=f"Schaltartikel: 0 / {total} überprüft...", foreground="#1565c0"
        )

        def step(idx, data):
            self.send_xbus_command(list(data))
            done = idx + 1
            if done < total:
                self.accessory_status_label.config(
                    text=f"Schaltartikel: {done} / {total} überprüft...", foreground="#1565c0"
                )
            else:
                self.accessory_status_label.config(
                    text=f"Schaltartikel: Alle {total} überprüft", foreground="green"
                )

        for i, addr in enumerate(addresses):
            f_adr = addr - 1
            data = [0x43, (f_adr >> 8) & 0xFF, f_adr & 0xFF]
            self.query_jobs.append(self.root.after(i * 50, lambda idx=i, d=data: step(idx, d)))
        log.info(f"Stellung von {total} Schaltartikel-Adressen abgefragt")


    def sync_trackplan_accessories(self):
        """Sendet beim Öffnen des Gleisplans alle 500 ms den Schaltbefehl je eindeutiger DCC-Adresse."""
        for job in self.query_jobs:
            self.root.after_cancel(job)
        self.query_jobs = []
        if not self.is_connected:
            self.accessory_status_label.config(text="Schaltartikel: Nicht überprüft (getrennt)", foreground="red")
            log.warning("Schaltartikel nicht gestellt: keine Verbindung zur Zentrale")
            return

        self.query_feedback()
        switchable = ("turnout_r1", "turnout_l2", "turnout_3way", "double_slip", "lamp", "signal", "circle")
        seen_addrs = set()
        tiles = []

        for tile in self.track_tiles.values():
            first = tile.dcc_addr.strip()
            if tile.element_type not in switchable or not first.isdigit():
                continue
            addr1 = int(first)
            if tile.element_type in ("turnout_3way", "double_slip"):
                second = tile.dcc_addr2.strip()
                addr2 = int(second) if second.isdigit() else addr1 + 1
                key = (addr1, addr2)
            else:
                key = (addr1,)
            if key not in seen_addrs:
                seen_addrs.add(key)
                tiles.append(tile)

        total = len(tiles)
        if total == 0:
            self.accessory_status_label.config(text="Schaltartikel: Keine im Gleisbild", foreground="gray")
            return

        self.accessory_status_label.config(
            text=f"Schaltartikel: 0 / {total} überprüft...", foreground="#1565c0"
        )

        def step(idx, tile):
            self.send_accessory_command(tile)
            done = idx + 1
            if done < total:
                self.accessory_status_label.config(
                    text=f"Schaltartikel: {done} / {total} überprüft...", foreground="#1565c0"
                )
            else:
                self.accessory_status_label.config(
                    text=f"Schaltartikel: Alle {total} überprüft", foreground="green"
                )

        for i, tile in enumerate(tiles):
            self.query_jobs.append(
                self.root.after(i * 500, lambda idx=i, t=tile: step(idx, t))
            )
        log.info(f"Schaltbefehle für {total} eindeutige Schaltartikel gestartet (500 ms Abstand)")



    def sync_turnout_from_feedback(self, dcc_addr: str, raw_state: int):
        changed = False
        for tile in self.track_tiles.values():
            if tile.element_type == "empty" or not tile.dcc_addr.strip():
                continue

            logical_bit = 1 - raw_state if tile.inverted else raw_state

            # 1. Elemente mit einer DCC-Adresse
            if tile.element_type in ("turnout_r1", "turnout_l2", "lamp", "signal", "circle"):
                if tile.dcc_addr.strip() == dcc_addr and tile.state != logical_bit:
                    tile.state = logical_bit
                    self.draw_tile(tile)
                    changed = True

            # 2. Elemente mit zwei DCC-Adressen (Dreiwegeweiche & Kreuzungsweiche)
            elif tile.element_type in ("turnout_3way", "double_slip"):
                addr1 = tile.dcc_addr.strip()
                addr2 = tile.dcc_addr2.strip()
                if not addr2 and addr1.isdigit():
                    addr2 = str(int(addr1) + 1)

                if dcc_addr not in (addr1, addr2):
                    continue

                if tile.element_type == "double_slip":
                    # Kreuzungsweiche: state 0 = Gerade, state 1 = Abzweig
                    new_state = logical_bit
                else:
                    # Dreiwegeweiche:
                    # Antrieb 1 aktiv -> Zustand 1 | Antrieb 2 aktiv -> Zustand 2 | beide 0 -> Zustand 0
                    if dcc_addr == addr1:
                        new_state = 1 if logical_bit == 1 else (0 if tile.state == 1 else tile.state)
                    else:
                        new_state = 2 if logical_bit == 1 else (0 if tile.state == 2 else tile.state)

                if tile.state != new_state:
                    tile.state = new_state
                    self.draw_tile(tile)
                    changed = True

        if changed:
            self.save_track_plan()


    # --- UI Aufbau ---

    def create_widgets(self, start_addr: int):
        # Hauptcontainer für linke Steuerung + rechtes Gleisbild
        self.main_container = ttk.Frame(self.root)
        self.main_container.pack(fill="both", expand=True)

        # Linker Bereich: Bestehende Lok-Steuerung
        self.left_panel = ttk.Frame(self.main_container, width=self.base_width)
        self.left_panel.pack(side="left", fill="y")
        self.left_panel.pack_propagate(False)

        self.trackplan_outer_frame = ttk.LabelFrame(
            self.main_container,
            text="Gleisbild (Linksklick: Schalten | Rechtsklick: Element | Mausrad / Taste R: Drehen)",
            padding=10,
        )

        # Obere Steuerleiste: Größen-Dropdown + Benutzer-Eingabe + Leeren-Button
        tp_top_bar = ttk.Frame(self.trackplan_outer_frame)
        tp_top_bar.pack(fill="x", pady=(0, 6))

        ttk.Label(tp_top_bar, text="Gleisbild:").pack(side="left")
        self.map_var = tk.StringVar(value=self.current_map)
        self.map_combo = ttk.Combobox(
            tp_top_bar, textvariable=self.map_var, state="readonly", width=18, values=self.list_maps()
        )
        self.map_combo.pack(side="left", padx=(6, 4))
        self.map_combo.bind("<<ComboboxSelected>>", self.on_map_selected)
        ttk.Button(tp_top_bar, text="Neu", width=5, command=self.new_map).pack(side="left")
        ttk.Button(tp_top_bar, text="Umbenennen", command=self.rename_map).pack(side="left", padx=(4, 12))

        ttk.Label(tp_top_bar, text="Rastergröße:").pack(side="left")
        self.grid_size_var = tk.StringVar(value="Klein (20x20)")
        self.grid_size_combo = ttk.Combobox(
            tp_top_bar,
            textvariable=self.grid_size_var,
            state="readonly",
            width=18,
            values=["Klein (20x20)", "Mittel (40x40)", "Groß (80x80)", "Benutzer"],
        )
        self.grid_size_combo.pack(side="left", padx=(6, 8))
        self.grid_size_combo.bind("<<ComboboxSelected>>", self.on_grid_preset_changed)

        # Eingabefelder für "Benutzer" (anfangs ausgeblendet)
        self.custom_size_frame = ttk.Frame(tp_top_bar)
        ttk.Label(self.custom_size_frame, text="Zeilen:").pack(side="left")
        self.custom_rows_entry = ttk.Entry(self.custom_size_frame, width=4)
        self.custom_rows_entry.insert(0, "30")
        self.custom_rows_entry.pack(side="left", padx=(2, 6))

        ttk.Label(self.custom_size_frame, text="Spalten:").pack(side="left")
        self.custom_cols_entry = ttk.Entry(self.custom_size_frame, width=4)
        self.custom_cols_entry.insert(0, "30")
        self.custom_cols_entry.pack(side="left", padx=(2, 6))

        ttk.Button(
            self.custom_size_frame,
            text="Übernehmen",
            command=self.apply_custom_grid_size,
        ).pack(side="left")

        # Info-Anzeige in der oberen Gleisbild-Leiste (zeigt Name & DCC beim Hovern)
        self.tp_info_label = ttk.Label(
            tp_top_bar, text="", foreground="#1565c0", font=("Arial", 9, "bold")
        )
        self.tp_info_label.pack(side="left", padx=12)

        ttk.Button(
            tp_top_bar,
            text="Gleisbild leeren",
            command=self.clear_track_plan,
        ).pack(side="right")

        # Scrollbarer Bereich für das Gleisbild (ein einzelnes performantes Canvas)
        scroll_container = ttk.Frame(self.trackplan_outer_frame)
        scroll_container.pack(fill="both", expand=True)
        scroll_container.rowconfigure(0, weight=1)
        scroll_container.columnconfigure(0, weight=1)

        self.tp_canvas = tk.Canvas(
            scroll_container,
            bg="#f5f5f5",
            bd=1,
            relief="sunken",
            highlightthickness=0,
            cursor="hand2",
        )
        self.tp_vscroll = ttk.Scrollbar(
            scroll_container, orient="vertical", command=self.tp_canvas.yview
        )
        self.tp_hscroll = ttk.Scrollbar(
            scroll_container, orient="horizontal", command=self.tp_canvas.xview
        )
        self.tp_canvas.configure(
            yscrollcommand=self.tp_vscroll.set,
            xscrollcommand=self.tp_hscroll.set,
        )

        self.tp_canvas.grid(row=0, column=0, sticky="nsew")
        self.tp_vscroll.grid(row=0, column=1, sticky="ns")
        self.tp_hscroll.grid(row=1, column=0, sticky="ew")

        is_mac = sys.platform == "darwin"
        right_btn = "<Button-2>" if is_mac else "<Button-3>"
        mid_btn = "<Button-3>" if is_mac else "<Button-2>"

        # Maus-Events zentral auf dem Canvas verarbeiten
        self.tp_canvas.bind("<Motion>", self.on_canvas_motion)
        self.tp_canvas.bind("<Leave>", self.on_canvas_leave)
        self.tp_canvas.bind("<Button-1>", self.on_canvas_left_click)
        self.tp_canvas.bind(mid_btn, self.on_canvas_middle_click)
        self.tp_canvas.bind(right_btn, self.on_canvas_right_click)
        if is_mac:
            self.tp_canvas.bind("<Control-Button-1>", self.on_canvas_right_click)

        self.tp_canvas.bind("<Button-4>", self.on_canvas_side_click)
        try:
            self.tp_canvas.bind("<Button-8>", self.on_canvas_side_click)
        except tk.TclError:
            pass


        # Mausrad-Scrollen (Shift + Mausrad = horizontal)
        self.tp_canvas.bind("<MouseWheel>", self.on_canvas_mousewheel)
        self.tp_canvas.bind("<Shift-MouseWheel>", self.on_canvas_shift_mousewheel)

        # Standard-Raster beim Start aufbauen
        self.grid_rows = GRID_ROWS
        self.grid_cols = GRID_COLS
        self.rebuild_track_grid(self.grid_rows, self.grid_cols)

        # 1. Verbindungs-Frame
        conn_frame = ttk.LabelFrame(self.left_panel, text="Zentrale & IP-Schnellauswahl", padding=10)
        conn_frame.pack(fill="x", padx=15, pady=(10, 5))

        ttk.Label(conn_frame, text="Aktive IP-Adresse:").grid(row=0, column=0, sticky="w")
        self.ip_entry = ttk.Entry(conn_frame, width=15)
        self.ip_entry.insert(0, self.config_data.get("last_ip", "192.168.0.111"))
        self.ip_entry.grid(row=0, column=1, padx=5, sticky="w")

        self.btn_connect = ttk.Button(conn_frame, text="Verbinden", width=10, command=self.connect_and_poll)
        self.btn_connect.grid(row=0, column=2, padx=(4, 10), sticky="ew")

        self.btn_disconnect = ttk.Button(conn_frame, text="Trennen", width=10, command=self.disconnect_central)
        self.btn_disconnect.grid(row=1, column=2, padx=(4, 10), pady=(6, 0), sticky="ew")

        default_presets = [
            ("Zentrale1", "192.168.0.111"),
            ("Zentrale2", "192.168.16.254"),
            ("Zentrale3", "192.168.4.1"),
        ]
        saved_presets = self.config_data.get("presets", {})
        saved_names = self.config_data.get("preset_names", {})
        self.preset_buttons = {}
        self.preset_entries = {}
        self.preset_protocols = {}

        for idx, (default_name, fallback_ip) in enumerate(default_presets):
            btn_name = saved_names.get(str(idx), default_name)
            ip_val = saved_presets.get(str(idx), saved_presets.get(default_name, fallback_ip))

            btn = ttk.Button(
                conn_frame,
                text=btn_name,
                width=20,
                command=lambda i=idx: self.apply_ip_preset(i)
            )
            btn.bind(right_btn, lambda e, i=idx: self.rename_ip_preset(i))
            if is_mac:
                btn.bind("<Control-Button-1>", lambda e, i=idx: self.rename_ip_preset(i))
            btn.grid(row=idx, column=3, padx=(4, 4), pady=2, sticky="ew")
            self.preset_buttons[idx] = btn

            entry = ttk.Entry(conn_frame, width=15)
            entry.insert(0, ip_val)
            entry.bind("<FocusOut>", lambda e: self.save_config())
            entry.grid(row=idx, column=4, padx=(0, 6), pady=2, sticky="w")
            self.preset_entries[idx] = entry

            combo = ttk.Combobox(conn_frame, values=PROTOCOLS, state="readonly", width=9)
            combo.set(self.config_data.get("preset_protocols", {}).get(str(idx), PROTOCOLS[0]))
            combo.bind("<<ComboboxSelected>>", lambda e, i=idx: self.on_protocol_selected(i))
            combo.grid(row=idx, column=5, padx=(0, 6), pady=2, sticky="w")
            self.preset_protocols[idx] = combo

        # Button "Gleisbild" rechts oben im Verbindungs-Frame
        self.btn_trackplan = ttk.Button(
            conn_frame,
            text="Gleisbild ▶",
            width=12,
            command=self.toggle_track_plan
        )
        self.btn_trackplan.grid(row=0, column=6, padx=(6, 0), sticky="ne")

        self.btn_power_on = ttk.Button(conn_frame, text="Gleis EIN", command=lambda: self.set_track_power(True))
        self.btn_power_on.grid(row=1, column=0, pady=(6, 0), sticky="ew")

        self.btn_power_off = ttk.Button(conn_frame, text="Gleis AUS (Stop)", command=lambda: self.set_track_power(False))
        self.btn_power_off.grid(row=1, column=1, pady=(6, 0), padx=5, sticky="ew")

        self.status_label = ttk.Label(conn_frame, text="Status: Getrennt", foreground="gray", font=("Arial", 9, "bold"))
        self.status_label.grid(row=2, column=0, columnspan=3, pady=(6, 0), sticky="w")
        
        self.accessory_status_label = ttk.Label(conn_frame, text="", foreground="#1565c0", font=("Arial", 8))
        self.accessory_status_label.grid(row=3, column=0, columnspan=3, pady=(2, 0), sticky="w")

        # 2. Lok-Steuerungs-Frame
        loco_frame = ttk.LabelFrame(self.left_panel, text="Lokomotive & Geschwindigkeit", padding=10)
        loco_frame.pack(fill="x", padx=15, pady=5)

        top_loco_container = ttk.Frame(loco_frame)
        top_loco_container.pack(fill="x", pady=(0, 8))

        # Linker Bereich: Adresse, Lok abrufen, Lokname, Hersteller & Artikelnr.
        left_info = ttk.Frame(top_loco_container)
        left_info.pack(side="left", fill="both", expand=True)
        left_info.columnconfigure(3, weight=1)

        ttk.Label(left_info, text="DCC-Adresse (1–9999):").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.addr_entry = ttk.Entry(left_info, width=7)
        self.addr_entry.insert(0, str(start_addr))
        self.addr_entry.grid(row=0, column=1, padx=6, pady=(0, 5), sticky="w")
        self.addr_entry.bind("<Return>", self.on_address_changed)
        self.addr_entry.bind("<FocusOut>", self.on_address_changed)
        self.btn_read_loco = ttk.Button(left_info, text="Lok abrufen", command=self.read_loco_address_from_track)
        self.btn_read_loco.grid(row=0, column=2, padx=(0, 10), pady=(0, 5), sticky="w")

        # Dropdown unterhalb der DCC-Adresse mit DCC-Nummer und Lokname
        ttk.Label(left_info, text="Lok-Auswahl:").grid(row=1, column=0, sticky="w", pady=(0, 5))
        self.loco_dropdown = ttk.Combobox(left_info, state="readonly", width=22)
        self.loco_dropdown.grid(row=1, column=1, columnspan=2, padx=(6, 10), pady=(0, 5), sticky="ew")
        self.loco_dropdown.bind("<<ComboboxSelected>>", self.on_loco_dropdown_selected)

        ttk.Button(left_info, text="Lok löschen", command=self.delete_current_loco).grid(
            row=3, column=1, columnspan=2, padx=(6, 10), sticky="e"
        )

        # Zeile 0 rechts: Lokname
        name_box = ttk.Frame(left_info)
        name_box.grid(row=0, column=3, sticky="ew", pady=(0, 5))
        ttk.Label(name_box, text="Lokname:", width=10).pack(side="left")
        self.loco_name_entry = ttk.Entry(name_box)
        self.loco_name_entry.pack(side="left", fill="x", expand=True)
        self.loco_name_entry.bind("<Return>", lambda e: self.save_current_loco_config())
        self.loco_name_entry.bind("<FocusOut>", lambda e: self.save_current_loco_config())

        # Zeile 1 rechts: Hersteller
        mfg_box = ttk.Frame(left_info)
        mfg_box.grid(row=1, column=3, sticky="ew", pady=(0, 5))
        ttk.Label(mfg_box, text="Hersteller:", width=10).pack(side="left")
        self.manufacturer_entry = ttk.Entry(mfg_box)
        self.manufacturer_entry.pack(side="left", fill="x", expand=True)
        self.manufacturer_entry.bind("<Return>", lambda e: self.save_current_loco_config())
        self.manufacturer_entry.bind("<FocusOut>", lambda e: self.save_current_loco_config())

        # Zeile 2 rechts: Artikelnr.
        art_box = ttk.Frame(left_info)
        art_box.grid(row=2, column=3, sticky="ew", pady=(0, 2))
        ttk.Label(art_box, text="Artikelnr.:", width=10).pack(side="left")
        self.article_no_entry = ttk.Entry(art_box)
        self.article_no_entry.pack(side="left", fill="x", expand=True)
        self.article_no_entry.bind("<Return>", lambda e: self.save_current_loco_config())
        self.article_no_entry.bind("<FocusOut>", lambda e: self.save_current_loco_config())

        self.read_status_label = ttk.Label(left_info, text="", foreground="#1565c0", font=("Arial", 9))
        self.read_status_label.grid(row=2, column=0, columnspan=3, rowspan=2, sticky="nw")

        # Rechter Bereich: Lok-Bild (Klick öffnet Dateiauswahl & kopiert nach ./Images)
        img_frame = ttk.Frame(top_loco_container, width=165, height=92)
        img_frame.pack(side="right", padx=(12, 0))
        img_frame.pack_propagate(False)

        self.loco_image_label = tk.Label(
            img_frame,
            text="Lok-Bild\n(Klick zum Wählen)",
            bg="#eceff1",
            fg="#546e7a",
            font=("Arial", 8),
            relief="groove",
            cursor="hand2"
        )
        self.loco_image_label.pack(fill="both", expand=True)
        self.loco_image_label.bind("<Button-1>", lambda e: self.choose_loco_image())
        self.loco_image_label.bind(right_btn, lambda e: self.clear_loco_image())
        if is_mac:
            self.loco_image_label.bind("<Control-Button-1>", lambda e: self.clear_loco_image())


        # Richtungs-Buttons (größer, Schriftgröße 10, aktive Richtung grün hinterlegt)
        dir_frame = ttk.Frame(loco_frame)
        dir_frame.pack(fill="x", pady=4)
        self.btn_fwd = tk.Button(
            dir_frame,
            text="▶ Vorwärts",
            font=("Arial", 10, "bold"),
            height=2,
            bg="#81c784",
            activebackground="#66bb6a",
            relief="raised",
            command=lambda: self.set_direction(1)
        )
        self.btn_fwd.pack(side="left", expand=True, fill="x", padx=(0, 5))

        self.btn_rev = tk.Button(
            dir_frame,
            text="◀ Rückwärts",
            font=("Arial", 10),
            height=2,
            bg="#e0e0e0",
            activebackground="#d5d5d5",
            relief="raised",
            command=lambda: self.set_direction(0)
        )
        self.btn_rev.pack(side="right", expand=True, fill="x", padx=(5, 0))

        self.dir_label = ttk.Label(loco_frame, text="Richtung: Vorwärts", font=("Arial", 10, "bold"))
        self.dir_label.pack(pady=4)

        # Geschwindigkeitsregler
        self.speed_label = ttk.Label(loco_frame, text="Geschwindigkeit: 0 / 126")
        self.speed_label.pack(pady=(2, 0))

        speed_row = ttk.Frame(loco_frame)
        speed_row.pack(fill="x", pady=5)
        ttk.Button(speed_row, text="−", width=3, command=lambda: self.step_speed(-1)).pack(side="left")
        self.speed_slider = ttk.Scale(
            speed_row, from_=0, to=126, orient="horizontal", command=self.on_speed_change
        )
        ttk.Button(speed_row, text="+", width=3, command=lambda: self.step_speed(1)).pack(side="right")
        self.speed_slider.set(0)
        self.speed_slider.pack(side="left", fill="x", expand=True, padx=6)
        self.speed_slider.bind("<Button-1>", self.on_speed_click)
        self.speed_slider.bind("<B1-Motion>", self.on_speed_click)
        self.speed_slider.bind("<ButtonRelease-1>", lambda e: "break")
        for key, step in (("<plus>", 1), ("<KP_Add>", 1), ("<minus>", -1), ("<KP_Subtract>", -1)):
            self.root.bind(key, lambda e, d=step: self.on_speed_key(d))

        self.btn_stop = ttk.Button(loco_frame, text="HALT (Fahrstufe 0)", command=self.stop_loco)
        self.btn_stop.pack(fill="x", pady=(4, 0))

        # 3. Funktions-Frame (F0 - F39)
        func_frame = ttk.LabelFrame(
            self.left_panel,
            text="Funktionen F0–F39 (Linksklick: Schalten | Rechtsklick: Taster/Dauer & Symbol wählen)",
            padding=10
        )
        func_frame.pack(fill="both", expand=True, padx=15, pady=(5, 10))

        grid_frame = ttk.Frame(func_frame)
        grid_frame.pack(fill="both", expand=True)

        for f_num in range(MAX_FUNC_NUM + 1):
            row = f_num // 5
            col = f_num % 5

            btn = tk.Button(
                grid_frame,
                text="",
                width=12,
                height=1,
                font=("Arial", 9),
                bg="#e0e0e0"
            )
            btn.grid(row=row, column=col, padx=3, pady=3, sticky="ew")

            btn.bind("<ButtonPress-1>", lambda e, n=f_num: self.on_func_press(n))
            btn.bind("<ButtonRelease-1>", lambda e, n=f_num: self.on_func_release(n))
            btn.bind(right_btn, lambda e, n=f_num: self.show_func_context_menu(e, n))
            if is_mac:
                btn.bind("<Control-Button-1>", lambda e, n=f_num: self.show_func_context_menu(e, n))
            btn.bind("<Enter>", lambda e, n=f_num: setattr(self, "hovered_func", n))
            btn.bind("<Leave>", lambda e, n=f_num: setattr(self, "hovered_func", None) if self.hovered_func == n else None)

            self.func_buttons[f_num] = btn

        for c in range(5):
            grid_frame.columnconfigure(c, weight=1)

        btn_all_off = ttk.Button(func_frame, text="Alle Funktionen AUS (Reset)", command=self.reset_all_functions)
        btn_all_off.pack(fill="x", pady=(10, 0))

        # 4. Element-Eigenschaften (unterhalb der Funktionstasten, anfangs ausgeblendet)
        self.tile_props_frame = ttk.LabelFrame(
            self.left_panel,
            text="Gleisbild-Element Eigenschaften",
            padding=8,
        )

        # Zweite Zeile: zuerst gepackt, damit sie unten liegt
        self.prop_link_frame = ttk.Frame(self.tile_props_frame)
        ttk.Label(self.prop_link_frame, text="schaltet mit DCC-Adr.:").pack(side="left")
        self.prop_link_entry = ttk.Entry(self.prop_link_frame, width=12)
        self.prop_link_entry.pack(side="left", padx=(4, 6))
        self.prop_link_entry.bind("<Return>", lambda e: self.save_tile_properties())
        self.prop_link_entry.bind("<FocusOut>", lambda e: self.save_tile_properties())

        self.prop_pos_label = ttk.Label(
            self.tile_props_frame, text="Feld (-, -)", font=("Arial", 9, "bold"), foreground="#1565c0"
        )
        self.prop_pos_label.pack(side="left", padx=(0, 10))

        ttk.Label(self.tile_props_frame, text="Name:").pack(side="left")
        self.prop_name_entry = ttk.Entry(self.tile_props_frame, width=16)
        self.prop_name_entry.pack(side="left", padx=(4, 10))
        self.prop_name_entry.bind("<KeyRelease>", lambda e: self.save_tile_properties())
        self.prop_name_entry.bind("<Return>", lambda e: self.save_tile_properties())
        self.prop_name_entry.bind("<FocusOut>", lambda e: self.save_tile_properties())

        self.prop_addr_label = ttk.Label(self.tile_props_frame, text="DCC-Adr.:")
        self.prop_addr_label.pack(side="left")
        self.prop_addr_entry = ttk.Entry(self.tile_props_frame, width=6)
        self.prop_addr_entry.pack(side="left", padx=(4, 6))
        self.prop_addr_entry.bind("<Return>", lambda e: self.save_tile_properties())
        self.prop_addr_entry.bind("<FocusOut>", lambda e: self.save_tile_properties())

        # Zweite DCC-Adresse (nur sichtbar bei Dreiwegeweiche & Kreuzungsweiche)
        self.prop_addr2_frame = ttk.Frame(self.tile_props_frame)
        ttk.Label(self.prop_addr2_frame, text="DCC-Adr. 2:").pack(side="left")
        self.prop_addr2_entry = ttk.Entry(self.prop_addr2_frame, width=6)
        self.prop_addr2_entry.pack(side="left", padx=(4, 6))
        self.prop_addr2_entry.bind("<Return>", lambda e: self.save_tile_properties())
        self.prop_addr2_entry.bind("<FocusOut>", lambda e: self.save_tile_properties())

        # Besetztmelder (Schienen, Kurven, Zug)
        self.prop_fb_frame = ttk.Frame(self.tile_props_frame)
        entries = []
        for text in ("Modul:", "Eingang:"):
            ttk.Label(self.prop_fb_frame, text=text).pack(side="left")
            entry = ttk.Entry(self.prop_fb_frame, width=4)
            entry.pack(side="left", padx=(4, 6))
            entry.bind("<Return>", lambda e: self.save_tile_properties())
            entry.bind("<FocusOut>", lambda e: self.save_tile_properties())
            entries.append(entry)
        self.prop_modul_entry, self.prop_eingang_entry = entries

        self.prop_invert_label = ttk.Label(self.tile_props_frame, text="Schaltung:")
        self.prop_invert_label.pack(side="left", padx=(4, 0))
        self.prop_invert_var = tk.StringVar(value="normal")
        self.prop_invert_combo = ttk.Combobox(
            self.tile_props_frame,
            textvariable=self.prop_invert_var,
            state="readonly",
            width=10,
            values=["normal", "invertiert"],
        )
        self.prop_invert_combo.pack(side="left", padx=(4, 10))
        self.prop_invert_combo.bind("<<ComboboxSelected>>", lambda e: self.save_tile_properties())


        ttk.Button(
            self.tile_props_frame,
            text="✕",
            width=3,
            command=self.close_tile_properties,
        ).pack(side="right")

    # --- Lok-Bild in ./Images speichern & anzeigen ---

    def resolve_image_path(self, stored_path: str) -> str:
        """Löst relative Pfade (z. B. Images/lok_3.png) relativ zum Programmordner auf."""
        if not stored_path:
            return ""
        if os.path.isabs(stored_path):
            return stored_path
        return os.path.join(APP_DIR, stored_path)

    def choose_loco_image(self):
        if HAS_PIL:
            filetypes = [("Bilddateien", "*.png *.jpg *.jpeg *.webp *.gif *.bmp"), ("Alle Dateien", "*.*")]
        else:
            filetypes = [("PNG / GIF Bilder", "*.png *.gif"), ("Alle Dateien", "*.*")]

        src_path = filedialog.askopenfilename(title="Lok-Bild auswählen", filetypes=filetypes)
        if not src_path:
            return

        os.makedirs(IMAGES_DIR, exist_ok=True)
        addr = self.get_current_addr()
        orig_name = os.path.basename(src_path)

        if addr is not None:
            dest_filename = f"lok_{addr}_{orig_name}"
        else:
            dest_filename = orig_name

        dest_abs_path = os.path.join(IMAGES_DIR, dest_filename)
        try:
            if os.path.abspath(src_path) != os.path.abspath(dest_abs_path):
                shutil.copy2(src_path, dest_abs_path)
            rel_path = os.path.join("Images", dest_filename)
        except Exception:
            rel_path = src_path

        self.current_image_rel_path = rel_path
        self.display_loco_image(rel_path)
        self.save_current_loco_config()

    def clear_loco_image(self):
        if self.current_image_rel_path:
            self.current_image_rel_path = ""
            self.display_loco_image("")
            self.save_current_loco_config()

    def display_loco_image(self, stored_path: str):
        abs_path = self.resolve_image_path(stored_path)
        if not abs_path or not os.path.exists(abs_path):
            self.loco_photo_image = None
            self.loco_image_label.config(image="", text="Lok-Bild\n(Klick zum Wählen)")
            return

        target_w, target_h = 161, 88
        try:
            if HAS_PIL:
                img = Image.open(abs_path)
                img.thumbnail((target_w, target_h), Image.Resampling.LANCZOS)
                self.loco_photo_image = ImageTk.PhotoImage(img)
                self.loco_image_label.config(image=self.loco_photo_image, text="")
            else:
                raw_img = tk.PhotoImage(file=abs_path)
                w, h = raw_img.width(), raw_img.height()
                scale = max(1, int(max(w / target_w, h / target_h)))
                self.loco_photo_image = raw_img.subsample(scale, scale) if scale > 1 else raw_img
                self.loco_image_label.config(image=self.loco_photo_image, text="")
        except Exception:
            self.loco_photo_image = None
            self.loco_image_label.config(image="", text="Bildformat nicht lesbar")

    # --- Richtungsanzeige (grün hinterlegt für aktive Richtung, Schriftgröße 10) ---

    def update_direction_ui(self):
        if self.direction == 1:
            self.dir_label.config(text="Richtung: Vorwärts")
            self.btn_fwd.config(bg="#81c784", activebackground="#66bb6a", font=("Arial", 10, "bold"), relief="sunken")
            self.btn_rev.config(bg="#e0e0e0", activebackground="#d5d5d5", font=("Arial", 10), relief="raised")
        else:
            self.dir_label.config(text="Richtung: Rückwärts")
            self.btn_rev.config(bg="#81c784", activebackground="#66bb6a", font=("Arial", 10, "bold"), relief="sunken")
            self.btn_fwd.config(bg="#e0e0e0", activebackground="#d5d5d5", font=("Arial", 10), relief="raised")

    # --- Kontextmenü für Taster/Dauer & Symbolauswahl ---

    def show_func_context_menu(self, event, f_num: int):
        menu = tk.Menu(self.root, tearoff=0)

        is_mom = self.func_is_momentary[f_num]
        mode_label = "✓ Taster (Moment) -> auf Dauer wechseln" if is_mom else "✓ Dauerfunktion -> auf Taster [T] wechseln"
        menu.add_command(label=mode_label, command=lambda: self.toggle_func_mode(f_num))
        menu.add_separator()

        sym_submenu = tk.Menu(menu, tearoff=0)
        for sym_char, sym_desc in AVAILABLE_SYMBOLS:
            sym_submenu.add_command(
                label=sym_desc,
                command=lambda s=sym_char: self.set_func_symbol(f_num, s)
            )
        menu.add_cascade(label="Symbol zuweisen", menu=sym_submenu)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def set_func_symbol(self, f_num: int, symbol: str):
        self.func_symbols[f_num] = symbol
        self.update_func_button_ui(f_num)
        self.save_current_loco_config()

    def get_func_label(self, f_num: int) -> str:
        base = "F0" if f_num == 0 else f"F{f_num}"
        sym = self.func_symbols.get(f_num, "")
        mom = " [T]" if self.func_is_momentary[f_num] else ""
        if sym:
            return f"{sym} {base}{mom}"
        return f"{base}{mom}"

    def update_func_button_ui(self, f_num: int):
        btn = self.func_buttons[f_num]
        is_on = self.func_states[f_num]
        is_mom = self.func_is_momentary[f_num]

        btn.config(text=self.get_func_label(f_num))
        if is_on:
            btn.config(bg="#81c784")
        else:
            btn.config(bg="#bbdefb" if is_mom else "#e0e0e0")

    def toggle_func_mode(self, f_num: int):
        self.func_is_momentary[f_num] = not self.func_is_momentary[f_num]
        if self.func_is_momentary[f_num] and self.func_states[f_num]:
            self.send_function_state(f_num, False)
        self.update_func_button_ui(f_num)
        self.save_current_loco_config()

    # --- IP-Schnellauswahl ---

    def apply_ip_preset(self, idx: int):
        selected_ip = self.preset_entries[idx].get().strip()
        self.ip_entry.delete(0, tk.END)
        self.ip_entry.insert(0, selected_ip)
        self.set_protocol(self.preset_protocols[idx].get())
        self.save_config()

    def on_protocol_selected(self, idx: int):
        if self.preset_entries[idx].get().strip() == self.ip_entry.get().strip():
            self.set_protocol(self.preset_protocols[idx].get())
        self.save_config()

    def set_protocol(self, protocol: str):
        if protocol == self.protocol:
            return
        if self.is_connected or self.is_connecting:
            self.disconnect_central()
        self.protocol = protocol
        log.info(f"Protokoll gewählt: {protocol}")

    def rename_ip_preset(self, idx: int):
        current_name = self.preset_buttons[idx].cget("text")
        new_name = simpledialog.askstring(
            "Zentrale umbenennen",
            "Neuer Name für den Button:",
            initialvalue=current_name,
            parent=self.root,
        )
        if new_name and new_name.strip():
            self.preset_buttons[idx].config(text=new_name.strip())
            log.info(f"Zentrale '{current_name}' umbenannt in '{new_name.strip()}'")
            self.save_config()

    # --- Funktions-Steuerung (Dauer & Taster, F0–F39) ---

    def on_func_press(self, f_num: int):
        addr = self.get_current_addr()
        if addr is not None and addr != self.loaded_config_addr:
            self.apply_loco_config(addr)

        if self.func_is_momentary[f_num]:
            self.send_function_state(f_num, True)
        else:
            new_state = not self.func_states[f_num]
            self.send_function_state(f_num, new_state)

    def on_func_release(self, f_num: int):
        if self.func_is_momentary[f_num]:
            self.send_function_state(f_num, False)

    def send_function_state(self, f_num: int, state: bool):
        adr_msb, adr_lsb = self.get_loco_address_bytes()
        if adr_msb is None:
            return

        self.func_states[f_num] = state
        self.update_func_button_ui(f_num)

        switch_type = 0x40 if state else 0x00
        db3 = switch_type | (f_num & 0x3F)
        self.send_xbus_command([0xE4, 0xF8, adr_msb, adr_lsb, db3])

    def reset_all_functions(self):
        for f_num in range(MAX_FUNC_NUM + 1):
            if self.func_states[f_num]:
                self.send_function_state(f_num, False)

    # --- Z21 Netzwerk & Protokoll ---

    def get_current_addr(self):
        try:
            addr = int(self.addr_entry.get())
            return addr if 1 <= addr <= 9999 else None
        except ValueError:
            return None

    def get_loco_address_bytes(self):
        addr = self.get_current_addr()
        if addr is None:
            return None, None
        adr_msb = (addr >> 8) & 0x3F
        if addr >= 128:
            adr_msb |= 0xC0
        adr_lsb = addr & 0xFF
        return adr_msb, adr_lsb

    def log_once(self, message: str):
        """Wiederkehrende Fehler nur einmal je Verbindungsversuch eintragen."""
        if message not in self.logged_errors:
            self.logged_errors.add(message)
            log.error(message)

    def send_z21_packet(self, header_le: int, data: bytes = b"", force: bool = False):
        if not self.is_connected and not force:
            return
        ip = self.ip_entry.get().strip()
        if self.protocol in TCP_CLIENTS:
            if self.ecos is None or not self.ecos.alive:
                if header_le == 0x0030 or not force:
                    return
                self.ecos = TCP_CLIENTS[self.protocol](self, ip)
            self.ecos.z21(header_le, data)
            return
        packet_len = 4 + len(data)
        packet = struct.pack("<HH", packet_len, header_le) + data
        try:
            self.sock.sendto(packet, (ip, self.port))
        except Exception as e:
            self.log_once(f"Senden an '{ip}' fehlgeschlagen: {e}")

    def note_speed(self, addr, speed: int):
        if addr is None:
            return
        if speed > 0 or self.loco_speed.get(addr, 0) > 0:
            self.loco_moved[addr] = time.monotonic()
        self.loco_speed[addr] = speed

    def is_moving(self, addr: str) -> bool:
        """Fährt die Lok (oder hat sie gerade erst angehalten)?"""
        if not addr.isdigit():
            return False
        addr = int(addr)
        if addr not in self.loco_speed:
            # Z21 meldet jede abgefragte Lok; andere Protokolle kennen nur die hier gesteuerten
            return self.protocol in TCP_CLIENTS
        return self.loco_speed[addr] > 0 or time.monotonic() - self.loco_moved.get(addr, -10.0) < 3.0

    def subscribe_train_locos(self):
        """Fragt die Fahrstufen aller Loks im Gleisbild ab und abonniert deren Änderungen (nur Z21)."""
        if self.protocol in TCP_CLIENTS or not self.is_connected:
            return
        found = {t.dcc_addr for t in self.track_tiles.values() if t.element_type == "train"}
        found |= set(self.block_addr.values()) | set(self.train_tail.values())
        addrs = sorted(int(a) for a in found if a.isdigit() and 0 < int(a) <= 9999)
        current = self.get_current_addr()
        if current is not None and len(addrs) > 15:
            addrs.append(current)  # die Zentrale behält nur die letzten 16 Abos
        for addr in addrs:
            high = (addr >> 8) | (0xC0 if addr >= 128 else 0)
            self.send_xbus_command([0xE3, 0xF0, high, addr & 0xFF])

    def send_xbus_command(self, x_data, force: bool = False):
        if x_data[:2] == [0xE4, 0x13]:
            self.note_speed(((x_data[2] & 0x3F) << 8) | x_data[3], max(0, (x_data[4] & 0x7F) - 1))
        xor_byte = 0
        for b in x_data:
            xor_byte ^= b
        self.send_z21_packet(0x0040, bytes(x_data + [xor_byte]), force=force)

    def start_heartbeat(self):
        """Startet den zyklischen Heartbeat (alle 20 Sekunden), um das Z21-Abo aktiv zu halten."""
        self.stop_heartbeat()
        self.heartbeat_loop()

    def heartbeat_loop(self):
        if not self.running:
            return
        self.subscribe_train_locos()

        if self.is_connected or self.is_connecting:
            elapsed = time.monotonic() - self.last_rx_time

            if self.is_connected and elapsed > 12.0:
                # Verbindung im laufenden Betrieb abgebrochen -> auf automatischen Reconnect warten
                self.is_connected = False
                self.is_connecting = True
                log.warning("Verbindung zur Zentrale verloren")
                self.reset_feedback()
                self.status_label.config(
                    text="Status: Verbindung verloren (Suche Zentrale...)", foreground="red"
                )

            # Alle 5 Sekunden Status & Seriennummer abfragen (hält Abo aktiv & prüft Erreichbarkeit)
            self.send_z21_packet(0x0050, struct.pack("<I", BROADCAST_FLAGS), force=True)
            self.send_xbus_command([0x21, 0x24], force=True)
            if self.central_serial is None or not self.is_connected:
                self.send_z21_packet(0x0010, b"", force=True)

            self.heartbeat_job = self.root.after(5000, self.heartbeat_loop)


    def stop_heartbeat(self):
        """Stoppt einen laufenden Heartbeat-Timer."""
        if self.heartbeat_job is not None:
            self.root.after_cancel(self.heartbeat_job)
            self.heartbeat_job = None

    def connect_and_poll(self):
        self.stop_heartbeat()
        if self.connect_timeout_job is not None:
            self.root.after_cancel(self.connect_timeout_job)

        self.is_connected = False
        self.is_connecting = True
        self.save_config()
        self.status_label.config(text="Status: Verbinde...", foreground="#1565c0")
        self.logged_errors.clear()
        if self.ecos is not None:
            self.ecos.close()
            self.ecos = None
        self.reset_feedback()
        self.track_state = None
        log.info(f"Verbindungsaufbau mit Zentrale {self.ip_entry.get().strip()}")

        # Seriennummer abfragen (garantierte Sofort-Antwort der Zentrale) + Broadcasts abonnieren
        self.send_z21_packet(0x0010, b"", force=True)
        self.send_z21_packet(0x0050, struct.pack("<I", BROADCAST_FLAGS), force=True)
        self.send_xbus_command([0x21, 0x24], force=True)

        # Nach 3 Sekunden ohne Antwort Timeout melden
        self.connect_timeout_job = self.root.after(3000, self.on_connect_timeout)

    def on_connect_timeout(self):
        self.connect_timeout_job = None
        if self.is_connecting and not self.is_connected:
            self.is_connecting = False
            self.status_label.config(text="Status: Keine Antwort von Zentrale", foreground="red")
            log.error("Keine Antwort von Zentrale")

    def confirm_connection(self):
        """Wird aufgerufen, sobald das erste Antwortpaket der Zentrale eintrifft."""
        if self.connect_timeout_job is not None:
            self.root.after_cancel(self.connect_timeout_job)
            self.connect_timeout_job = None

        if not self.is_connected:
            self.is_connected = True
            self.is_connecting = False
            self.update_status_label("Status: Verbunden", "green")
            log.info(f"Verbunden mit Zentrale {self.ip_entry.get().strip()} (SN: {self.central_serial})")
            self.request_loco_info()
            self.start_heartbeat()
            if self.trackplan_visible:
                self.query_accessory_states()
            else:
                self.query_feedback()


    def update_status_label(self, base_text: str, color: str):
        """Aktualisiert das Status-Label und hängt bei aktiver Verbindung die Seriennummer an."""
        sn_text = (
            f" (SN: {self.central_serial})"
            if self.is_connected and self.central_serial is not None
            else ""
        )
        self.status_label.config(text=f"{base_text}{sn_text}", foreground=color)


    def disconnect_central(self):
        """Schaltet die Gleisspannung ab und trennt die Verbindung zur Zentrale."""
        self.stop_heartbeat()
        if self.connect_timeout_job is not None:
            self.root.after_cancel(self.connect_timeout_job)
            self.connect_timeout_job = None

        if self.is_connected:
            self.send_xbus_command([0x21, 0x80], force=True)
            self.send_z21_packet(0x0050, struct.pack("<I", 0x00000000), force=True)
            self.send_z21_packet(0x0030, b"", force=True)

        self.is_connected = False
        self.is_connecting = False
        self.central_serial = None
        self.reading_cv_state = None
        self.btn_read_loco.config(state="normal")
        self.status_label.config(text="Status: Getrennt (Gleis AUS)", foreground="gray")
        self.reset_feedback()
        log.info("Verbindung getrennt")
        self.accessory_status_label.config(text="")

    def request_loco_info(self):
        adr_msb, adr_lsb = self.get_loco_address_bytes()
        if adr_msb is not None:
            self.send_xbus_command([0xE3, 0xF0, adr_msb, adr_lsb])

    def _pulse_accessory(self, addr: int, port_bit: int):
        """Aktiviert einen einzelnen Weichenausgang (Q=1) und schaltet ihn nach 150 ms wieder ab."""
        if not (1 <= addr <= 2048):
            return
        f_adr = addr - 1
        adr_msb = (f_adr >> 8) & 0xFF
        adr_lsb = f_adr & 0xFF

        db2_on = 0x80 | 0x08 | port_bit
        db2_off = 0x80 | port_bit
        self.send_xbus_command([0x53, adr_msb, adr_lsb, db2_on])
        self.root.after(150, lambda: self.send_xbus_command([0x53, adr_msb, adr_lsb, db2_off]))

    def switch_linked(self, source: TrackTileData):
        """Schaltet die unter "schaltet mit" eingetragenen Adressen in dieselbe Stellung, auch verkettet."""
        def numbers(text):
            return [int(p) for p in re.split(r"[,; ]+", text) if p.isdigit() and 1 <= int(p) <= 2048]

        todo = numbers(source.link_addr)
        done = set(numbers(f"{source.dcc_addr} {source.dcc_addr2}"))
        delay = 0
        while todo:
            addr = todo.pop(0)
            if addr in done:
                continue  # verhindert Endlosschleifen
            done.add(addr)
            targets = [
                t for t in self.track_tiles.values()
                if t is not source and t.element_type in SWITCH_TYPES and numbers(t.dcc_addr) == [addr]
            ]
            delay += 400  # Antriebe nacheinander schalten
            if not targets:  # Adresse ohne Feld im Gleisbild: direkt senden
                self.root.after(delay, lambda a=addr, p=int(source.state > 0): self._pulse_accessory(a, p))
                continue
            for target in targets:
                target.state = source.state if target.element_type == "turnout_3way" else min(source.state, 1)
                self.draw_tile(target)
                todo += numbers(target.link_addr)
                done.update(numbers(target.dcc_addr2))
            self.root.after(delay, lambda t=targets[0]: self.send_accessory_command(t))

    def send_accessory_command(self, tile: TrackTileData):
        """Sendet Z21-Weichenbefehle (LAN_X_SET_TURNOUT) für 1 oder 2 DCC-Adressen."""
        try:
            addr1 = int(tile.dcc_addr)
        except ValueError:
            return
        if not (1 <= addr1 <= 2048):
            return

        if tile.element_type in ("turnout_3way", "double_slip"):
            try:
                addr2 = int(tile.dcc_addr2) if tile.dcc_addr2.strip() else addr1 + 1
            except ValueError:
                addr2 = addr1 + 1

            if tile.element_type == "turnout_3way":
                p1 = 1 if tile.state == 1 else 0
                p2 = 1 if tile.state == 2 else 0
            else:  # double_slip: state 0 = Gerade (0,0), state 1 = Abzweig (1,1)
                p1 = 1 if tile.state == 1 else 0
                p2 = 1 if tile.state == 1 else 0

            if tile.inverted:
                p1, p2 = 1 - p1, 1 - p2

            self._pulse_accessory(addr1, p1)
            if 1 <= addr2 <= 2048:
                self.root.after(180, lambda: self._pulse_accessory(addr2, p2))
            return

        active_state = 1 - tile.state if tile.inverted else tile.state
        port_bit = 1 if active_state > 0 else 0
        self._pulse_accessory(addr1, port_bit)


    # --- Lok-Adresse vom Gleis lesen (CV29, CV1, CV17/CV18) ---

    def send_cv_read(self, cv_number: int):
        cv_idx = cv_number - 1
        cv_msb = (cv_idx >> 8) & 0x03
        cv_lsb = cv_idx & 0xFF
        self.send_xbus_command([0x23, 0x11, cv_msb, cv_lsb])

    def read_loco_address_from_track(self):
        if self.protocol == PIKO_PROTOCOL:
            if not self.is_connected:
                self.connect_and_poll()
            elif self.ecos is not None:
                self.ecos.send("0B0200")
            self.read_status_label.config(
                text="PIKO-Lokliste aktualisiert", foreground="green"
            )
            return            
        if self.protocol in TCP_CLIENTS:
            self.read_status_label.config(text=f"Adresse auslesen: mit {self.protocol} nicht verfügbar", foreground="red")
            return
        if not self.is_connected:
            self.connect_and_poll()
        self.cv_values = {}
        self.reading_cv_state = "CV29"
        self.btn_read_loco.config(state="disabled")
        self.read_status_label.config(text="Lese CV29 vom Gleis...", foreground="#1565c0")
        self.send_cv_read(29)

    def handle_cv_result(self, cv_num: int, value: int):
        if self.reading_cv_state is None:
            return

        self.cv_values[cv_num] = value

        if self.reading_cv_state == "CV29" and cv_num == 29:
            is_long_addr = (value & 0x20) != 0
            if is_long_addr:
                self.reading_cv_state = "CV17"
                self.read_status_label.config(text="Lange Adresse: Lese CV17...")
                self.send_cv_read(17)
            else:
                self.reading_cv_state = "CV1"
                self.read_status_label.config(text="Kurze Adresse: Lese CV1...")
                self.send_cv_read(1)

        elif self.reading_cv_state == "CV1" and cv_num == 1:
            self.finish_loco_address_read(value)

        elif self.reading_cv_state == "CV17" and cv_num == 17:
            self.reading_cv_state = "CV18"
            self.read_status_label.config(text="Lange Adresse: Lese CV18...")
            self.send_cv_read(18)

        elif self.reading_cv_state == "CV18" and cv_num == 18:
            cv17 = self.cv_values.get(17, 192)
            long_addr = ((cv17 - 192) << 8) + value
            self.finish_loco_address_read(long_addr)

    def finish_loco_address_read(self, address: int):
        self.reading_cv_state = None
        self.btn_read_loco.config(state="normal")
        self.addr_entry.delete(0, tk.END)
        self.addr_entry.insert(0, str(address))
        self.read_status_label.config(text=f"Adresse {address} gelesen!", foreground="green")

        self.apply_loco_config(address)
        self.save_config()
        self.refresh_loco_dropdown()

        self.set_track_power(True)
        self.root.after(250, self.request_loco_info)

    def handle_cv_nack(self):
        if self.reading_cv_state is not None:
            self.reading_cv_state = None
            self.btn_read_loco.config(state="normal")
            self.read_status_label.config(text="Keine Lok erkannt (NACK)", foreground="red")
            log.error("Lok abrufen: keine Lok erkannt (NACK)")
            self.set_track_power(True)

    # --- Fahrsteuerung ---

    def set_track_power(self, on: bool):
        self.send_xbus_command([0x21, 0x81 if on else 0x80])

    def set_direction(self, direction: int):
        self.direction = direction
        self.update_direction_ui()
        self.update_loco_drive()

    def on_speed_click(self, event):
        """Setzt den Regler direkt an die Stelle des Mauszeigers."""
        start = self.speed_slider.coords(0)[0]
        end = self.speed_slider.coords(126)[0]
        if end > start:
            fraction = min(1.0, max(0.0, (event.x - start) / (end - start)))
            self.speed_slider.set(round(fraction * 126))
        return "break"

    def step_speed(self, delta: int):
        speed = round(float(self.speed_slider.get())) + delta
        self.speed_slider.set(min(126, max(0, speed)))

    def on_speed_key(self, delta: int):
        if not isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, ttk.Combobox)):
            self.step_speed(delta)

    # --- Menüleiste und Zusatzfenster ---

    def create_menu(self):
        # Eigene, optisch abgehobene Menüleiste (Windows ignoriert Farben/Fettschrift bei tk.Menu)
        menubar = tk.Frame(
            self.root,
            bg="#cfd8dc",           # Dezent abgehobener Blaugrau-Ton
            bd=1,
            # relief="raised",        # 3D-Abhebung vom restlichen Fenster
            highlightthickness=1,
            highlightbackground="#90a4ae",
        )
        menubar.pack(side="top", fill="x")

        base_font = tkfont.Font(family="Arial", size=10, weight="bold")
        under_font = tkfont.Font(family="Arial", size=10, weight="bold", underline=True)

        def add_menu_entry(text: str, cmd):
            # Container pro Menüpunkt mit Hover-Effekt
            item = tk.Frame(menubar, bg="#cfd8dc", cursor="hand2", padx=10, pady=4)
            item.pack(side="left", padx=(2, 0))

            lbl_first = tk.Label(
                item, text=text[0], font=under_font, bg="#cfd8dc", fg="#102027",
                cursor="hand2", padx=0, pady=0, bd=0
            )
            lbl_rest = tk.Label(
                item, text=text[1:], font=base_font, bg="#cfd8dc", fg="#102027",
                cursor="hand2", padx=0, pady=0, bd=0
            )
            lbl_first.pack(side="left")
            lbl_rest.pack(side="left")

            def on_enter(e):
                for w in (item, lbl_first, lbl_rest):
                    w.config(bg="#b0bec5")

            def on_leave(e):
                for w in (item, lbl_first, lbl_rest):
                    w.config(bg="#cfd8dc")

            def on_click(e):
                cmd()

            for w in (item, lbl_first, lbl_rest):
                w.bind("<Enter>", on_enter)
                w.bind("<Leave>", on_leave)
                w.bind("<Button-1>", on_click)

        add_menu_entry("Lok", self.open_loco_window)
        add_menu_entry("Besetztmelder", self.open_monitor_window)
        add_menu_entry("Hilfe", self.open_help_window)

        def toggle_win(win_attr, opener):
            win = getattr(self, win_attr)
            if self.is_open(win):
                win.destroy()
            else:
                opener()

        self.root.bind_all("<Alt-l>", lambda e: toggle_win("loco_window", self.open_loco_window))
        self.root.bind_all("<Alt-L>", lambda e: toggle_win("loco_window", self.open_loco_window))
        self.root.bind_all("<Command-l>", lambda e: toggle_win("loco_window", self.open_loco_window))
        self.root.bind_all("<F2>", lambda e: toggle_win("loco_window", self.open_loco_window))

        self.root.bind_all("<Alt-b>", lambda e: toggle_win("monitor_window", self.open_monitor_window))
        self.root.bind_all("<Alt-B>", lambda e: toggle_win("monitor_window", self.open_monitor_window))
        self.root.bind_all("<Command-b>", lambda e: toggle_win("monitor_window", self.open_monitor_window))
        self.root.bind_all("<F3>", lambda e: toggle_win("monitor_window", self.open_monitor_window))

        self.root.bind_all("<F1>", lambda e: toggle_win("help_window", self.open_help_window))
        

    def is_open(self, window) -> bool:
        return window is not None and bool(window.winfo_exists())

    def show_window(self, window) -> bool:
        if not self.is_open(window):
            return False
        window.deiconify()
        window.lift()
        window.focus_set()
        return True

    def open_loco_window(self):
        if self.show_window(self.loco_window):
            return
        addr = self.get_current_addr()
        if str(addr) in self.config_data.get("locos", {}):
            self.save_current_loco_config()
        win = self.loco_window = tk.Toplevel(self.root)
        win.title("Lokverwaltung")
        win.geometry("860x420")

        buttons = ttk.Frame(win, padding=8)
        buttons.pack(side="bottom", fill="x")
        ttk.Button(buttons, text="Hinzufügen", command=lambda: self.edit_loco(None)).pack(side="left")
        ttk.Button(buttons, text="Ändern", command=self.edit_selected_loco).pack(side="left", padx=6)
        ttk.Button(buttons, text="Löschen", command=self.delete_selected_loco).pack(side="left")
        ttk.Button(buttons, text="Schließen", command=win.destroy).pack(side="right")

        table = ttk.Frame(win)
        table.pack(side="top", fill="both", expand=True, padx=8, pady=(8, 0))
        table.rowconfigure(1, weight=1)
        table.columnconfigure(0, weight=1)
        head = self.loco_head = tk.Canvas(table, height=LOCO_ROW_HEIGHT, highlightthickness=0, bg="#d9d9d9")
        body = self.loco_body = tk.Canvas(table, highlightthickness=0, bg="white")

        def xview(*args):
            body.xview(*args)
            head.xview(*args)

        yscroll = ttk.Scrollbar(table, orient="vertical", command=body.yview)
        xscroll = ttk.Scrollbar(table, orient="horizontal", command=xview)
        body.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        head.grid(row=0, column=0, sticky="ew")
        body.grid(row=1, column=0, sticky="nsew")
        yscroll.grid(row=1, column=1, sticky="ns")
        xscroll.grid(row=2, column=0, sticky="ew")

        body.bind("<Button-1>", self.on_loco_click)
        body.bind("<Double-1>", self.on_loco_double_click)
        body.bind("<Configure>", lambda e: self.refresh_loco_table())
        body.bind("<MouseWheel>", lambda e: body.yview_scroll(self._scroll_units(e.delta), "units"))
        body.bind("<Button-4>", lambda e: body.yview_scroll(-1, "units"))
        body.bind("<Button-5>", lambda e: body.yview_scroll(1, "units"))
        self.selected_loco = None
        self.refresh_loco_table()

    def function_summary(self, loco: dict) -> str:
        functions = loco.get("functions", loco)
        parts = []
        for num in range(MAX_FUNC_NUM + 1):
            data = functions.get(str(num), {})
            symbol = data.get("symbol", "💡" if num == 0 else "")
            momentary = " (Taster)" if data.get("momentary") else ""
            if symbol or momentary:
                parts.append(f"F{num} {symbol}{momentary}".strip())
        return ", ".join(parts)

    def refresh_loco_table(self):
        """Zeichnet die Tabelle mit Zeilen- und Spaltenlinien."""
        if not self.is_open(self.loco_window):
            return
        locos = self.config_data.get("locos", {})
        self.loco_rows = sorted((k for k in locos if k.isdigit()), key=int)
        if self.selected_loco not in self.loco_rows:
            self.selected_loco = None
        rows = [
            (key, locos[key].get("name", ""), locos[key].get("manufacturer", ""),
             locos[key].get("article_no", ""), self.function_summary(locos[key]))
            for key in self.loco_rows
        ]

        # Spalten so breit machen, dass der längste Eintrag hineinpasst
        measure = tkfont.nametofont("TkDefaultFont").measure
        widths = [
            max([width] + [measure(str(row[i])) + 16 for row in rows])
            for i, (_, width) in enumerate(LOCO_COLUMNS)
        ]
        widths[-1] += max(0, self.loco_body.winfo_width() - sum(widths) - 1)
        total = sum(widths)

        def draw_row(canvas, y, values, fill):
            x = 0
            for idx, (value, width) in enumerate(zip(values, widths)):
                canvas.create_rectangle(x, y, x + width, y + LOCO_ROW_HEIGHT, fill=fill, outline="#808080")
                if idx < 4:
                    canvas.create_text(
                        x + width / 2, y + LOCO_ROW_HEIGHT / 2, anchor="center", text=value, font="TkDefaultFont"
                    )
                else:
                    canvas.create_text(
                        x + 6, y + LOCO_ROW_HEIGHT / 2, anchor="w", text=value, font="TkDefaultFont"
                    )
                x += width

        self.loco_head.delete("all")
        draw_row(self.loco_head, 0, [title for title, _ in LOCO_COLUMNS], "#d9d9d9")
        self.loco_body.delete("all")
        for i, row in enumerate(rows):
            fill = "#cfe4ff" if row[0] == self.selected_loco else "white"
            draw_row(self.loco_body, i * LOCO_ROW_HEIGHT, row, fill)
        height = max(len(rows) * LOCO_ROW_HEIGHT + 1, self.loco_body.winfo_height())
        self.loco_head.configure(scrollregion=(0, 0, total + 1, LOCO_ROW_HEIGHT))
        self.loco_body.configure(scrollregion=(0, 0, total + 1, height), yscrollincrement=LOCO_ROW_HEIGHT)

    def loco_at(self, event):
        row = int(self.loco_body.canvasy(event.y) // LOCO_ROW_HEIGHT)
        return self.loco_rows[row] if 0 <= row < len(self.loco_rows) else None

    def on_loco_click(self, event):
        self.selected_loco = self.loco_at(event)
        self.refresh_loco_table()

    def on_loco_double_click(self, event):
        if self.loco_at(event) is not None:
            self.edit_loco(int(self.loco_at(event)))

    def selected_loco_addr(self):
        if self.selected_loco is None:
            messagebox.showinfo("Lokverwaltung", "Bitte zuerst eine Lok auswählen.", parent=self.loco_window)
            return None
        return int(self.selected_loco)

    def edit_selected_loco(self):
        addr = self.selected_loco_addr()
        if addr is not None:
            self.edit_loco(addr)

    def delete_selected_loco(self):
        addr = self.selected_loco_addr()
        if addr is not None:
            self.delete_loco(addr, self.loco_window)

    def edit_loco(self, old_addr):
        loco = self.config_data.get("locos", {}).get(str(old_addr), {})
        dialog = tk.Toplevel(self.loco_window)
        dialog.title("Lok ändern" if old_addr else "Lok hinzufügen")
        dialog.resizable(False, False)
        dialog.transient(self.loco_window)
        fields = (
            ("DCC-Adresse:", str(old_addr or "")), ("Lokname:", loco.get("name", "")),
            ("Hersteller:", loco.get("manufacturer", "")), ("Artikel-Nr.:", loco.get("article_no", "")),
        )
        entries = []
        for row, (label, value) in enumerate(fields):
            ttk.Label(dialog, text=label).grid(row=row, column=0, padx=8, pady=4, sticky="w")
            entry = ttk.Entry(dialog, width=32)
            entry.insert(0, value)
            entry.grid(row=row, column=1, padx=8, pady=4)
            entries.append(entry)

        def accept(event=None):
            if self.store_loco(old_addr, *(e.get().strip() for e in entries), parent=dialog):
                dialog.destroy()

        row = ttk.Frame(dialog, padding=8)
        row.grid(row=len(fields), column=0, columnspan=2, sticky="e")
        ttk.Button(row, text="Speichern", command=accept).pack(side="left", padx=6)
        ttk.Button(row, text="Abbrechen", command=dialog.destroy).pack(side="left")
        dialog.bind("<Return>", accept)
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        dialog.wait_visibility()
        dialog.grab_set()
        entries[0].focus_set()

    def store_loco(self, old_addr, addr_text, name, manufacturer, article_no, parent=None) -> bool:
        locos = self.config_data.setdefault("locos", {})
        if not addr_text.isdigit() or not 1 <= int(addr_text) <= 9999:
            messagebox.showerror("Lok", "Die Adresse muss zwischen 1 und 9999 liegen.", parent=parent)
            return False
        addr = int(addr_text)
        if addr != old_addr and str(addr) in locos:
            messagebox.showerror("Lok", f"Adresse {addr} ist bereits vergeben.", parent=parent)
            return False
        current = self.get_current_addr()
        old = locos.pop(str(old_addr), {}) if old_addr else {}
        functions = old.get("functions", {k: v for k, v in old.items() if k.isdigit()})
        locos[str(addr)] = {
            "name": name, "manufacturer": manufacturer, "article_no": article_no,
            "image": old.get("image", ""), "functions": functions,
        }
        if self.deleted_addr == addr:
            self.deleted_addr = None
        if current is not None and current in (addr, old_addr):
            # Angezeigte Lok ist betroffen: Hauptfenster neu laden
            self.addr_entry.delete(0, tk.END)
            self.addr_entry.insert(0, str(addr))
            self.apply_loco_config(addr)
            self.request_loco_info()
        self.save_config()
        self.refresh_loco_dropdown()
        if old_addr is None:
            log.info(f"Lok angelegt: Adresse {addr} '{name}'")
        else:
            log.info(f"Lok geändert: Adresse {old_addr} -> {addr} '{name}'")
        return True

    def open_monitor_window(self):
        if self.show_window(self.monitor_window):
            return
        win = self.monitor_window = tk.Toplevel(self.root)
        win.title("Rückmeldemonitor")
        win.geometry("400x600")
        ttk.Label(
            win, padding=8, text="Grün: Rückmelder gefunden   Rot: Rückmeldung (besetzt)"
        ).pack(side="top", anchor="w")

        # Feste Kopfzeile (1 bis 8) oberhalb des scrollbaren Bereichs
        size, left, header_h = 34, 90, 26
        head = tk.Canvas(win, height=header_h + 4, bg="#f0f0f0", highlightthickness=0)
        head.pack(side="top", fill="x")
        for port in range(1, 9):
            x = left + (port - 1) * size
            head.create_rectangle(x, 2, x + size, 2 + header_h, fill="#e0e0e0", outline="#999999")
            head.create_text(
                x + size / 2, 2 + header_h / 2, anchor="center", font=("Arial", 9, "bold"), text=str(port)
            )

        canvas = self.monitor_canvas = tk.Canvas(win, bg="#f0f0f0", highlightthickness=0)
        scroll = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(self._scroll_units(e.delta), "units"))
        canvas.bind("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))
        canvas.bind("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))
        self.update_monitor()
        if self.is_connected:
            self.query_feedback()

    def update_monitor(self):
        if not self.is_open(self.monitor_window):
            return
        canvas = self.monitor_canvas
        canvas.delete("all")
        found = set(self.rbus_occupied) | set(self.can_occupied) | set(self.can_locos)
        # R-Bus Module 1-20, dazu gemeldete CAN-Module mit anderen Adressen
        modules = sorted(set(range(1, 21)) | {module for module, _ in found})
        size, left = 34, 90
        for row, module in enumerate(modules):
            y = 4 + row * size
            fill = "white" if row % 2 == 0 else "#fff9c4"
            canvas.create_text(8, y + size / 2, anchor="w", font=("Arial", 10, "bold"),
                               text=str((module - 1) * 8 + 1))
            canvas.create_text(left - 8, y + size / 2, anchor="e", font=("Arial", 8), fill="#666666",
                               text=f"M{module}")
            for port in range(1, 9):
                x = left + (port - 1) * size
                canvas.create_rectangle(x, y, x + size, y + size, fill=fill, outline="#999999")
                key = (module, port)
                if key in found:
                    occupied = self.rbus_occupied.get(key) or self.can_occupied.get(key)
                    canvas.create_rectangle(
                        x + 8, y + 8, x + size - 8, y + size - 8, width=3 if occupied else 1,
                        fill="#ff1f1f" if occupied else "#2e9d3a",
                        outline="#ff9a9a" if occupied else "#1b5e20",
                    )
        canvas.configure(scrollregion=(0, 0, left + 8 * size + 8, 12 + len(modules) * size))


    def open_help_window(self):
        if self.show_window(self.help_window):
            return
        win = self.help_window = tk.Toplevel(self.root)
        win.title("Hilfe & Info")
        win.resizable(False, False)

        ttk.Label(
            win,
            padding=(16, 14, 16, 10),
            justify="left",
            wraplength=580,
            font=("Arial", 12),
            text=(
                "Zentrale & Protokoll: Unterstützt Z21 (UDP 21105), PIKO SmartControl wlan (TCP 55566), "
                "ESU ECoS (TCP 15471) und WiThrottle (TCP 12090). Abweichende Ports können per Doppelpunkt "
                "angehängt werden (z. B. 192.168.0.5:12091).\n\n"
                "Lok abrufen: Liest bei der Z21 die Adresse über das Programmiergleis (CV1/CV17/CV18). "
                "Bei PIKO wird stattdessen die Lokliste aus der Zentrale geladen. Bei der ECoS müssen "
                "Loks vorab in der Zentrale angelegt sein.\n\n"
                "Geschwindigkeit & Funktionen (F0–F39): Klick auf den Regler springt zur Mausposition; "
                "+ und − ändern um eine Fahrstufe. Linksklick auf F-Tasten schaltet, Rechtsklick wählt "
                "Symbol oder Taster-Modus (Schnelltaste T bei Mauszeiger über der Taste).\n\n"
                "Gleisbild & Zugverfolgung: Linksklick schaltet Weichen/Signale, Rechtsklick wählt ein Element, "
                "E (oder Seitentaste) öffnet die Eigenschaften, R (oder Mittelklick) dreht um 90°. "
                "Beim Öffnen des Gleisbilds werden alle Weichen/Signale auf den gespeicherten Stand gestellt. "
                "Waagerechte 'Zug'-Felder bilden eine Gruppe und geben bei hinterlegtem Rückmelder "
                "die Lokadresse automatisch an das nächste besetzte Zug-Feld weiter.\n\n"
                "Menü & Kürzel: Lokverwaltung (Alt+L / F2), Besetztmelder (Alt+B / F3), Hilfe (F1).\n\n"
                "Speicherorte: Einstellungen in 'loksteuerung_config.json', Protokoll im Ordner 'Log', "
                "Gleisbilder in 'Maps', Lokbilder in 'Images'."
            ),
        ).pack(fill="x")

        ttk.Separator(win, orient="horizontal").pack(fill="x", padx=16, pady=(2, 6))

        ttk.Label(
            win,
            padding=(16, 4, 16, 8),
            justify="left",
            wraplength=580,
            font=("Arial", 10),
            foreground="#37474f",
            text=(
                "Über dieses Programm:\n"
                "Kostenlose Freeware – ein privates Hobbyprojekt von Andreas K., welches mit Unterstützung von KI entwickelt wurde. "
                "Es besteht keinerlei Verbindung zu den Firmen Roco/Fleischmann, PIKO, ESU oder YaMoRC oder Digikeijs. "
                "Alle genannten Markennamen sind Eigentum der jeweiligen Hersteller. "
                "Nutzung auf eigene Gefahr und ohne Gewähr."
            ),
        ).pack(fill="x")

        bottom_bar = ttk.Frame(win)
        bottom_bar.pack(fill="x", padx=16, pady=(4, 12))
        bottom_bar.columnconfigure(0, weight=1)
        bottom_bar.columnconfigure(1, weight=0)
        bottom_bar.columnconfigure(2, weight=1)

        ttk.Button(bottom_bar, text="Schließen", command=win.destroy).grid(row=0, column=1)
        ttk.Label(
            bottom_bar, text="Version 0.53", foreground="#546e7a", font=("Arial", 8)
        ).grid(row=0, column=2, sticky="se")


    def on_speed_change(self, val):
        if self.updating_from_feedback:
            return
        speed = int(float(val))
        self.speed_label.config(text=f"Geschwindigkeit: {speed} / 126")
        if self.speed_send_job is not None:
            self.root.after_cancel(self.speed_send_job)
        self.speed_send_job = self.root.after(40, self.update_loco_drive)

    def stop_loco(self):
        if self.speed_send_job is not None:
            self.root.after_cancel(self.speed_send_job)
            self.speed_send_job = None
        self.speed_slider.set(0)
        self.speed_label.config(text="Geschwindigkeit: 0 / 126")
        self.update_loco_drive()

    def update_loco_drive(self):
        self.speed_send_job = None
        adr_msb, adr_lsb = self.get_loco_address_bytes()
        if adr_msb is None:
            return
        speed = int(self.speed_slider.get())
        dcc_speed = 0 if speed == 0 else speed + 1
        speed_byte = (self.direction << 7) | dcc_speed
        self.send_xbus_command([0xE4, 0x13, adr_msb, adr_lsb, speed_byte])

    # --- Empfangs-Thread & Rückmeldungs-Parser ---

    def receive_loop(self):
        while self.running:
            try:
                data, _ = self.sock.recvfrom(1024)
                if self.protocol not in TCP_CLIENTS and (self.is_connected or self.is_connecting):
                    self.parse_z21_packets(data)
            except socket.timeout:
                continue
            except Exception as e:
                if self.running:
                    self.log_once(f"Empfangsfehler: {e}")
                    continue

    def parse_z21_packets(self, data: bytes):
        idx = 0
        while idx + 4 <= len(data):
            pkt_len, header = struct.unpack_from("<HH", data, idx)
            if pkt_len < 4 or idx + pkt_len > len(data):
                break
            payload = data[idx + 4: idx + pkt_len]
            idx += pkt_len

            # Zeitstempel des letzten empfangenen Pakets merken
            self.last_rx_time = time.monotonic()

            # LAN_GET_SERIAL_NUMBER (0x0010): 4-Byte Seriennummer auslesen
            if header == 0x0010 and len(payload) >= 4:
                self.central_serial = struct.unpack("<I", payload[:4])[0]
                if self.is_connected:
                    self.root.after(0, lambda: self.update_status_label("Status: Verbunden", "green"))

            # Jedes gültige Paket bestätigt die Verbindung (auch nach kurzem Verbindungsverlust)
            if self.is_connecting and not self.is_connected:
                self.root.after(0, self.confirm_connection)

            if header == 0x0080 and len(payload) >= 11:
                self.root.after(0, lambda g=payload[0], d=bytes(payload[1:11]): self.apply_rbus(g, d))
            elif header == 0x00C4 and len(payload) >= 10:
                _, module, port, kind, v1, v2 = struct.unpack("<HHBBHH", payload[:10])
                self.root.after(0, lambda a=(module, port, kind, v1, v2): self.apply_can_detector(*a))

            if header == 0x0040 and len(payload) >= 2:
                self.handle_xbus_response(payload)


    def handle_xbus_response(self, xbus: bytes):
        x_header = xbus[0]

        # Gleiszustand nur bei Änderungen protokollieren
        state = None
        if x_header == 0x61 and len(xbus) >= 2:
            state = {0x00: "Gleisspannung AUS", 0x01: "Gleisspannung EIN", 0x08: "KURZSCHLUSS"}.get(xbus[1])
        elif x_header == 0x62 and len(xbus) >= 3 and xbus[1] == 0x22:
            state = "Gleisspannung AUS" if xbus[2] & 0x02 else "Gleisspannung EIN"
        if state and state != self.track_state:
            self.track_state = state
            self.on_track_power(state)
            self.redraw_feedback(set())
            log.log(logging.ERROR if state == "KURZSCHLUSS" else logging.INFO, state)
            if state == "Gleisspannung EIN" and self.trackplan_visible:
                self.root.after(200, self.query_accessory_states)

        if x_header == 0x61 and len(xbus) >= 2:
            if xbus[1] == 0x00:
                self.root.after(0, lambda: self.update_status_label("Gleis: AUS", "red"))
            elif xbus[1] == 0x01:
                self.root.after(0, lambda: self.update_status_label("Gleis: EIN", "green"))
            elif xbus[1] == 0x02:
                self.root.after(0, lambda: self.update_status_label("Programmiermodus...", "#1565c0"))
            elif xbus[1] == 0x08:
                self.root.after(0, lambda: self.update_status_label("KURZSCHLUSS!", "red"))
            elif xbus[1] in (0x12, 0x13):
                self.root.after(0, self.handle_cv_nack)

        elif x_header == 0x62 and len(xbus) >= 3 and xbus[1] == 0x22:
            track_off = (xbus[2] & 0x02) != 0
            text = "Gleis: AUS" if track_off else "Gleis: EIN"
            color = "red" if track_off else "green"
            self.root.after(0, lambda t=text, c=color: self.update_status_label(t, c))


        elif x_header == 0x64 and len(xbus) >= 5 and xbus[1] == 0x14:
            cv_idx = ((xbus[2] & 0x03) << 8) | xbus[3]
            cv_num = cv_idx + 1
            cv_val = xbus[4]
            self.root.after(0, lambda: self.handle_cv_result(cv_num, cv_val))

        elif x_header == 0x43 and len(xbus) >= 4:
            # LAN_X_TURNOUT_INFO: Rückmeldung einer Weichenstellung
            f_adr = (xbus[1] << 8) | xbus[2]
            dcc_addr = str(f_adr + 1)
            zz = xbus[3] & 0x03  # 1 = Ausgang 1 (Gerade), 2 = Ausgang 2 (Abzweig)
            if zz in (1, 2):
                raw_state = 0 if zz == 1 else 1
                self.root.after(0, lambda a=dcc_addr, s=raw_state: self.sync_turnout_from_feedback(a, s))

        elif x_header == 0xEF and len(xbus) >= 8:
            adr_msb = xbus[1] & 0x3F
            adr_lsb = xbus[2]
            loco_addr = (adr_msb << 8) | adr_lsb

            self.note_speed(loco_addr, max(0, (xbus[4] & 0x7F) - 1))
            if self.get_current_addr() != loco_addr:
                return

            speed_byte = xbus[4]
            direction = (speed_byte >> 7) & 0x01
            raw_speed = speed_byte & 0x7F
            speed = 0 if raw_speed in (0, 1) else raw_speed - 1

            db4 = xbus[5]
            db5 = xbus[6]
            db6 = xbus[7]
            db7 = xbus[8] if len(xbus) >= 9 else 0

            new_funcs = {0: bool(db4 & 0x10)}
            for i in range(4):
                new_funcs[1 + i] = bool(db4 & (1 << i))
            for i in range(8):
                new_funcs[5 + i] = bool(db5 & (1 << i))
            for i in range(8):
                new_funcs[13 + i] = bool(db6 & (1 << i))
            for i in range(8):
                new_funcs[21 + i] = bool(db7 & (1 << i))

            if len(xbus) >= 11:
                db8 = xbus[9]
                for i in range(8):
                    new_funcs[29 + i] = bool(db8 & (1 << i))
            if len(xbus) >= 12:
                db9 = xbus[10]
                for i in range(3):
                    new_funcs[37 + i] = bool(db9 & (1 << i))

            self.root.after(0, lambda: self.apply_loco_feedback(direction, speed, new_funcs))

    def apply_loco_feedback(self, direction: int, speed: int, new_funcs: dict):
        if self.protocol in TCP_CLIENTS:
            self.note_speed(self.get_current_addr(), speed)
        self.updating_from_feedback = True
        try:
            self.update_status_label("Verbunden (Aktiv)", "green")
            self.direction = direction
            self.update_direction_ui()
            self.speed_slider.set(speed)
            self.speed_label.config(text=f"Geschwindigkeit: {speed} / 126")

            for f_num, state in new_funcs.items():
                if f_num in self.func_states and self.func_states[f_num] != state:
                    self.func_states[f_num] = state
                    self.update_func_button_ui(f_num)
        finally:
            self.updating_from_feedback = False


    def on_close(self):
        self.running = False
        self.stop_heartbeat()
        self.save_track_plan()
        self.save_current_loco_config()
        self.save_config()
        self.send_z21_packet(0x0050, struct.pack("<I", 0x00000000), force=True)
        self.send_z21_packet(0x0030, b"", force=True)
        self.sock.close()
        self.root.destroy()
        log.info("Programm beendet")


if __name__ == "__main__":
    try:  # Windows: eigenes Symbol auch in der Taskleiste anzeigen
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Loksteuerung.V100")
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    app = Z21ControllerApp(root)
    root.mainloop()
