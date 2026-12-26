#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
uConsole ADS-B Radar
Repository: https://github.com/MajorFinding/uconsole-adsb-radar
Standalone PyQt6 ATC Radar app for ClockworkPi uConsole (CM5 Lite + Hacker Gadgets AIO v2).
Optimized for 1280x720 (5", 294 PPI, 1.0x scaling, thumb keyboard + optical trackball).
Runs without root/pip on Parrot Security OS 7.5 ("echo") and Debian 13 ("trixie").
APT dependencies only: python3-pyqt6, python3-requests
Features:
- Online ADS-B (Airplanes.live / ADSB.lol / ADSB.fi with auto-fallback), Local readsb/dump1090 JSON or Mode-S Beast TCP (30005), Demo mode
- Zero-Autostart Hacker Gadgets AIO v2 hooks (aiov2_ctl SDR/GPS + 2s enumeration wait, Polkit gpsd + direct NMEA fallback, on-demand readsb/dump1090)
- Optional OpenStreetMap radar map underlay with opacity slider (0-100%) and offline tile folder / .mbtiles support
- Aircraft Details popup (Planespotters.net public photo API + hexdb.io) with top-left X close button
- 4-Section Browser Settings UI (http://localhost:8088): General, Custom Airport & Runway (with Search), Data Sources, Location (with interactive OSM map)
- English (default) & German localization
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import requests
except ImportError:
    requests = None

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "uConsole ADS-B Radar"
CONFIG_DIR = Path.home() / ".config" / "uconsole-adsb-radar"
CONFIG_PATH = CONFIG_DIR / "config.json"
CACHE_DIR = Path.home() / ".cache" / "uconsole-adsb-radar"
DEFAULT_TILE_DIR = Path.home() / ".local" / "share" / "uconsole-adsb-radar" / "tiles"

NM_TO_KM = 1.852
FT_TO_M = 0.3048
KT_TO_KMH = 1.852
FPM_TO_MS = 0.00508
AIRPORT_RANGE_NM = round(4.0 / NM_TO_KM, 4)  # 2.1598 NM = exact 4 km (rings 1 / 2 / 3 / 4 km)
RANGE_STEPS = [AIRPORT_RANGE_NM, 10.0, 25.0, 50.0, 100.0, 200.0]
LABEL_MODES = ["full", "callsign", "trails", "minimal"]
DATA_MODES = ["online", "local", "demo"]
ONLINE_SOURCES = ["airplanes.live", "adsb.lol", "adsb.fi"]
MAP_STYLES = ["dark-atc", "osm", "no-tint"]
LOCATION_SOURCES = ["manual", "gps", "airport", "place"]
FONT_OFFSETS = [0, 1, 2, 3, 4]

ONLINE_ENDPOINTS_MAP: Dict[str, Tuple[str, str]] = {
    "airplanes.live": ("AIRPLANES.LIVE", "https://api.airplanes.live/v2/point/{lat:.4f}/{lon:.4f}/{dist}"),
    "adsb.lol": ("ADSB.LOL", "https://api.adsb.lol/v2/lat/{lat:.4f}/lon/{lon:.4f}/dist/{dist}"),
    "adsb.fi": ("ADSB.FI", "https://opendata.adsb.fi/api/v2/lat/{lat:.4f}/lon/{lon:.4f}/dist/{dist}"),
}
ONLINE_ENDPOINTS = [ONLINE_ENDPOINTS_MAP[k] for k in ONLINE_SOURCES]


def open_url_in_browser(url: str) -> None:
    """Opens URL reliably on uConsole (prefers Firefox / Firefox ESR / xdg-open cleanly detached)."""
    for candidate in ("firefox", "firefox-esr", "xdg-open", "chromium", "chromium-browser"):
        binary = shutil.which(candidate)
        if binary:
            try:
                subprocess.Popen(
                    [binary, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except Exception:
                pass
    try:
        webbrowser.open(url)
    except Exception:
        pass



def default_airports() -> List[Dict[str, Any]]:
    raw = [
        ("EDDF", "FRA", "Frankfurt am Main", 50.0379, 8.5622, [(69.0, 2.16), (179.0, 2.16)]),
        ("LOWW", "VIE", "Wien-Schwechat", 48.1103, 16.5697, [(113.0, 1.89), (162.0, 1.94)]),
        ("LSZH", "ZRH", "Zurich-Kloten", 47.4647, 8.5492, [(136.0, 1.78), (155.0, 2.00)]),
        ("EDDM", "MUC", "Munich", 48.3538, 11.7861, [(81.0, 2.16)]),
        ("EDDH", "HAM", "Hamburg", 53.6304, 9.9882, [(49.0, 1.75), (150.0, 1.98)]),
        ("EGLL", "LHR", "London Heathrow", 51.4700, -0.4543, [(90.0, 2.10)]),
        ("KJFK", "JFK", "New York JFK", 40.6413, -73.7781, [(44.0, 1.99), (134.0, 2.40)]),
        ("EDDK", "CGN", "Cologne/Bonn", 50.8659, 7.1427, [(138.0, 2.06)]),
        ("EDDL", "DUS", "Dusseldorf", 51.2895, 6.7668, [(52.0, 1.62)]),
        ("EDDS", "STR", "Stuttgart", 48.6899, 9.2219, [(72.0, 1.81)]),
        ("EDDN", "NUE", "Nuremberg", 49.4987, 11.0669, [(98.0, 1.46)]),
        ("EDDB", "BER", "Berlin BER", 52.3667, 13.5033, [(68.0, 1.94)]),
        ("ELLX", "LUX", "Luxembourg", 49.6233, 6.2044, [(59.0, 2.16)]),
        ("LFSB", "BSL", "Basel", 47.5900, 7.5299, [(154.0, 2.10)]),
        ("LOWS", "SZG", "Salzburg", 47.7933, 13.0043, [(155.0, 1.48)]),
        ("LOWL", "LNZ", "Linz", 48.2332, 14.1875, [(82.0, 1.62)]),
        ("LOWG", "GRZ", "Graz", 46.9911, 15.4396, [(168.0, 1.62)]),
        ("LZIB", "BTS", "Bratislava", 48.1702, 17.2127, [(130.0, 1.72)]),
        ("LKPR", "PRG", "Prague", 50.1008, 14.2600, [(62.0, 2.00)]),
        ("EGKK", "LGW", "London Gatwick", 51.1537, -0.1821, [(80.0, 1.79)]),
        ("KEWR", "EWR", "Newark", 40.6895, -74.1745, [(39.0, 1.65)]),
    ]
    return [
        {
            "iata": iata,
            "icao": icao,
            "name": name,
            "lat": lat,
            "lon": lon,
            "runways": [{"heading_deg": h, "length_nm": l} for h, l in rwys],
        }
        for icao, iata, name, lat, lon, rwys in raw
    ]


# Simplified coastlines and country outlines (lat, lon)
MAP_POLYLINES = [
    [
        (54.83, 8.31), (54.10, 8.85), (53.88, 8.70), (53.55, 8.15), (53.68, 7.20),
        (53.23, 7.21), (52.26, 7.05), (51.85, 6.15), (51.10, 5.95), (50.76, 6.02),
        (50.13, 6.14), (49.47, 6.37), (48.97, 8.23), (47.59, 7.59), (47.69, 8.63),
        (47.55, 9.69), (47.40, 10.28), (47.55, 11.45), (47.62, 12.97), (48.57, 13.84),
        (49.35, 12.69), (50.32, 12.10), (50.87, 14.82), (51.90, 14.72), (52.95, 14.12),
        (53.92, 14.23), (54.44, 13.60), (54.18, 12.08), (53.98, 10.90), (54.83, 9.45),
        (54.83, 8.31),
    ],
    [
        (47.55, 9.69), (47.27, 9.53), (46.87, 10.47), (46.65, 12.24), (46.52, 13.71),
        (46.65, 15.10), (46.87, 16.11), (47.70, 16.60), (48.01, 17.16), (48.62, 16.94),
        (49.02, 15.02), (48.57, 13.84), (47.62, 12.97), (47.55, 11.45), (47.40, 10.28),
        (47.55, 9.69),
    ],
    [
        (47.59, 7.59), (47.12, 6.86), (46.20, 5.96), (45.92, 7.05), (45.82, 9.02),
        (46.50, 10.45), (46.87, 10.47), (47.27, 9.53), (47.55, 9.69), (47.69, 8.63),
        (47.59, 7.59),
    ],
    [
        (53.23, 7.21), (53.45, 6.20), (52.96, 4.74), (52.10, 4.25), (51.45, 3.55),
        (51.09, 2.55), (50.70, 2.90), (50.13, 6.14),
    ],
    [
        (50.10, -5.50), (50.36, -4.14), (50.62, -2.45), (50.80, -1.10), (51.13, 1.32),
        (51.48, 0.85), (52.08, 1.62), (52.95, 1.10), (52.85, 0.30), (53.60, 0.15),
        (54.50, -0.60), (55.70, -1.90),
    ],
    [
        (38.90, -74.90), (39.40, -74.40), (40.48, -74.00), (40.70, -74.02),
        (40.58, -73.85), (40.60, -73.50), (40.82, -72.60), (41.07, -71.86),
        (41.00, -72.30), (40.92, -73.10), (40.80, -73.80), (41.25, -72.90),
    ],
]

THEMES: Dict[str, Dict[str, str]] = {
    "atc-green": {
        "name": "ATC Green",
        "short": "GRN",
        "bg_canvas": "#040905",
        "bg_scope": "#061008",
        "bg_panel": "#08120A",
        "bg_panel_alt": "#0D1C10",
        "bg_selected": "#13311B",
        "border": "#193B22",
        "border_strong": "#276437",
        "ring": "#1F522D",
        "ring_major": "#2F7D45",
        "coastline": "#225732",
        "airport": "#7AD896",
        "text_primary": "#D7FCE0",
        "text_secondary": "#7CE39B",
        "text_muted": "#4A8E5E",
        "accent": "#4ADE80",
        "alt_low": "#FACC15",
        "alt_mid": "#4ADE80",
        "alt_high": "#38BDF8",
        "alert": "#F87171",
    },
    "amber": {
        "name": "Amber CRT",
        "short": "AMBER",
        "bg_canvas": "#0A0703",
        "bg_scope": "#110C05",
        "bg_panel": "#120D06",
        "bg_panel_alt": "#1D150A",
        "bg_selected": "#32220C",
        "border": "#3C2A10",
        "border_strong": "#694918",
        "ring": "#4C3412",
        "ring_major": "#8A5E1B",
        "coastline": "#5A3D15",
        "airport": "#E3B842",
        "text_primary": "#FEF0C7",
        "text_secondary": "#FBBF24",
        "text_muted": "#996D24",
        "accent": "#F59E0B",
        "alt_low": "#FB923C",
        "alt_mid": "#FBBF24",
        "alt_high": "#FEF08A",
        "alert": "#F87171",
    },
    "night-dark": {
        "name": "Night-Dark",
        "short": "NIGHT",
        "bg_canvas": "#060A11",
        "bg_scope": "#080E18",
        "bg_panel": "#0A111D",
        "bg_panel_alt": "#101B2D",
        "bg_selected": "#162B45",
        "border": "#1B2D45",
        "border_strong": "#2D4C73",
        "ring": "#1A3754",
        "ring_major": "#2C5E8A",
        "coastline": "#2E435A",
        "airport": "#93C5FD",
        "text_primary": "#E6F1FF",
        "text_secondary": "#8DC8F5",
        "text_muted": "#5B7A9E",
        "accent": "#38BDF8",
        "alt_low": "#FBBF24",
        "alt_mid": "#34D399",
        "alt_high": "#60A5FA",
        "alert": "#F87171",
    },
}
THEME_ORDER = ["atc-green", "amber", "night-dark"]

UI_STRINGS: Dict[str, Dict[str, Any]] = {
    "en": {
        "alt_band": "ALT BAND",
        "mode_online": "ONLINE",
        "mode_local": "LOCAL",
        "mode_demo": "DEMO",
        "sdr_on": "SDR: ON",
        "sdr_off": "SDR: OFF",
        "col_alt": "ALT",
        "lbl_full": "FULL",
        "lbl_call": "CALL",
        "lbl_trails": "TRL",
        "lbl_min": "MIN",
        "no_target": "No target in range",
        "emg_sqk": "EMERGENCY SQK ",
        "det_alt": "ALTITUDE",
        "det_spd": "SPEED",
        "det_hdg": "HEADING",
        "det_vr": "VERT RATE",
        "det_dist": "DISTANCE",
        "det_brg": "BEARING",
        "det_pos": "POSITION / SOURCE",
        "btn_details": "Details",
        "det_loading": "Loading photo & aircraft details from Planespotters.net...",
        "det_no_photo": "No Planespotters.net photo available for this ICAO hex (or offline).",
        "det_open_ps": "Open Planespotters.net",
        "keys": "± Rng · ↑↓ Sel · S Sort · M Mode · T Theme · L Lbl · U Unit\nB Map · W WX · Enter Details · C Cfg · F Full",
        "gps_query": "Querying uConsole AIO v2 GPS (gpsd / UART NMEA)...",
        "cfg_title": "Station, Map, Airports & Receiver Settings",
        "wx_loading": "Fetching airport METAR...",
        "wx_unavailable": "Airport METAR unavailable",
    },
    "de": {
        "alt_band": "HÖHENBAND",
        "mode_online": "ONLINE",
        "mode_local": "LOKAL",
        "mode_demo": "DEMO",
        "sdr_on": "SDR: EIN",
        "sdr_off": "SDR: AUS",
        "col_alt": "HÖHE",
        "lbl_full": "VOLL",
        "lbl_call": "CALL",
        "lbl_trails": "SPUR",
        "lbl_min": "MIN",
        "no_target": "Kein Ziel im Radius",
        "emg_sqk": "NOTFALL SQK ",
        "det_alt": "HÖHE",
        "det_spd": "GESCHW.",
        "det_hdg": "KURS",
        "det_vr": "VERTIKAL",
        "det_dist": "DISTANZ",
        "det_brg": "PEILUNG",
        "det_pos": "POSITION / QUELLE",
        "btn_details": "Details",
        "det_loading": "Lade Foto & Flugzeugdaten von Planespotters.net...",
        "det_no_photo": "Kein Planespotters.net-Foto für diesen ICAO-Hex verfügbar (oder offline).",
        "det_open_ps": "Auf Planespotters.net öffnen",
        "keys": "± Rng · ↑↓ Wahl · S Sort · M Mod · T Theme · L Lbl · U Unit\nB Karte · W WX · Enter Details · C Cfg · F Full",
        "gps_query": "Frage uConsole AIO v2 GPS (gpsd / UART NMEA) ab...",
        "cfg_title": "Standort, Karte, Flughäfen & Empfänger",
        "wx_loading": "Lade Flughafen-METAR...",
        "wx_unavailable": "Flughafen-METAR nicht erreichbar",
    },
}


@dataclass
class Aircraft:
    icao: str
    callsign: str = ""
    registration: str = ""
    aircraft_type: str = ""
    lat: float = 0.0
    lon: float = 0.0
    alt_ft: int = 0
    speed_kt: float = 0.0
    heading_deg: float = 0.0
    vertical_rate_fpm: int = 0
    squawk: str = ""
    distance_nm: float = 0.0
    bearing_deg: float = 0.0
    last_seen: float = field(default_factory=time.time)
    source: str = "ONLINE"
    rssi_db: Optional[float] = None
    category: str = ""
    trail: List[Tuple[float, float]] = field(default_factory=list)


def compute_distance_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> Tuple[float, float]:
    r_nm = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    dist = r_nm * c
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    brg = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return dist, brg


def latlon_to_local_nm(c_lat: float, c_lon: float, lat: float, lon: float) -> Tuple[float, float]:
    north_nm = (lat - c_lat) * 60.0
    east_nm = (lon - c_lon) * 60.0 * math.cos(math.radians(c_lat))
    return east_nm, north_nm


def offset_latlon(lat: float, lon: float, dist_nm: float, bearing_deg: float) -> Tuple[float, float]:
    rad = math.radians(bearing_deg)
    d_north = dist_nm * math.cos(rad)
    d_east = dist_nm * math.sin(rad)
    n_lat = lat + d_north / 60.0
    cos_lat = max(0.1, math.cos(math.radians(lat)))
    n_lon = lon + d_east / (60.0 * cos_lat)
    return n_lat, n_lon


def format_coord(val: float, pos: str, neg: str) -> str:
    return f"{abs(val):.3f}°{pos if val >= 0 else neg}"


def default_config() -> Dict[str, Any]:
    return {
        "language": "en",
        "center_lat": 50.0379,
        "center_lon": 8.5622,
        "center_label": "EDDF",
        "location_source": "manual",
        "mode": "online",
        "online_source": "airplanes.live",
        "online_auto_fallback": True,
        "range_nm": 50.0,
        "startup_range_nm": 50.0,
        "custom_rings_enabled": False,
        "custom_rings": [1.0, 2.0, 3.0, 4.0],
        "theme": "atc-green",
        "label_mode": "full",
        "units": "aviation",
        "font_size_offset": 3,
        "poll_interval_sec": 6,
        "local_feed_type": "beast",
        "local_json_url": "http://127.0.0.1:8080/data/aircraft.json",
        "local_beast_host": "127.0.0.1",
        "local_beast_port": 30005,
        "local_auto_launch_decoder": True,
        "aiov2_sdr_control": True,
        "aiov2_gps_control": True,
        "show_airports": True,
        "show_coastlines": True,
        "show_sweep": True,
        "show_weather": True,
        "weather_icao": "",
        "show_map_underlay": False,
        "map_opacity": 45,
        "map_style": "dark-atc",
        "map_tile_dir": str(DEFAULT_TILE_DIR),
        "exclude_type_gnd": False,
        "exclude_type_twr": False,
        "exclude_type_custom1_enabled": False,
        "exclude_type_custom1": "",
        "exclude_type_custom2_enabled": False,
        "exclude_type_custom2": "",
        "fullscreen": False,
        "web_ui_enabled": True,
        "web_ui_host": "127.0.0.1",
        "web_ui_port": 8088,
        "airports": default_airports(),
    }


def _lookup_known_iata(icao: str) -> str:
    code = icao.strip().upper()
    if not code:
        return ""
    for a in default_airports():
        if a["icao"] == code and a.get("iata"):
            return str(a["iata"])
    cat = globals().get("BUILTIN_AIRPORT_CATALOG") or []
    for row in cat:
        if row[0] == code and row[1]:
            return str(row[1])
    return ""


def format_airport_display_code(label_or_icao: str, airports: Optional[List[Dict[str, Any]]] = None) -> str:
    raw = str(label_or_icao or "").strip()
    if not raw or "/" in raw:
        return raw
    upper = raw.upper()
    if airports:
        for a in airports:
            if str(a.get("icao") or "").strip().upper() == upper:
                iata = str(a.get("iata") or "").strip().upper()
                if iata:
                    return f"{iata}/{upper}"
    known = _lookup_known_iata(upper)
    return f"{known}/{upper}" if known else raw


def sanitize_airports(raw_list: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_list, list):
        return default_airports()
    cleaned: List[Dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        icao = str(item.get("icao", "")).strip().upper()[:6]
        if not icao:
            continue
        iata_raw = re.sub(r"[^A-Z0-9]", "", str(item.get("iata", "")).strip().upper())[:4]
        iata = iata_raw or _lookup_known_iata(icao)
        try:
            lat = float(item.get("lat"))
            lon = float(item.get("lon"))
        except (TypeError, ValueError):
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        rwys: List[Dict[str, float]] = []
        raw_rwys = item.get("runways")
        if isinstance(raw_rwys, list):
            for r in raw_rwys:
                if isinstance(r, dict):
                    try:
                        hdg = float(r.get("heading_deg", 90.0)) % 360.0
                        ln = max(0.4, min(4.0, float(r.get("length_nm", 1.8))))
                        rwys.append({"heading_deg": hdg, "length_nm": ln})
                    except (TypeError, ValueError):
                        pass
        if not rwys:
            rwys = [{"heading_deg": 90.0, "length_nm": 1.8}]
        cleaned.append(
            {
                "iata": iata,
                "icao": icao,
                "name": str(item.get("name") or icao).strip()[:40],
                "lat": lat,
                "lon": lon,
                "runways": rwys,
            }
        )
    return cleaned


def match_range_step(raw: Any, fallback: float = 50.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return fallback
    for step in RANGE_STEPS:
        if abs(val - step) < 0.06:
            return float(step)
    return fallback


def sanitize_custom_rings(raw: Any) -> List[float]:
    default_vals = [1.0, 2.0, 3.0, 4.0]
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return default_vals
    parsed: List[float] = []
    for i, item in enumerate(raw):
        try:
            v = float(item)
        except (TypeError, ValueError):
            v = default_vals[i]
        parsed.append(round(max(0.2, min(400.0, v)), 2))
    parsed.sort()
    for i in range(1, 4):
        if parsed[i] <= parsed[i - 1]:
            parsed[i] = round(min(400.0, parsed[i - 1] + 0.2), 2)
    return parsed


def effective_range_nm(cfg: Dict[str, Any]) -> float:
    if bool(cfg.get("custom_rings_enabled", False)):
        rings = sanitize_custom_rings(cfg.get("custom_rings"))
        outer = rings[3]
        return max(0.2, outer / NM_TO_KM if cfg.get("units") == "metric" else outer)
    try:
        return max(0.2, float(cfg.get("range_nm", 50.0)))
    except (TypeError, ValueError):
        return 50.0


def format_distance_short(val: float, suffix: str) -> str:
    if abs(val - round(val)) < 0.05:
        return f"{int(round(val))}{suffix}"
    return f"{val:.1f}{suffix}"


def load_config() -> Dict[str, Any]:
    cfg = default_config()
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    if cfg.get("language") not in ("en", "de"):
        cfg["language"] = "en"
    if cfg.get("units") not in ("aviation", "metric"):
        cfg["units"] = "aviation"
    if cfg.get("online_source") not in ONLINE_SOURCES:
        cfg["online_source"] = "airplanes.live"
    if cfg.get("map_style") not in MAP_STYLES:
        cfg["map_style"] = "dark-atc"
    if cfg.get("location_source") not in LOCATION_SOURCES:
        cfg["location_source"] = "manual"
    try:
        fo = int(cfg.get("font_size_offset", 3))
    except (TypeError, ValueError):
        fo = 3
    cfg["font_size_offset"] = max(0, min(4, fo))
    try:
        op = int(cfg.get("map_opacity", 45))
    except (TypeError, ValueError):
        op = 45
    cfg["map_opacity"] = max(0, min(100, op))
    cfg["startup_range_nm"] = match_range_step(cfg.get("startup_range_nm", cfg.get("range_nm", 50.0)), 50.0)
    cfg["range_nm"] = cfg["startup_range_nm"]
    cfg["custom_rings_enabled"] = bool(cfg.get("custom_rings_enabled", False))
    cfg["custom_rings"] = sanitize_custom_rings(cfg.get("custom_rings"))
    cfg["show_weather"] = bool(cfg.get("show_weather", True))
    cfg["show_map_underlay"] = bool(cfg.get("show_map_underlay", False))
    cfg["online_auto_fallback"] = bool(cfg.get("online_auto_fallback", True))
    cfg["local_auto_launch_decoder"] = bool(cfg.get("local_auto_launch_decoder", True))
    cfg["aiov2_gps_control"] = bool(cfg.get("aiov2_gps_control", True))
    cfg["map_tile_dir"] = str(cfg.get("map_tile_dir") or DEFAULT_TILE_DIR).strip()
    cfg["weather_icao"] = re.sub(r"[^A-Z0-9]", "", str(cfg.get("weather_icao", "")).upper())[:4]
    cfg["exclude_type_gnd"] = bool(cfg.get("exclude_type_gnd", False))
    cfg["exclude_type_twr"] = bool(cfg.get("exclude_type_twr", False))
    cfg["exclude_type_custom1_enabled"] = bool(cfg.get("exclude_type_custom1_enabled", False))
    cfg["exclude_type_custom1"] = re.sub(r"[^A-Z0-9]", "", str(cfg.get("exclude_type_custom1", "")).upper())[:8]
    cfg["exclude_type_custom2_enabled"] = bool(cfg.get("exclude_type_custom2_enabled", False))
    cfg["exclude_type_custom2"] = re.sub(r"[^A-Z0-9]", "", str(cfg.get("exclude_type_custom2", "")).upper())[:8]
    cfg["airports"] = sanitize_airports(cfg.get("airports"))
    return cfg


def is_aircraft_excluded(ac: Aircraft, cfg: Dict[str, Any]) -> bool:
    ac_type = (ac.aircraft_type or "").strip().upper()
    cat = (ac.category or "").strip().upper()
    if bool(cfg.get("exclude_type_gnd", False)) and (ac_type == "GND" or cat in ("C1", "C2")):
        return True
    if bool(cfg.get("exclude_type_twr", False)) and (ac_type == "TWR" or cat == "C3"):
        return True
    if bool(cfg.get("exclude_type_custom1_enabled", False)):
        c1 = re.sub(r"[^A-Z0-9]", "", str(cfg.get("exclude_type_custom1", "")).upper())[:8]
        if c1 and ac_type == c1:
            return True
    if bool(cfg.get("exclude_type_custom2_enabled", False)):
        c2 = re.sub(r"[^A-Z0-9]", "", str(cfg.get("exclude_type_custom2", "")).upper())[:8]
        if c2 and ac_type == c2:
            return True
    return False


def save_config(cfg: Dict[str, Any]) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with CONFIG_PATH.open("w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
    except Exception:
        pass


# --- Built-in Offline Airport Search Catalog + Optional On-Demand OurAirports Cache ---

BUILTIN_AIRPORT_CATALOG: List[Tuple[str, str, str, str, str, float, float, List[Tuple[float, float]]]] = [
    ("LOWW", "VIE", "Vienna International (Wien-Schwechat)", "Vienna Wien", "AT", 48.1103, 16.5697, [(113.0, 1.89), (162.0, 1.94)]),
    ("LOWS", "SZG", "Salzburg W. A. Mozart", "Salzburg", "AT", 47.7933, 13.0043, [(155.0, 1.48)]),
    ("LOWI", "INN", "Innsbruck Kranebitten", "Innsbruck", "AT", 47.2602, 11.3440, [(78.0, 1.08)]),
    ("LOWG", "GRZ", "Graz Thalerhof", "Graz", "AT", 46.9911, 15.4396, [(168.0, 1.62)]),
    ("LOWL", "LNZ", "Linz Blue Danube", "Linz", "AT", 48.2332, 14.1875, [(82.0, 1.62)]),
    ("LOWK", "KLU", "Klagenfurt", "Klagenfurt", "AT", 46.6425, 14.3377, [(104.0, 1.47)]),
    ("EDDF", "FRA", "Frankfurt am Main", "Frankfurt", "DE", 50.0379, 8.5622, [(69.0, 2.16), (179.0, 2.16)]),
    ("EDDM", "MUC", "Munich Franz Josef Strauss", "Munich München", "DE", 48.3538, 11.7861, [(81.0, 2.16)]),
    ("EDDB", "BER", "Berlin Brandenburg", "Berlin", "DE", 52.3667, 13.5033, [(68.0, 1.94)]),
    ("EDDH", "HAM", "Hamburg", "Hamburg", "DE", 53.6304, 9.9882, [(49.0, 1.75), (150.0, 1.98)]),
    ("EDDL", "DUS", "Dusseldorf", "Dusseldorf Düsseldorf", "DE", 51.2895, 6.7668, [(52.0, 1.62)]),
    ("EDDK", "CGN", "Cologne/Bonn", "Cologne Köln Bonn", "DE", 50.8659, 7.1427, [(138.0, 2.06), (60.0, 1.33)]),
    ("EDDS", "STR", "Stuttgart", "Stuttgart", "DE", 48.6899, 9.2219, [(72.0, 1.81)]),
    ("EDDN", "NUE", "Nuremberg", "Nuremberg Nürnberg", "DE", 49.4987, 11.0669, [(98.0, 1.46)]),
    ("EDDV", "HAJ", "Hannover", "Hannover Hanover", "DE", 52.4611, 9.6850, [(92.0, 2.05)]),
    ("EDDP", "LEJ", "Leipzig/Halle", "Leipzig Halle", "DE", 51.4239, 12.2364, [(82.0, 1.94)]),
    ("EDDW", "BRE", "Bremen", "Bremen", "DE", 53.0475, 8.7867, [(91.0, 1.10)]),
    ("EDDC", "DRS", "Dresden", "Dresden", "DE", 51.1328, 13.7672, [(38.0, 1.54)]),
    ("EDLW", "DTM", "Dortmund", "Dortmund", "DE", 51.5183, 7.6122, [(61.0, 1.08)]),
    ("EDJA", "FMM", "Memmingen Allgau", "Memmingen", "DE", 47.9888, 10.2395, [(61.0, 1.42)]),
    ("LSZH", "ZRH", "Zurich Kloten", "Zurich Zürich", "CH", 47.4647, 8.5492, [(136.0, 1.78), (155.0, 2.00)]),
    ("LSGG", "GVA", "Geneva Cointrin", "Geneva Genf", "CH", 46.2381, 6.1090, [(44.0, 2.11)]),
    ("LFSB", "BSL", "EuroAirport Basel Mulhouse", "Basel Mulhouse", "CH", 47.5900, 7.5299, [(154.0, 2.10)]),
    ("LSZB", "BRN", "Bern Belp", "Bern", "CH", 46.9141, 7.4972, [(140.0, 0.93)]),
    ("LZIB", "BTS", "Bratislava M. R. Stefanik", "Bratislava", "SK", 48.1702, 17.2127, [(130.0, 1.72), (40.0, 1.57)]),
    ("LKPR", "PRG", "Prague Vaclav Havel", "Prague Prag", "CZ", 50.1008, 14.2600, [(62.0, 2.00), (124.0, 1.75)]),
    ("LHBP", "BUD", "Budapest Ferenc Liszt", "Budapest", "HU", 47.4369, 19.2556, [(133.0, 2.00)]),
    ("LJLJ", "LJU", "Ljubljana Joze Pucnik", "Ljubljana", "SI", 46.2237, 14.4576, [(126.0, 1.78)]),
    ("LDZA", "ZAG", "Zagreb Franjo Tudman", "Zagreb", "HR", 45.7429, 16.0688, [(46.0, 1.76)]),
    ("EPWA", "WAW", "Warsaw Chopin", "Warsaw Warschau", "PL", 52.1657, 20.9671, [(146.0, 2.05), (108.0, 1.51)]),
    ("EPKK", "KRK", "Krakow John Paul II", "Krakow Krakau", "PL", 50.0777, 19.7848, [(73.0, 1.38)]),
    ("ELLX", "LUX", "Luxembourg Findel", "Luxembourg", "LU", 49.6233, 6.2044, [(59.0, 2.16)]),
    ("EHAM", "AMS", "Amsterdam Schiphol", "Amsterdam", "NL", 52.3086, 4.7639, [(183.0, 2.05), (87.0, 1.86)]),
    ("EBBR", "BRU", "Brussels Zaventem", "Brussels Brüssel", "BE", 50.9014, 4.4844, [(65.0, 1.96), (16.0, 1.61)]),
    ("LFPG", "CDG", "Paris Charles de Gaulle", "Paris", "FR", 49.0097, 2.5479, [(85.0, 2.27)]),
    ("LFPO", "ORY", "Paris Orly", "Paris", "FR", 48.7233, 2.3794, [(61.0, 1.97)]),
    ("LFMN", "NCE", "Nice Cote d'Azur", "Nice Nizza", "FR", 43.6584, 7.2159, [(42.0, 1.60)]),
    ("LFLL", "LYS", "Lyon Saint-Exupery", "Lyon", "FR", 45.7256, 5.0811, [(176.0, 2.16)]),
    ("EGLL", "LHR", "London Heathrow", "London", "GB", 51.4700, -0.4543, [(90.0, 2.10)]),
    ("EGKK", "LGW", "London Gatwick", "London", "GB", 51.1537, -0.1821, [(80.0, 1.79)]),
    ("EGSS", "STN", "London Stansted", "London", "GB", 51.8850, 0.2350, [(43.0, 1.65)]),
    ("EGCC", "MAN", "Manchester", "Manchester", "GB", 53.3537, -2.2750, [(52.0, 1.65)]),
    ("EGPH", "EDI", "Edinburgh", "Edinburgh", "GB", 55.9500, -3.3725, [(61.0, 1.38)]),
    ("EIDW", "DUB", "Dublin", "Dublin", "IE", 53.4213, -6.2701, [(97.0, 1.78)]),
    ("LIRF", "FCO", "Rome Fiumicino", "Rome Rom", "IT", 41.8003, 12.2389, [(162.0, 2.11), (67.0, 1.78)]),
    ("LIMC", "MXP", "Milan Malpensa", "Milan Mailand", "IT", 45.6306, 8.7281, [(168.0, 2.12)]),
    ("LIPZ", "VCE", "Venice Marco Polo", "Venice Venedig", "IT", 45.5053, 12.3519, [(42.0, 1.78)]),
    ("LIPE", "BLQ", "Bologna Guglielmo Marconi", "Bologna", "IT", 44.5354, 11.2887, [(119.0, 1.51)]),
    ("LEMD", "MAD", "Madrid Barajas", "Madrid", "ES", 40.4719, -3.5626, [(142.0, 2.21), (180.0, 2.35)]),
    ("LEBL", "BCN", "Barcelona El Prat", "Barcelona", "ES", 41.2974, 2.0833, [(65.0, 1.81)]),
    ("LEPA", "PMI", "Palma de Mallorca", "Palma Mallorca", "ES", 39.5517, 2.7388, [(58.0, 1.76)]),
    ("LPPT", "LIS", "Lisbon Humberto Delgado", "Lisbon Lissabon", "PT", 38.7813, -9.1359, [(24.0, 2.05)]),
    ("EKCH", "CPH", "Copenhagen Kastrup", "Copenhagen Kopenhagen", "DK", 55.6180, 12.6560, [(40.0, 1.94), (120.0, 1.51)]),
    ("ESSA", "ARN", "Stockholm Arlanda", "Stockholm", "SE", 59.6519, 17.9186, [(9.0, 1.78), (78.0, 1.35)]),
    ("ENGM", "OSL", "Oslo Gardermoen", "Oslo", "NO", 60.1939, 11.1004, [(14.0, 1.94)]),
    ("EFHK", "HEL", "Helsinki Vantaa", "Helsinki", "FI", 60.3172, 24.9633, [(41.0, 1.86), (149.0, 1.57)]),
    ("LGAV", "ATH", "Athens Eleftherios Venizelos", "Athens Athen", "GR", 37.9364, 23.9445, [(36.0, 2.16)]),
    ("LTFM", "IST", "Istanbul Airport", "Istanbul", "TR", 41.2753, 28.7519, [(172.0, 2.21)]),
    ("OMDB", "DXB", "Dubai International", "Dubai", "AE", 25.2532, 55.3657, [(120.0, 2.40)]),
    ("KJFK", "JFK", "New York John F. Kennedy", "New York", "US", 40.6413, -73.7781, [(44.0, 1.99), (134.0, 2.40)]),
    ("KEWR", "EWR", "Newark Liberty", "Newark New York", "US", 40.6895, -74.1745, [(39.0, 1.65)]),
    ("KLAX", "LAX", "Los Angeles International", "Los Angeles", "US", 33.9416, -118.4085, [(83.0, 2.10)]),
    ("KORD", "ORD", "Chicago O'Hare", "Chicago", "US", 41.9742, -87.9073, [(90.0, 2.16), (140.0, 1.78)]),
    ("KSFO", "SFO", "San Francisco International", "San Francisco", "US", 37.6213, -122.3790, [(118.0, 1.95), (28.0, 1.41)]),
    ("KATL", "ATL", "Atlanta Hartsfield-Jackson", "Atlanta", "US", 33.6407, -84.4277, [(90.0, 2.02)]),
    ("CYYZ", "YYZ", "Toronto Pearson", "Toronto", "CA", 43.6777, -79.6248, [(55.0, 1.83), (145.0, 1.50)]),
    ("RJTT", "HND", "Tokyo Haneda", "Tokyo", "JP", 35.5494, 139.7798, [(157.0, 1.62), (40.0, 1.35)]),
    ("WSSS", "SIN", "Singapore Changi", "Singapore", "SG", 1.3644, 103.9915, [(23.0, 2.16)]),
    ("YSSY", "SYD", "Sydney Kingsford Smith", "Sydney", "AU", -33.9461, 151.1772, [(168.0, 2.14), (72.0, 1.37)]),
]

_OURAIRPORTS_CACHE_PATH = CACHE_DIR / "ourairports_cache.json"
_OURAIRPORTS_MEM: Optional[List[Dict[str, Any]]] = None


def _get_airport_catalog() -> List[Dict[str, Any]]:
    global _OURAIRPORTS_MEM
    if _OURAIRPORTS_MEM is not None:
        return _OURAIRPORTS_MEM
    if _OURAIRPORTS_CACHE_PATH.exists():
        try:
            with _OURAIRPORTS_CACHE_PATH.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, list) and data:
                _OURAIRPORTS_MEM = data
                return _OURAIRPORTS_MEM
        except Exception:
            pass
    return [
        {
            "icao": icao,
            "iata": iata,
            "name": name,
            "city": city,
            "country": country,
            "lat": lat,
            "lon": lon,
            "runways": [{"heading_deg": h, "length_nm": l} for h, l in rwys],
        }
        for icao, iata, name, city, country, lat, lon, rwys in BUILTIN_AIRPORT_CATALOG
    ]


def search_airports_catalog(query: str, limit: int = 25) -> List[Dict[str, Any]]:
    q = query.strip().lower()
    catalog = _get_airport_catalog()
    if not q:
        return catalog[:limit]
    tokens = [tok for tok in q.split() if tok]
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for a in catalog:
        icao = str(a.get("icao", "")).lower()
        iata = str(a.get("iata", "")).lower()
        name = str(a.get("name", "")).lower()
        city = str(a.get("city", "")).lower()
        country = str(a.get("country", "")).lower()
        hay = f"{icao} {iata} {name} {city} {country}"
        if not all(tok in hay for tok in tokens):
            continue
        score = 50
        if icao == q or iata == q:
            score = 0
        elif icao.startswith(q) or iata.startswith(q):
            score = 5
        elif city.startswith(q):
            score = 10
        elif name.startswith(q):
            score = 15
        scored.append((score, a))
    scored.sort(key=lambda pair: (pair[0], pair[1].get("icao", "")))
    return [item for _, item in scored[:limit]]


def download_ourairports_db() -> Tuple[bool, str, int]:
    """Downloads public OurAirports airports.csv + runways.csv into ~/.cache/uconsole-adsb-radar/."""
    global _OURAIRPORTS_MEM
    try:
        ap_csv = fetch_text_url(
            "https://davidmegginson.github.io/ourairports-data/airports.csv", timeout=20.0
        )
        rw_csv = fetch_text_url(
            "https://davidmegginson.github.io/ourairports-data/runways.csv", timeout=20.0
        )
        runways_by_ident: Dict[str, List[Dict[str, float]]] = {}
        for row in csv.DictReader(io.StringIO(rw_csv)):
            ident = (row.get("airport_ident") or "").strip().upper()
            if not ident or row.get("closed") == "1":
                continue
            try:
                len_ft = float(row.get("length_ft") or 0)
                if len_ft < 1800:
                    continue
                len_nm = max(0.4, min(4.0, round(len_ft / 6076.12, 2)))
                hdg_raw = row.get("le_heading_degT") or ""
                if hdg_raw:
                    hdg = float(hdg_raw) % 360.0
                else:
                    le_id = re.sub(r"[^0-9]", "", row.get("le_ident") or "")
                    if not le_id:
                        continue
                    hdg = (int(le_id) * 10.0) % 360.0
                lst = runways_by_ident.setdefault(ident, [])
                if len(lst) < 3 and all(abs(x["heading_deg"] - hdg) > 8.0 for x in lst):
                    lst.append({"heading_deg": round(hdg, 1), "length_nm": len_nm})
            except Exception:
                continue

        out: List[Dict[str, Any]] = []
        for row in csv.DictReader(io.StringIO(ap_csv)):
            atype = row.get("type") or ""
            if atype not in ("large_airport", "medium_airport"):
                continue
            icao = (row.get("ident") or "").strip().upper()
            if not (3 <= len(icao) <= 6):
                continue
            try:
                lat = float(row.get("latitude_deg") or "")
                lon = float(row.get("longitude_deg") or "")
            except ValueError:
                continue
            rwys = runways_by_ident.get(icao) or [{"heading_deg": 90.0, "length_nm": 1.6}]
            out.append(
                {
                    "icao": icao,
                    "iata": (row.get("iata_code") or "").strip().upper()[:4],
                    "name": (row.get("name") or icao).strip()[:40],
                    "city": (row.get("municipality") or "").strip()[:36],
                    "country": (row.get("iso_country") or "").strip().upper()[:4],
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "runways": rwys,
                }
            )
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with _OURAIRPORTS_CACHE_PATH.open("w", encoding="utf-8") as fh:
            json.dump(out, fh)
        _OURAIRPORTS_MEM = out
        return True, f"Cached {len(out)} global airports with runways in {_OURAIRPORTS_CACHE_PATH}", len(out)
    except Exception as exc:
        return False, f"OurAirports download failed: {exc}", 0


# --- Offline + Online OpenStreetMap Tile Provider (Folder + .mbtiles + Cache + OSM) ---


class TileProvider:
    """Serves OpenStreetMap PNG tiles from local tile directory, .mbtiles, disk cache, or online OSM."""

    def __init__(self, tile_dir: str = str(DEFAULT_TILE_DIR)) -> None:
        self._lock = threading.Lock()
        self._tile_dir = Path(os.path.expanduser(tile_dir))
        self._cache_dir = CACHE_DIR / "tiles"
        self._mem: "OrderedDict[Tuple[int, int, int], Optional[bytes]]" = OrderedDict()
        self._max_mem = 180
        self._mbtiles_files: List[Path] = []
        self._scan_mbtiles()

    def set_tile_dir(self, tile_dir: str) -> None:
        new_path = Path(os.path.expanduser(tile_dir or str(DEFAULT_TILE_DIR)))
        if new_path != self._tile_dir:
            with self._lock:
                self._tile_dir = new_path
                self._mem.clear()
                self._scan_mbtiles()

    def _scan_mbtiles(self) -> None:
        self._mbtiles_files = []
        try:
            if self._tile_dir.exists():
                self._mbtiles_files = sorted(self._tile_dir.glob("*.mbtiles"))
        except Exception:
            pass

    def _read_mbtiles(self, z: int, x: int, y: int) -> Optional[bytes]:
        if not self._mbtiles_files:
            return None
        tms_y = (1 << z) - 1 - y
        for db_path in self._mbtiles_files:
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
                try:
                    cur = conn.execute(
                        "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=? LIMIT 1",
                        (z, x, tms_y),
                    )
                    row = cur.fetchone()
                    if row and row[0]:
                        return bytes(row[0])
                finally:
                    conn.close()
            except Exception:
                continue
        return None

    def get_tile(self, z: int, x: int, y: int) -> Optional[bytes]:
        if not (0 <= z <= 18):
            return None
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            return None
        key = (z, x, y)
        with self._lock:
            if key in self._mem:
                self._mem.move_to_end(key)
                return self._mem[key]

        data: Optional[bytes] = None
        # 1. User offline tile directory {z}/{x}/{y}.png (or .jpg/.webp)
        for ext in ("png", "jpg", "webp"):
            p = self._tile_dir / str(z) / str(x) / f"{y}.{ext}"
            if p.is_file():
                try:
                    data = p.read_bytes()
                    break
                except Exception:
                    pass

        # 2. Local .mbtiles archive inside tile_dir
        if data is None:
            data = self._read_mbtiles(z, x, y)

        # 3. Disk cache (~/.cache/uconsole-adsb-radar/tiles)
        cache_p = self._cache_dir / str(z) / str(x) / f"{y}.png"
        if data is None and cache_p.is_file():
            try:
                data = cache_p.read_bytes()
            except Exception:
                pass

        # 4. Online OpenStreetMap tile fetch
        if data is None:
            url = f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"
            headers = {
                "User-Agent": "uConsole-ADSB-Radar/1.4 (+https://github.com/MajorFinding/uconsole-adsb-radar)"
            }
            try:
                if requests is not None:
                    resp = requests.get(url, headers=headers, timeout=4.5)
                    if resp.status_code == 200 and resp.content:
                        data = resp.content
                else:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=4.5) as fh:
                        data = fh.read()
                if data:
                    try:
                        cache_p.parent.mkdir(parents=True, exist_ok=True)
                        cache_p.write_bytes(data)
                    except Exception:
                        pass
            except Exception:
                data = None

        with self._lock:
            self._mem[key] = data
            self._mem.move_to_end(key)
            while len(self._mem) > self._max_mem:
                self._mem.popitem(last=False)
        return data


def _lookup_airport_city_fallback(icao_code: str) -> str:
    code = icao_code.strip().upper()
    if not code:
        return ""
    for row in BUILTIN_AIRPORT_CATALOG:
        if row[0] == code:
            city = str(row[3] or "").split()[0].strip()
            return city or str(row[2] or "").strip()
    try:
        adata = fetch_json_url(
            f"https://hexdb.io/api/v1/airport/icao/{urllib.parse.quote(code)}",
            timeout=3.0,
        )
        if isinstance(adata, dict):
            apt = str(adata.get("airport") or "").strip()
            reg = str(adata.get("region_name") or "").strip()
            return apt or reg
    except Exception:
        pass
    return ""


def fetch_aircraft_details(ac: Aircraft) -> Dict[str, Any]:
    """Queries official Planespotters.net Public Photo API + adsbdb.com / hexdb.io metadata (RAM only)."""
    icao = ac.icao.strip().upper()
    out: Dict[str, Any] = {
        "icao": icao,
        "registration": ac.registration,
        "type_full": ac.aircraft_type,
        "operator": "",
        "manufacturer": "",
        "route": "",
        "route_icao": "",
        "route_iata": "",
        "route_cities": "",
        "photo_bytes": None,
        "photographer": "",
        "photo_link": f"https://www.planespotters.net/hex/{icao.lower()}",
        "error": "",
    }
    headers = {
        "User-Agent": "uConsole-ADSB-Radar/1.4 (+https://github.com/MajorFinding/uconsole-adsb-radar)"
    }
    # 1. Planespotters.net public photo API
    try:
        ps_data = fetch_json_url(
            f"https://api.planespotters.net/pub/photos/hex/{urllib.parse.quote(icao.lower())}",
            timeout=5.5,
        )
        photos = ps_data.get("photos") or []
        if photos and isinstance(photos[0], dict):
            p0 = photos[0]
            out["photographer"] = str(p0.get("photographer") or "")
            if p0.get("link"):
                out["photo_link"] = str(p0["link"])
            img_url = (
                (p0.get("thumbnail_large") or {}).get("src")
                or (p0.get("thumbnail") or {}).get("src")
            )
            if img_url:
                if requests is not None:
                    r = requests.get(img_url, headers=headers, timeout=6.0)
                    if r.status_code == 200:
                        out["photo_bytes"] = r.content
                else:
                    req = urllib.request.Request(img_url, headers=headers)
                    with urllib.request.urlopen(req, timeout=6.0) as fh:
                        out["photo_bytes"] = fh.read()
    except Exception:
        pass

    # 2. hexdb.io aircraft registry metadata
    try:
        hdata = fetch_json_url(
            f"https://hexdb.io/api/v1/aircraft/{urllib.parse.quote(icao.lower())}",
            timeout=4.5,
        )
        if isinstance(hdata, dict):
            if hdata.get("Registration"):
                out["registration"] = str(hdata["Registration"])
            if hdata.get("RegisteredOwners"):
                out["operator"] = str(hdata["RegisteredOwners"])
            if hdata.get("Manufacturer"):
                out["manufacturer"] = str(hdata["Manufacturer"])
            t_parts = [str(hdata.get("Type") or "").strip(), str(hdata.get("ICAOTypeCode") or "").strip()]
            t_str = " · ".join(x for x in t_parts if x)
            if t_str:
                out["type_full"] = t_str
    except Exception:
        pass

    # 3. Callsign route: primary adsbdb.com (ICAO + IATA + Cities in one call), fallback hexdb.io
    cs_clean = ac.callsign.strip().upper()
    if cs_clean and len(cs_clean) >= 4:
        try:
            adata = fetch_json_url(
                f"https://api.adsbdb.com/v0/callsign/{urllib.parse.quote(cs_clean)}",
                timeout=4.5,
            )
            fr = (adata.get("response") or {}).get("flightroute") if isinstance(adata, dict) else None
            if isinstance(fr, dict):
                orig = fr.get("origin") if isinstance(fr.get("origin"), dict) else {}
                dest = fr.get("destination") if isinstance(fr.get("destination"), dict) else {}
                o_icao = str(orig.get("icao_code") or "").strip().upper()
                d_icao = str(dest.get("icao_code") or "").strip().upper()
                o_iata = str(orig.get("iata_code") or "").strip().upper()
                d_iata = str(dest.get("iata_code") or "").strip().upper()
                o_city = str(orig.get("municipality") or orig.get("name") or "").strip()
                d_city = str(dest.get("municipality") or dest.get("name") or "").strip()
                if o_icao and d_icao:
                    out["route_icao"] = f"{o_icao} → {d_icao}"
                    out["route"] = out["route_icao"]
                if o_iata and d_iata:
                    out["route_iata"] = f"{o_iata} → {d_iata}"
                if o_city and d_city:
                    out["route_cities"] = f"{o_city} → {d_city}"
                airline = fr.get("airline") if isinstance(fr.get("airline"), dict) else {}
                if not out["operator"] and airline.get("name"):
                    out["operator"] = str(airline["name"]).strip()
        except Exception:
            pass

        if not out["route_icao"]:
            try:
                rdata = fetch_json_url(
                    f"https://hexdb.io/api/v1/route/icao/{urllib.parse.quote(cs_clean)}",
                    timeout=4.0,
                )
                if isinstance(rdata, dict) and rdata.get("route"):
                    parts = [p.strip().upper() for p in str(rdata["route"]).split("-") if p.strip()]
                    if len(parts) >= 2:
                        out["route_icao"] = " → ".join(parts)
                        out["route"] = out["route_icao"]
                        cities = [_lookup_airport_city_fallback(p) for p in parts[:2]]
                        if all(cities):
                            out["route_cities"] = " → ".join(cities)
                    else:
                        out["route_icao"] = str(rdata["route"]).strip()
                        out["route"] = out["route_icao"]
            except Exception:
                pass

        if out["route_icao"] and not out["route_iata"]:
            try:
                idata = fetch_json_url(
                    f"https://hexdb.io/api/v1/route/iata/{urllib.parse.quote(cs_clean)}",
                    timeout=3.5,
                )
                if isinstance(idata, dict) and idata.get("route"):
                    iparts = [p.strip().upper() for p in str(idata["route"]).split("-") if p.strip()]
                    if len(iparts) >= 2:
                        out["route_iata"] = " → ".join(iparts)
            except Exception:
                pass

    return out



# --- Built-in Zero-Dependency 4-Section Local Browser Settings UI (:8088) ---

WEB_UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>uConsole ADS-B Radar — Settings</title>
<style>
  :root {
    --bg:#0b111c; --sidebar:#080d17; --card:#101929; --card2:#142034;
    --border:#22324d; --accent:#4ea1ff; --green:#4ade80; --text:#e6eef8; --muted:#8fa3bf;
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background:var(--bg); color:var(--text); display:flex; min-height:100vh; font-size:13px; }
  aside { width:220px; background:var(--sidebar); border-right:1px solid var(--border); padding:16px 12px; display:flex; flex-direction:column; gap:6px; flex-shrink:0; }
  .brand { font-weight:700; font-size:15px; color:var(--text); padding:4px 8px 2px; display:flex; align-items:center; gap:8px; }
  .brand-dot { width:10px; height:10px; border-radius:50%; background:var(--green); display:inline-block; }
  .nav-cap { font-size:10px; letter-spacing:.08em; color:var(--muted); padding:10px 8px 4px; text-transform:uppercase; }
  .nav-btn { width:100%; text-align:left; background:transparent; color:var(--muted); border:1px solid transparent; padding:9px 10px; border-radius:6px; cursor:pointer; font-size:13px; font-weight:500; }
  .nav-btn:hover { background:#111c2f; color:var(--text); }
  .nav-btn.active { background:#182742; color:#fff; border-color:#2e4873; }
  .side-foot { margin-top:auto; padding:8px; font-size:11px; color:var(--muted); border-top:1px solid var(--border); }
  .side-foot a { color:var(--muted); text-decoration:none; }
  main { flex:1; display:flex; flex-direction:column; min-width:0; }
  header { display:flex; align-items:center; justify-content:space-between; padding:12px 20px; border-bottom:1px solid var(--border); background:#0d1524; gap:12px; flex-wrap:wrap; }
  .hdr-title { font-size:16px; font-weight:700; }
  .hdr-sub { font-size:12px; color:var(--muted); margin-top:2px; }
  .hdr-actions { display:flex; align-items:center; gap:10px; }
  .status-badge { font-size:11px; padding:4px 10px; border-radius:4px; background:#0f281d; color:var(--green); border:1px solid #1e5c3e; }
  .btn-primary { background:#63a4ff; color:#061121; border:none; padding:8px 16px; border-radius:6px; font-weight:700; cursor:pointer; font-size:13px; }
  .btn-primary:hover { background:#7db5ff; }
  .btn-sec { background:#152238; color:var(--text); border:1px solid var(--border); padding:7px 12px; border-radius:6px; cursor:pointer; font-size:12px; font-weight:600; }
  .btn-sec:hover { border-color:var(--accent); }
  .btn-del { background:#2a1419; color:#f87171; border:1px solid #6b212a; padding:4px 9px; border-radius:5px; cursor:pointer; font-size:11px; font-weight:600; }
  .content { padding:18px 22px 28px; max-width:1180px; width:100%; }
  .section { display:none; }
  .section.active { display:block; }
  .panel { background:var(--card); border:1px solid var(--border); border-radius:8px; padding:16px; margin-bottom:16px; }
  .panel h2 { margin:0 0 12px; font-size:13px; text-transform:uppercase; letter-spacing:.05em; color:#9ec5ff; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; }
  .grid-2 { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
  .loc-split { display:grid; grid-template-columns:minmax(320px, 430px) 1fr; gap:16px; align-items:start; }
  @media (max-width: 900px) { .loc-split { grid-template-columns:1fr; } aside { width:175px; } }
  label { display:block; font-size:11px; color:var(--muted); margin-bottom:4px; font-weight:600; }
  input[type=text], input[type=number], select { width:100%; background:#0a101b; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:8px 10px; font-size:13px; font-family:inherit; }
  input:focus, select:focus { outline:none; border-color:var(--accent); }
  .checks { display:flex; flex-wrap:wrap; gap:14px 20px; margin-top:12px; }
  .checks label { display:flex; align-items:center; gap:7px; color:var(--text); margin:0; font-weight:500; font-size:13px; cursor:pointer; }
  .slider-row { display:flex; align-items:center; gap:12px; }
  .slider-row input[type=range] { flex:1; accent-color:var(--accent); cursor:pointer; }
  .slider-val { min-width:44px; text-align:right; font-family:ui-monospace,monospace; color:var(--green); font-weight:700; }
  .radio-card { background:var(--card2); border:1px solid var(--border); border-radius:8px; padding:13px; cursor:pointer; transition:border-color .15s, background .15s; position:relative; }
  .radio-card:hover { border-color:#446899; }
  .radio-card.selected { border-color:var(--accent); background:#13243f; box-shadow:inset 0 0 0 1px rgba(78,161,255,.35); }
  .rc-top { display:flex; justify-content:space-between; align-items:center; gap:8px; }
  .rc-title { font-weight:700; font-size:14px; color:#fff; }
  .rc-radio { width:14px; height:14px; border-radius:50%; border:2px solid var(--muted); flex-shrink:0; }
  .radio-card.selected .rc-radio { border-color:var(--accent); background:var(--accent); box-shadow:inset 0 0 0 3px #13243f; }
  .rc-desc { font-size:12px; color:var(--muted); margin:5px 0 8px; line-height:1.35; }
  .tags { display:flex; flex-wrap:wrap; gap:5px; }
  .tag { font-size:10px; padding:2px 7px; border-radius:4px; background:#0d1a30; border:1px solid #2a4572; color:#8fc1ff; }
  table { width:100%; border-collapse:collapse; margin-top:10px; font-size:12px; }
  th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--border); }
  th { color:var(--muted); font-size:11px; text-transform:uppercase; }
  .row-act { display:flex; gap:6px; justify-content:flex-end; }
  .search-bar { display:flex; gap:8px; margin-bottom:10px; flex-wrap:wrap; }
  .search-bar input { flex:1; min-width:200px; }
  .search-results { max-height:230px; overflow:auto; border:1px solid var(--border); border-radius:6px; background:#0a101b; margin-bottom:12px; }
  .sr-item { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:8px 10px; border-bottom:1px solid #172338; }
  .sr-item:last-child { border-bottom:none; }
  .map-wrap { position:relative; border:1px solid var(--border); border-radius:8px; overflow:hidden; background:#09111c; }
  #osmCanvas { display:block; width:100%; height:370px; cursor:crosshair; }
  .map-ctrl { position:absolute; top:10px; left:10px; display:flex; flex-direction:column; gap:4px; }
  .map-ctrl button { width:28px; height:28px; background:#0f172a; color:#fff; border:1px solid #334155; border-radius:4px; cursor:pointer; font-weight:700; font-size:15px; }
  .map-coords { font-family:ui-monospace,monospace; font-size:12px; color:#9ec5ff; background:#0a101b; border:1px solid var(--border); padding:6px 10px; border-radius:6px; }
  .hint { font-size:11px; color:var(--muted); margin-top:6px; line-height:1.4; }
</style>
</head>
<body>
<aside>
  <div class="brand"><span class="brand-dot"></span> ADS-B Radar</div>
  <div class="nav-cap">Configuration</div>
  <button type="button" class="nav-btn active" data-sec="general" onclick="showSec('general')">General</button>
  <button type="button" class="nav-btn" data-sec="airports" onclick="showSec('airports')">Custom Airport &amp; Runway</button>
  <button type="button" class="nav-btn" data-sec="sources" onclick="showSec('sources')">Data Sources</button>
  <button type="button" class="nav-btn" data-sec="location" onclick="showSec('location')">Location</button>
  <button type="button" class="nav-btn" data-sec="tip" onclick="showSec('tip')">Give tip</button>
  <div class="side-foot">
    uConsole CM5 + AIO v2<br/>
    <a href="https://github.com/MajorFinding/uconsole-adsb-radar" target="_blank" rel="noreferrer">MajorFinding/uconsole-adsb-radar</a>
  </div>
</aside>

<main>
  <header>
    <div>
      <div class="hdr-title" id="hdr_title">General Settings</div>
      <div class="hdr-sub" id="hdr_sub">Station units, 5&quot; uConsole font size, airport METAR weather, and OpenStreetMap radar underlay.</div>
    </div>
    <div class="hdr-actions">
      <span class="status-badge" id="save_badge">Loaded</span>
      <button type="button" class="btn-primary" onclick="saveAll()">Save &amp; Apply</button>
    </div>
  </header>

  <div class="content">
    <!-- SECTION 1: GENERAL -->
    <section id="sec-general" class="section active">
      <div class="panel">
        <h2>Station, Units, Font &amp; Display</h2>
        <div class="grid">
          <div><label>Language / Sprache</label><select id="language"><option value="en">English (Default)</option><option value="de">Deutsch</option></select></div>
          <div><label>Measurement Units</label><select id="units"><option value="aviation">Aviation (ft / kt / NM)</option><option value="metric">Metric (m / km/h / km)</option></select></div>
          <div><label>UI Font Size (5&quot; uConsole)</label><select id="font_size_offset"><option value="0">Compact (0 pt)</option><option value="1">Small (+1 pt)</option><option value="2">Medium (+2 pt)</option><option value="3">Large (+3 pt · uConsole)</option><option value="4">Extra Large (+4 pt)</option></select></div>
          <div><label>Online Poll Interval (sec)</label><input id="poll_interval_sec" type="number" min="5" max="30"/></div>
          <div><label>Station Label</label><input id="center_label" type="text" maxlength="16"/></div>
          <div><label>Weather ICAO (empty = auto)</label><input id="weather_icao" type="text" maxlength="4" placeholder="Auto (nearest / center)"/></div>
        </div>
        <div class="checks">
          <label><input type="checkbox" id="show_airports"/> Show Airports &amp; Runways</label>
          <label><input type="checkbox" id="show_weather"/> Show Airport Weather (METAR) [W]</label>
          <label><input type="checkbox" id="show_coastlines"/> Show Vector Coastlines</label>
          <label><input type="checkbox" id="show_sweep"/> Radar Sweep Animation</label>
        </div>
      </div>

      <div class="panel">
        <h2>Exclude ICAO Types</h2>
        <div class="checks" style="margin-top:0;margin-bottom:12px;">
          <label><input type="checkbox" id="exclude_type_gnd"/> GND (Ground Vehicles · C1/C2)</label>
          <label><input type="checkbox" id="exclude_type_twr"/> TWR (Tower / Fixed · C3)</label>
        </div>
        <div class="grid-2">
          <div>
            <label style="display:flex;align-items:center;gap:6px;text-transform:none;font-size:12px;color:var(--text);margin-bottom:6px;cursor:pointer;">
              <input type="checkbox" id="exclude_type_custom1_enabled" style="width:auto;"/> Custom 1
            </label>
            <input id="exclude_type_custom1" type="text" maxlength="8" placeholder="e.g. GLID, C172" oninput="this.value=this.value.toUpperCase().replace(/[^A-Z0-9]/g,'')"/>
          </div>
          <div>
            <label style="display:flex;align-items:center;gap:6px;text-transform:none;font-size:12px;color:var(--text);margin-bottom:6px;cursor:pointer;">
              <input type="checkbox" id="exclude_type_custom2_enabled" style="width:auto;"/> Custom 2
            </label>
            <input id="exclude_type_custom2" type="text" maxlength="8" placeholder="e.g. EC35, BALL" oninput="this.value=this.value.toUpperCase().replace(/[^A-Z0-9]/g,'')"/>
          </div>
        </div>
        <div class="hint">Excluded ICAO aircraft types (and ADS-B categories C1/C2 for GND, C3 for TWR) are hidden from both the aircraft list and the radar scope.</div>
      </div>

      <div class="panel">
        <h2>OpenStreetMap Radar Map Underlay</h2>
        <div class="checks" style="margin-top:0;margin-bottom:12px;">
          <label><input type="checkbox" id="show_map_underlay"/> Show OpenStreetMap Map Underlay on Radar Scope [B]</label>
        </div>
        <div class="grid">
          <div>
            <label>Map Opacity (0–100%)</label>
            <div class="slider-row">
              <input id="map_opacity" type="range" min="0" max="100" value="45" oninput="document.getElementById('map_opacity_val').textContent=this.value+'%'"/>
              <span class="slider-val" id="map_opacity_val">45%</span>
            </div>
          </div>
          <div>
            <label>Map Visual Style</label>
            <select id="map_style">
              <option value="dark-atc">Dark ATC Tint (recommended)</option>
              <option value="osm">Original OpenStreetMap</option>
              <option value="no-tint">No Tint (pure OSM, no color overlay)</option>
            </select>
          </div>
          <div>
            <label>Offline Tile Folder ({z}/{x}/{y}.png or *.mbtiles)</label>
            <input id="map_tile_dir" type="text"/>
          </div>
        </div>
        <div class="hint">Put offline Slippy-Map tiles (<code>z/x/y.png</code>) or any <code>.mbtiles</code> file into the folder above for 100% offline map rendering (both on the radar scope and on the Location map). Online tiles are fetched automatically when Wi-Fi is active.</div>
      </div>

      <div class="panel">
        <h2>Custom Radar Rings (Radius R1–R4)</h2>
        <div class="checks" style="margin-top:0;margin-bottom:12px;">
          <label><input type="checkbox" id="custom_rings_enabled"/> Use Custom Ring Radii (R1–R4 in active unit: km or NM)</label>
          <button type="button" class="btn-sec" style="padding:5px 10px;font-size:12px;" onclick="presetRings1234()">Preset 1 / 2 / 3 / 4</button>
        </div>
        <div class="grid" style="grid-template-columns:repeat(4, minmax(110px, 1fr));">
          <div><label>Ring 1 (inner)</label><input id="ring_1" type="number" step="any" min="0.1" max="400"/></div>
          <div><label>Ring 2</label><input id="ring_2" type="number" step="any" min="0.1" max="400"/></div>
          <div><label>Ring 3</label><input id="ring_3" type="number" step="any" min="0.1" max="400"/></div>
          <div><label>Ring 4 (outer)</label><input id="ring_4" type="number" step="any" min="0.1" max="400"/></div>
        </div>
        <div class="hint">Ring values define the distance from radar center (radius). Ring 4 sets the outer scope edge. Pressing <code>+</code>/<code>-</code> on the radar returns to standard zoom steps (including the 1/2/3/4 km airport zoom).</div>
      </div>

      <div class="panel">
        <h2>Web UI Server</h2>
        <div class="grid">
          <div>
            <label>Bind Interface</label>
            <select id="web_ui_host">
              <option value="127.0.0.1">Localhost only (127.0.0.1 + ::1)</option>
              <option value="0.0.0.0">LAN + Localhost (0.0.0.0)</option>
            </select>
          </div>
          <div><label>Port</label><input id="web_ui_port" type="number" min="1024" max="65535"/></div>
        </div>
      </div>
    </section>

    <!-- SECTION 2: CUSTOM AIRPORT & RUNWAY -->
    <section id="sec-airports" class="section">
      <div class="panel">
        <h2>Search Airports &amp; Runways by City, Name, ICAO or IATA</h2>
        <div class="search-bar">
          <input id="apt_search_q" type="text" placeholder="e.g. Vienna, Innsbruck, Munich, London, LOWW..." onkeydown="if(event.key==='Enter')searchAirports()"/>
          <button type="button" class="btn-primary" onclick="searchAirports()">Search</button>
          <button type="button" class="btn-sec" id="btn_dl_db" onclick="downloadOurAirports()">Download Full World DB (~/.cache)</button>
        </div>
        <div id="apt_search_msg" class="hint" style="margin-bottom:8px;"></div>
        <div id="apt_search_results" class="search-results" style="display:none;"></div>

        <h2 style="margin-top:16px;">Manual Add / Edit Airport</h2>
        <div class="grid">
          <div><label>IATA</label><input id="a_iata" type="text" maxlength="4" placeholder="INN"/></div>
          <div><label>ICAO</label><input id="a_icao" type="text" placeholder="LOWI"/></div>
          <div><label>Name / City</label><input id="a_name" type="text" placeholder="Innsbruck"/></div>
          <div><label>Latitude</label><input id="a_lat" type="text" placeholder="47.2602"/></div>
          <div><label>Longitude</label><input id="a_lon" type="text" placeholder="11.3440"/></div>
          <div><label>Runway Headings (deg)</label><input id="a_hdg" type="text" placeholder="78, 160"/></div>
          <div><label>Runway Length (NM)</label><input id="a_len" type="text" value="1.80"/></div>
        </div>
        <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" class="btn-sec" onclick="addManualAirport()">Add / Update Airport</button>
          <button type="button" class="btn-sec" onclick="resetDefaultAirports()">Reset Default Airports</button>
        </div>

        <table>
          <thead><tr><th>IATA</th><th>ICAO</th><th>Name</th><th>Coordinates</th><th>Runways</th><th style="text-align:right">Actions</th></tr></thead>
          <tbody id="apt_body"></tbody>
        </table>
      </div>
    </section>

    <!-- SECTION 3: DATA SOURCES -->
    <section id="sec-sources" class="section">
      <div class="panel">
        <h2>Live Traffic Feed</h2>
        <div class="grid-2">
          <div class="radio-card" id="src-airplanes.live" onclick="selectDataSource('online','airplanes.live')">
            <div class="rc-top"><span class="rc-title">Airplanes.live</span><span class="rc-radio"></span></div>
            <div class="rc-desc">Primary public aircraft feed using the point query endpoint. No API key required.</div>
            <div class="tags"><span class="tag">Internet</span><span class="tag">Range query</span><span class="tag">No key</span></div>
          </div>
          <div class="radio-card" id="src-adsb.lol" onclick="selectDataSource('online','adsb.lol')">
            <div class="rc-top"><span class="rc-title">ADSB.lol</span><span class="rc-radio"></span></div>
            <div class="rc-desc">Open community feed using latitude, longitude and distance endpoint.</div>
            <div class="tags"><span class="tag">Internet</span><span class="tag">Range query</span><span class="tag">No key</span></div>
          </div>
          <div class="radio-card" id="src-adsb.fi" onclick="selectDataSource('online','adsb.fi')">
            <div class="rc-top"><span class="rc-title">ADSB.fi</span><span class="rc-radio"></span></div>
            <div class="rc-desc">Optional open data feed using the ADSB.fi latitude, longitude and distance API.</div>
            <div class="tags"><span class="tag">Internet</span><span class="tag">Open data</span><span class="tag">No key</span></div>
          </div>
          <div class="radio-card" id="src-local" onclick="selectDataSource('local', cfg.online_source || 'airplanes.live')">
            <div class="rc-top"><span class="rc-title">Local SDR receiver</span><span class="rc-radio"></span></div>
            <div class="rc-desc">Read your local AIO v2 RTL-SDR via Beast TCP (:30005) or dump1090/readsb aircraft.json.</div>
            <div class="tags"><span class="tag">AIO v2 SDR</span><span class="tag">Beast :30005</span><span class="tag">aircraft.json</span></div>
          </div>
        </div>
        <div class="checks">
          <label><input type="checkbox" id="online_auto_fallback"/> Auto-fallback to other open online APIs if selected feed is unreachable</label>
          <label><input type="checkbox" id="demo_mode_chk" onchange="if(this.checked){cfg.mode='demo';syncSourceCards();}else{cfg.mode='online';syncSourceCards();}"/> Offline Demo Traffic Simulator</label>
        </div>
      </div>

      <div class="panel">
        <h2>Local SDR Receiver &amp; AIO v2 Hardware Control (Zero-Autostart)</h2>
        <div class="grid">
          <div>
            <label>Local Feed Protocol</label>
            <select id="local_feed_type">
              <option value="beast">Mode-S Beast TCP (Port 30005)</option>
              <option value="json">readsb / dump1090 aircraft.json</option>
            </select>
          </div>
          <div><label>Local aircraft.json URL / Path</label><input id="local_json_url" type="text"/></div>
          <div><label>Beast TCP Host</label><input id="local_beast_host" type="text"/></div>
          <div><label>Beast TCP Port</label><input id="local_beast_port" type="number" min="1" max="65535"/></div>
        </div>
        <div class="checks">
          <label><input type="checkbox" id="local_auto_launch_decoder"/> Auto-launch readsb / dump1090 on demand when Local mode is active</label>
          <label><input type="checkbox" id="aiov2_sdr_control"/> AIO v2 SDR Power Hook (<code>aiov2_ctl SDR on/off</code> + 2s USB wait)</label>
          <label><input type="checkbox" id="aiov2_gps_control"/> AIO v2 GPS Power Hook (<code>aiov2_ctl GPS on</code> + Polkit gpsd / NMEA)</label>
        </div>
        <div class="hint">For Local SDR inside this app, install <code>readsb</code> and <code>rtl-sdr</code> (via <code>install.sh</code> or APT) — with Zero-Autostart enabled, the app launches the decoder on demand only in Local mode (automatically using an <code>rtl_sdr | readsb --device-type ifile</code> pipeline on Debian 13 / Parrot 7.5 if APT <code>readsb</code> was built without native <code>rtlsdr</code>).</div>
      </div>
    </section>

    <!-- SECTION 4: LOCATION -->
    <section id="sec-location" class="section">
      <div class="loc-split">
        <div class="panel">
          <h2>Radar Centre Source</h2>
          <div class="grid-2" style="margin-bottom:14px;">
            <div class="radio-card" id="loc-manual" onclick="selectLocSource('manual')">
              <div class="rc-top"><span class="rc-title">Manual</span><span class="rc-radio"></span></div>
              <div class="rc-desc">Click the map or enter exact coordinates.</div>
            </div>
            <div class="radio-card" id="loc-gps" onclick="selectLocSource('gps')">
              <div class="rc-top"><span class="rc-title">uConsole GPS</span><span class="rc-radio"></span></div>
              <div class="rc-desc">Use AIO v2 internal GPS (gpsd / UART NMEA).</div>
            </div>
            <div class="radio-card" id="loc-airport" onclick="selectLocSource('airport')">
              <div class="rc-top"><span class="rc-title">Airport</span><span class="rc-radio"></span></div>
              <div class="rc-desc">Search by ICAO / IATA code or airport name.</div>
            </div>
            <div class="radio-card" id="loc-place" onclick="selectLocSource('place')">
              <div class="rc-top"><span class="rc-title">Place search</span><span class="rc-radio"></span></div>
              <div class="rc-desc">Find any town, city, or named place.</div>
            </div>
          </div>

          <div id="loc-sub-gps" style="display:none;margin-bottom:12px;">
            <button type="button" class="btn-primary" onclick="queryUconsoleGps()">Read Current uConsole GPS Fix</button>
            <div id="gps_status_msg" class="hint"></div>
          </div>

          <div id="loc-sub-airport" style="display:none;margin-bottom:12px;">
            <div class="search-bar">
              <input id="loc_apt_q" type="text" placeholder="ICAO / IATA (e.g. LOWW, EDDF, VIE)..." onkeydown="if(event.key==='Enter')searchLocAirport()"/>
              <button type="button" class="btn-sec" onclick="searchLocAirport()">Search</button>
            </div>
            <div id="loc_apt_res" class="search-results" style="display:none;"></div>
          </div>

          <div id="loc-sub-place" style="display:none;margin-bottom:12px;">
            <div class="search-bar">
              <input id="loc_place_q" type="text" placeholder="City or town (e.g. Vienna, Zurich)..." onkeydown="if(event.key==='Enter')searchPlace()"/>
              <button type="button" class="btn-sec" onclick="searchPlace()">Search</button>
            </div>
            <div id="loc_place_res" class="search-results" style="display:none;"></div>
          </div>

          <div class="grid-2">
            <div><label>Latitude</label><input id="center_lat" type="number" step="0.0001" oninput="onCoordInputsChanged()"/></div>
            <div><label>Longitude</label><input id="center_lon" type="number" step="0.0001" oninput="onCoordInputsChanged()"/></div>
          </div>
          <div style="margin-top:12px;">
            <label>Startup Range</label>
            <select id="startup_range_nm">
              <option value="2.1598">4 km (Rings 1 / 2 / 3 / 4 km · 2.2 NM)</option>
              <option value="10">10 NM (19 km)</option>
              <option value="25">25 NM (46 km)</option>
              <option value="50">50 NM (93 km)</option>
              <option value="100">100 NM (185 km)</option>
              <option value="200">200 NM (370 km)</option>
            </select>
          </div>
        </div>

        <div class="panel">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px;flex-wrap:wrap;">
            <div>
              <h2 style="margin:0;">Selected Radar Centre</h2>
              <div class="hint" style="margin-top:2px;">Click anywhere on the map to set position · Drag to pan · Scroll or +/- to zoom</div>
            </div>
            <div class="map-coords" id="map_coord_box">50.0379, 8.5622</div>
          </div>
          <div class="map-wrap">
            <canvas id="osmCanvas" width="640" height="370"></canvas>
            <div class="map-ctrl">
              <button type="button" onclick="zoomMap(1)">+</button>
              <button type="button" onclick="zoomMap(-1)">−</button>
            </div>
          </div>
          <div class="hint">Tiles served via <code>/tiles/{z}/{x}/{y}.png</code> (local offline folder / <code>.mbtiles</code> first, then OpenStreetMap). © OpenStreetMap contributors.</div>
        </div>
      </div>
    </section>

    <!-- SECTION 5: GIVE TIP -->
    <section id="sec-tip" class="section">
      <div class="panel" style="max-width:640px;">
        <h2>Give tip</h2>
        <p style="color:var(--text);font-size:14px;line-height:1.6;margin:0 0 14px 0;">
          If you enjoy using <b>uConsole ADS-B Radar</b> and find it useful, you can support the creator with a small tip on Ko-fi. Thank you!
        </p>
        <p style="color:var(--muted);font-size:13px;line-height:1.5;margin:0 0 18px 0;">
          Wenn dir die App gefällt, kannst du dem Ersteller gerne ein Trinkgeld über Ko-fi geben. Vielen Dank!
        </p>
        <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;">
          <a href="https://ko-fi.com/majorfinding" target="_blank" rel="noopener noreferrer" class="btn-primary" style="display:inline-block;text-decoration:none;">Support on Ko-fi</a>
          <a href="https://ko-fi.com/majorfinding" target="_blank" rel="noopener noreferrer" style="color:var(--accent);font-family:ui-monospace,monospace;font-size:13px;">https://ko-fi.com/majorfinding</a>
        </div>
      </div>
    </section>
  </div>
</main>

<script>
let cfg = {};
const SEC_META = {
  general: ['General Settings', 'Station units, 5" uConsole font size, METAR weather, and OpenStreetMap radar underlay.'],
  airports: ['Custom Airport & Runway', 'Search airports with runways by city or ICAO, or manage custom entries saved in config.json.'],
  sources: ['Data Sources', 'Choose your live online ADS-B feed or local AIO v2 SDR receiver (Zero-Autostart).'],
  location: ['Radar Centre & Startup Range', 'Pick coordinates on OpenStreetMap, read uConsole GPS, or search an airport or city.'],
  tip: ['Give tip', 'Support the creator of uConsole ADS-B Radar on Ko-fi.'],
};

function showSec(id) {
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.sec === id));
  document.getElementById('sec-' + id).classList.add('active');
  const m = SEC_META[id] || SEC_META.general;
  document.getElementById('hdr_title').textContent = m[0];
  document.getElementById('hdr_sub').textContent = m[1];
  if (id === 'location') { resizeMapCanvas(); drawMap(); }
}

async function loadCfg() {
  const res = await fetch('/api/config', { cache: 'no-store' });
  cfg = await res.json();
  for (const k of ['language','units','font_size_offset','center_label','center_lat','center_lon','weather_icao','poll_interval_sec','local_feed_type','local_json_url','local_beast_host','local_beast_port','map_style','map_tile_dir','exclude_type_custom1','exclude_type_custom2','web_ui_host','web_ui_port','startup_range_nm']) {
    const el = document.getElementById(k);
    if (el) el.value = cfg[k] ?? '';
  }
  const op = Number.isFinite(Number(cfg.map_opacity)) ? Number(cfg.map_opacity) : 45;
  document.getElementById('map_opacity').value = op;
  document.getElementById('map_opacity_val').textContent = op + '%';
  for (const k of ['show_airports','show_weather','show_coastlines','show_sweep','show_map_underlay','custom_rings_enabled','exclude_type_gnd','exclude_type_twr','exclude_type_custom1_enabled','exclude_type_custom2_enabled','online_auto_fallback','local_auto_launch_decoder','aiov2_sdr_control','aiov2_gps_control']) {
    const el = document.getElementById(k);
    if (el) el.checked = Boolean(cfg[k]);
  }
  const rings = Array.isArray(cfg.custom_rings) && cfg.custom_rings.length === 4 ? cfg.custom_rings : [1, 2, 3, 4];
  for (let i = 0; i < 4; i++) {
    const el = document.getElementById('ring_' + (i + 1));
    if (el) el.value = rings[i];
  }
  const srEl = document.getElementById('startup_range_nm');
  if (srEl && cfg.startup_range_nm != null) {
    const numSr = Number(cfg.startup_range_nm);
    srEl.value = Math.abs(numSr - 2.1598) < 0.06 ? '2.1598' : String(Math.round(numSr));
  }
  document.getElementById('demo_mode_chk').checked = cfg.mode === 'demo';
  syncSourceCards();
  selectLocSource(cfg.location_source || 'manual', true);
  renderAirports();
  setMapCenter(Number(cfg.center_lat) || 50.0379, Number(cfg.center_lon) || 8.5622);
}

function presetRings1234() {
  [1, 2, 3, 4].forEach((v, i) => {
    const el = document.getElementById('ring_' + (i + 1));
    if (el) el.value = v;
  });
  document.getElementById('custom_rings_enabled').checked = true;
}

function selectDataSource(mode, onlineSource) {
  cfg.mode = mode;
  if (onlineSource) cfg.online_source = onlineSource;
  document.getElementById('demo_mode_chk').checked = false;
  syncSourceCards();
}

function syncSourceCards() {
  for (const id of ['airplanes.live','adsb.lol','adsb.fi','local']) {
    const el = document.getElementById('src-' + id);
    if (!el) continue;
    const isSel = (cfg.mode === 'local' && id === 'local') || (cfg.mode === 'online' && cfg.online_source === id);
    el.classList.toggle('selected', isSel);
  }
}

function selectLocSource(src, silent) {
  cfg.location_source = src;
  for (const k of ['manual','gps','airport','place']) {
    document.getElementById('loc-' + k).classList.toggle('selected', k === src);
  }
  document.getElementById('loc-sub-gps').style.display = src === 'gps' ? 'block' : 'none';
  document.getElementById('loc-sub-airport').style.display = src === 'airport' ? 'block' : 'none';
  document.getElementById('loc-sub-place').style.display = src === 'place' ? 'block' : 'none';
}

function renderAirports() {
  const tb = document.getElementById('apt_body');
  tb.textContent = '';
  for (const a of (cfg.airports || [])) {
    const tr = document.createElement('tr');
    const rw = (a.runways || []).map(r => Math.round(r.heading_deg) + '° (' + Number(r.length_nm).toFixed(1) + 'NM)').join(', ');
    for (const txt of [a.iata || '—', a.icao, a.name, Number(a.lat).toFixed(4) + ', ' + Number(a.lon).toFixed(4), rw]) {
      const td = document.createElement('td'); td.textContent = txt; tr.appendChild(td);
    }
    const tdAct = document.createElement('td');
    tdAct.className = 'row-act';
    const bCen = document.createElement('button'); bCen.type='button'; bCen.className='btn-sec'; bCen.textContent='Center';
    bCen.onclick = () => {
      document.getElementById('center_label').value = a.icao;
      setCoords(a.lat, a.lon);
    };
    const bDel = document.createElement('button'); bDel.type='button'; bDel.className='btn-del'; bDel.textContent='Remove';
    bDel.onclick = () => { cfg.airports = cfg.airports.filter(x => x.icao !== a.icao); renderAirports(); };
    tdAct.appendChild(bCen); tdAct.appendChild(bDel);
    tr.appendChild(tdAct);
    tb.appendChild(tr);
  }
}

async function searchAirports() {
  const q = document.getElementById('apt_search_q').value.trim();
  const box = document.getElementById('apt_search_results');
  const msg = document.getElementById('apt_search_msg');
  const res = await fetch('/api/airports/search?q=' + encodeURIComponent(q));
  const list = await res.json();
  box.textContent = '';
  if (!list.length) {
    box.style.display = 'none';
    msg.textContent = 'No matching airports found. Try downloading the full world database (OurAirports) above.';
    return;
  }
  msg.textContent = 'Found ' + list.length + ' airport(s). Click Save to add to your saved runways list.';
  box.style.display = 'block';
  for (const a of list) {
    const row = document.createElement('div'); row.className = 'sr-item';
    const info = document.createElement('div');
    const rw = (a.runways || []).map(r => Math.round(r.heading_deg) + '°').join(', ');
    info.innerHTML = '<b>' + (a.iata ? a.iata + '/' : '') + a.icao + '</b> — ' + a.name +
      ' <span style="color:#8fa3bf">(' + (a.city || a.country || '') + ' · RWY ' + rw + ')</span>';
    const acts = document.createElement('div'); acts.style.display='flex'; acts.style.gap='6px';
    const bSave = document.createElement('button'); bSave.type='button'; bSave.className='btn-primary'; bSave.style.padding='4px 10px'; bSave.textContent='Save';
    bSave.onclick = () => {
      const entry = { iata: (a.iata || ''), icao: a.icao, name: a.name, lat: a.lat, lon: a.lon, runways: a.runways };
      cfg.airports = [entry, ...(cfg.airports || []).filter(x => x.icao !== a.icao)];
      renderAirports();
      document.getElementById('save_badge').textContent = 'Unsaved';
    };
    const bCen = document.createElement('button'); bCen.type='button'; bCen.className='btn-sec'; bCen.style.padding='4px 8px'; bCen.textContent='Center';
    bCen.onclick = () => { document.getElementById('center_label').value = a.icao; setCoords(a.lat, a.lon); };
    acts.appendChild(bSave); acts.appendChild(bCen);
    row.appendChild(info); row.appendChild(acts);
    box.appendChild(row);
  }
}

async function downloadOurAirports() {
  const btn = document.getElementById('btn_dl_db');
  const msg = document.getElementById('apt_search_msg');
  btn.disabled = true;
  msg.textContent = 'Downloading OurAirports global airports + runways CSV into ~/.cache/uconsole-adsb-radar/ ...';
  try {
    const res = await fetch('/api/airports/download-db', { method: 'POST' });
    const data = await res.json();
    msg.textContent = data.message || (data.ok ? 'Downloaded!' : 'Failed');
  } catch (e) {
    msg.textContent = 'Download error: ' + e;
  } finally {
    btn.disabled = false;
  }
}

function addManualAirport() {
  const iata = (document.getElementById('a_iata').value || '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0,4);
  const icao = document.getElementById('a_icao').value.trim().toUpperCase().slice(0,6);
  const name = document.getElementById('a_name').value.trim() || icao;
  const lat = parseFloat(document.getElementById('a_lat').value);
  const lon = parseFloat(document.getElementById('a_lon').value);
  const len = Math.max(0.4, Math.min(4.0, parseFloat(document.getElementById('a_len').value) || 1.8));
  if (!icao || !Number.isFinite(lat) || !Number.isFinite(lon)) return;
  const hdgs = document.getElementById('a_hdg').value.split(/[,\s/]+/).map(Number).filter(Number.isFinite);
  const runways = (hdgs.length ? hdgs : [90]).map(h => ({ heading_deg: ((h % 360) + 360) % 360, length_nm: len }));
  cfg.airports = [{ iata, icao, name, lat, lon, runways }, ...(cfg.airports || []).filter(x => x.icao !== icao)];
  renderAirports();
}

async function resetDefaultAirports() {
  const res = await fetch('/api/reset-airports', { method: 'POST' });
  cfg = await res.json();
  renderAirports();
}

async function queryUconsoleGps() {
  const msg = document.getElementById('gps_status_msg');
  msg.textContent = 'Querying uConsole AIO v2 GPS (enabling GPS rail if configured, reading gpsd / UART NMEA)...';
  try {
    const res = await fetch('/api/gps');
    const data = await res.json();
    msg.textContent = data.message || '';
    if (data.ok && Number.isFinite(data.lat) && Number.isFinite(data.lon)) {
      document.getElementById('center_label').value = 'GPS Position';
      setCoords(data.lat, data.lon);
    }
  } catch (e) {
    msg.textContent = 'GPS query error: ' + e;
  }
}

async function searchLocAirport() {
  const q = document.getElementById('loc_apt_q').value.trim();
  const box = document.getElementById('loc_apt_res');
  const res = await fetch('/api/airports/search?q=' + encodeURIComponent(q));
  const list = await res.json();
  box.textContent = '';
  box.style.display = list.length ? 'block' : 'none';
  for (const a of list.slice(0, 12)) {
    const row = document.createElement('div'); row.className = 'sr-item';
    const lbl = document.createElement('span');
    lbl.textContent = (a.iata ? a.iata + '/' : '') + a.icao + ' — ' + a.name + (a.city ? ' (' + a.city + ')' : '');
    const btn = document.createElement('button'); btn.type='button'; btn.className='btn-sec'; btn.textContent='Use';
    btn.onclick = () => {
      document.getElementById('center_label').value = a.icao;
      setCoords(a.lat, a.lon);
    };
    row.appendChild(lbl); row.appendChild(btn);
    box.appendChild(row);
  }
}

async function searchPlace() {
  const q = document.getElementById('loc_place_q').value.trim();
  if (!q) return;
  const box = document.getElementById('loc_place_res');
  box.style.display = 'block';
  box.innerHTML = '<div class="sr-item">Searching OpenStreetMap Nominatim...</div>';
  try {
    const res = await fetch('/api/place/search?q=' + encodeURIComponent(q));
    const list = await res.json();
    box.textContent = '';
    if (!list.length) { box.innerHTML = '<div class="sr-item">No places found (offline or unknown query).</div>'; return; }
    for (const p of list) {
      const row = document.createElement('div'); row.className = 'sr-item';
      const lbl = document.createElement('span'); lbl.textContent = p.display_name;
      const btn = document.createElement('button'); btn.type='button'; btn.className='btn-sec'; btn.textContent='Use';
      btn.onclick = () => {
        document.getElementById('center_label').value = (p.short_name || q).slice(0, 12).toUpperCase();
        setCoords(p.lat, p.lon);
      };
      row.appendChild(lbl); row.appendChild(btn);
      box.appendChild(row);
    }
  } catch (e) {
    box.innerHTML = '<div class="sr-item">Place search unavailable offline.</div>';
  }
}

// --- Zero-Dependency Interactive OpenStreetMap Canvas Slippy Map ---
let mapLat = 50.0379, mapLon = 8.5622, pinLat = 50.0379, pinLon = 8.5622, mapZoom = 8;
const tileCache = new Map();
let dragging = false, dragMoved = false, dragStartX = 0, dragStartY = 0;

function latLonToTile(lat, lon, z) {
  const n = Math.pow(2, z);
  const rad = Math.max(-85, Math.min(85, lat)) * Math.PI / 180;
  return {
    x: ((lon + 180) / 360) * n,
    y: (1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2 * n,
  };
}
function tileToLatLon(tx, ty, z) {
  const n = Math.pow(2, z);
  const lon = tx / n * 360 - 180;
  const n2 = Math.PI - 2 * Math.PI * ty / n;
  const lat = 180 / Math.PI * Math.atan(0.5 * (Math.exp(n2) - Math.exp(-n2)));
  return { lat, lon };
}
function setCoords(lat, lon) {
  pinLat = Number(lat); pinLon = Number(lon);
  mapLat = pinLat; mapLon = pinLon;
  document.getElementById('center_lat').value = pinLat.toFixed(4);
  document.getElementById('center_lon').value = pinLon.toFixed(4);
  document.getElementById('map_coord_box').textContent = pinLat.toFixed(4) + ', ' + pinLon.toFixed(4);
  drawMap();
}
function setMapCenter(lat, lon) {
  pinLat = lat; pinLon = lon; mapLat = lat; mapLon = lon;
  document.getElementById('map_coord_box').textContent = pinLat.toFixed(4) + ', ' + pinLon.toFixed(4);
  drawMap();
}
function onCoordInputsChanged() {
  const la = parseFloat(document.getElementById('center_lat').value);
  const lo = parseFloat(document.getElementById('center_lon').value);
  if (Number.isFinite(la) && Number.isFinite(lo) && la >= -85 && la <= 85 && lo >= -180 && lo <= 180) {
    setMapCenter(la, lo);
  }
}
function zoomMap(delta) {
  mapZoom = Math.max(2, Math.min(15, mapZoom + delta));
  drawMap();
}
function resizeMapCanvas() {
  const c = document.getElementById('osmCanvas');
  if (!c) return;
  const w = c.clientWidth || 640;
  if (c.width !== w) { c.width = w; c.height = 370; }
}
function drawMap() {
  const c = document.getElementById('osmCanvas');
  if (!c) return;
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  ctx.fillStyle = '#09131f';
  ctx.fillRect(0, 0, w, h);
  const ctr = latLonToTile(mapLat, mapLon, mapZoom);
  const n = Math.pow(2, mapZoom);
  const tilesX = Math.ceil(w / 256) + 2;
  const tilesY = Math.ceil(h / 256) + 2;
  const bx = Math.floor(ctr.x), by = Math.floor(ctr.y);
  for (let dy = -Math.ceil(tilesY/2); dy <= Math.ceil(tilesY/2); dy++) {
    const ty = by + dy;
    if (ty < 0 || ty >= n) continue;
    for (let dx = -Math.ceil(tilesX/2); dx <= Math.ceil(tilesX/2); dx++) {
      const tx = ((bx + dx) % n + n) % n;
      const px = w / 2 + (bx + dx - ctr.x) * 256;
      const py = h / 2 + (ty - ctr.y) * 256;
      const key = mapZoom + '/' + tx + '/' + ty;
      let img = tileCache.get(key);
      if (!img) {
        img = new Image();
        img.onload = () => drawMap();
        img.src = '/tiles/' + key + '.png';
        tileCache.set(key, img);
      }
      if (img.complete && img.naturalWidth > 0) {
        ctx.drawImage(img, px, py, 256, 256);
      } else {
        ctx.strokeStyle = '#18283e';
        ctx.strokeRect(px, py, 256, 256);
      }
    }
  }
  // Draw radar center pin
  const pt = latLonToTile(pinLat, pinLon, mapZoom);
  const pinX = w / 2 + (pt.x - ctr.x) * 256;
  const pinY = h / 2 + (pt.y - ctr.y) * 256;
  ctx.save();
  ctx.beginPath(); ctx.arc(pinX, pinY, 16, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(78,161,255,0.22)'; ctx.fill();
  ctx.strokeStyle = '#4ea1ff'; ctx.lineWidth = 1.5; ctx.stroke();
  ctx.beginPath(); ctx.arc(pinX, pinY - 12, 7, 0, Math.PI * 2);
  ctx.fillStyle = '#3b82f6'; ctx.fill();
  ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2; ctx.stroke();
  ctx.beginPath(); ctx.moveTo(pinX - 5, pinY - 8); ctx.lineTo(pinX, pinY); ctx.lineTo(pinX + 5, pinY - 8);
  ctx.fillStyle = '#3b82f6'; ctx.fill();
  ctx.restore();
}

const mapEl = document.getElementById('osmCanvas');
mapEl.addEventListener('mousedown', e => { dragging = true; dragMoved = false; dragStartX = e.clientX; dragStartY = e.clientY; });
window.addEventListener('mousemove', e => {
  if (!dragging) return;
  const dx = e.clientX - dragStartX, dy = e.clientY - dragStartY;
  if (Math.abs(dx) > 3 || Math.abs(dy) > 3) dragMoved = true;
  dragStartX = e.clientX; dragStartY = e.clientY;
  const ctr = latLonToTile(mapLat, mapLon, mapZoom);
  const next = tileToLatLon(ctr.x - dx / 256, ctr.y - dy / 256, mapZoom);
  mapLat = Math.max(-84, Math.min(84, next.lat));
  mapLon = ((next.lon + 540) % 360) - 180;
  drawMap();
});
window.addEventListener('mouseup', () => { dragging = false; });
mapEl.addEventListener('click', e => {
  if (dragMoved) return;
  const rect = mapEl.getBoundingClientRect();
  const cx = (e.clientX - rect.left) * (mapEl.width / rect.width);
  const cy = (e.clientY - rect.top) * (mapEl.height / rect.height);
  const ctr = latLonToTile(mapLat, mapLon, mapZoom);
  const picked = tileToLatLon(ctr.x + (cx - mapEl.width / 2) / 256, ctr.y + (cy - mapEl.height / 2) / 256, mapZoom);
  setCoords(picked.lat, picked.lon);
});
mapEl.addEventListener('wheel', e => {
  e.preventDefault();
  zoomMap(e.deltaY < 0 ? 1 : -1);
}, { passive: false });

async function saveAll() {
  for (const k of ['language','units','center_label','weather_icao','local_feed_type','local_json_url','local_beast_host','map_style','map_tile_dir','exclude_type_custom1','exclude_type_custom2','web_ui_host']) {
    const el = document.getElementById(k);
    if (el) cfg[k] = el.value.trim();
  }
  cfg.font_size_offset = parseInt(document.getElementById('font_size_offset').value, 10);
  if (!Number.isFinite(cfg.font_size_offset)) cfg.font_size_offset = 3;
  cfg.map_opacity = parseInt(document.getElementById('map_opacity').value, 10);
  if (!Number.isFinite(cfg.map_opacity)) cfg.map_opacity = 45;
  cfg.center_lat = parseFloat(document.getElementById('center_lat').value);
  cfg.center_lon = parseFloat(document.getElementById('center_lon').value);
  cfg.poll_interval_sec = parseInt(document.getElementById('poll_interval_sec').value, 10) || 6;
  cfg.local_beast_port = parseInt(document.getElementById('local_beast_port').value, 10) || 30005;
  cfg.web_ui_port = parseInt(document.getElementById('web_ui_port').value, 10) || 8088;
  cfg.startup_range_nm = parseFloat(document.getElementById('startup_range_nm').value) || 50;
  cfg.range_nm = cfg.startup_range_nm;
  cfg.custom_rings = [1, 2, 3, 4].map((d, i) => {
    const v = parseFloat(document.getElementById('ring_' + (i + 1)).value);
    return Number.isFinite(v) && v > 0 ? v : d;
  });
  for (const k of ['show_airports','show_weather','show_coastlines','show_sweep','show_map_underlay','custom_rings_enabled','exclude_type_gnd','exclude_type_twr','exclude_type_custom1_enabled','exclude_type_custom2_enabled','online_auto_fallback','local_auto_launch_decoder','aiov2_sdr_control','aiov2_gps_control']) {
    const el = document.getElementById(k);
    if (el) el.checked = Boolean(el.checked);
    if (el) cfg[k] = el.checked;
  }
  const badge = document.getElementById('save_badge');
  badge.textContent = 'Saving...';
  const res = await fetch('/api/config', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(cfg) });
  if (res.ok) {
    cfg = await res.json();
    badge.textContent = 'Saved & Applied';
    setTimeout(() => { badge.textContent = 'Loaded'; }, 2600);
  } else {
    badge.textContent = 'Save Error';
  }
}
loadCfg();
</script>
</body>
</html>
"""


class _ReusableIPv4Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ReusableIPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Tuple[str, int], handler_cls: Any, dual_stack: bool = False) -> None:
        self._dual_stack = dual_stack
        super().__init__(server_address, handler_cls)

    def server_bind(self) -> None:
        if hasattr(socket, "IPPROTO_IPV6") and hasattr(socket, "IPV6_V6ONLY"):
            try:
                self.socket.setsockopt(
                    socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0 if self._dual_stack else 1
                )
            except OSError:
                pass
        super().server_bind()


class LocalWebConfigServer:
    """Zero-dependency HTTP settings & tile proxy server with IPv4 + IPv6 dual-stack binding (default :8088)."""

    def __init__(
        self,
        get_cfg: Callable[[], Dict[str, Any]],
        on_update: Callable[[Dict[str, Any]], None],
        tile_provider: Optional[TileProvider] = None,
        gps_query_fn: Optional[Callable[[], Tuple[Optional[Tuple[float, float]], str]]] = None,
    ) -> None:
        self._get_cfg = get_cfg
        self._on_update = on_update
        self._tile_provider = tile_provider or TileProvider()
        self._gps_query_fn = gps_query_fn
        self._servers: List[ThreadingHTTPServer] = []
        self._threads: List[threading.Thread] = []
        self.status: str = "Stopped"
        self.primary_url: str = "http://localhost:8088"

    def start(self, host: str, port: int) -> None:
        self.stop()
        get_cfg_fn = self._get_cfg
        on_update_fn = self._on_update
        tile_prov = self._tile_provider
        gps_fn = self._gps_query_fn
        clean_host = (host or "127.0.0.1").strip()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, body: bytes, content_type: str, cache: str = "no-store") -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/api/config":
                    payload = json.dumps(get_cfg_fn()).encode("utf-8")
                    self._send(200, payload, "application/json; charset=utf-8")
                    return

                if path == "/api/airports/search":
                    q = (qs.get("q") or [""])[0]
                    items = search_airports_catalog(q, limit=30)
                    self._send(200, json.dumps(items).encode("utf-8"), "application/json; charset=utf-8")
                    return

                if path == "/api/place/search":
                    q = (qs.get("q") or [""])[0].strip()
                    results: List[Dict[str, Any]] = []
                    if q:
                        try:
                            url = (
                                "https://nominatim.openstreetmap.org/search?format=json&limit=8&q="
                                + urllib.parse.quote(q)
                            )
                            raw = fetch_json_url(url, timeout=5.0)
                            if isinstance(raw, list):
                                for it in raw:
                                    try:
                                        la = float(it.get("lat"))
                                        lo = float(it.get("lon"))
                                        dn = str(it.get("display_name") or q)
                                        results.append(
                                            {
                                                "lat": la,
                                                "lon": lo,
                                                "display_name": dn,
                                                "short_name": dn.split(",")[0].strip(),
                                            }
                                        )
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                    self._send(200, json.dumps(results).encode("utf-8"), "application/json; charset=utf-8")
                    return

                if path == "/api/gps":
                    if gps_fn is None:
                        out = {"ok": False, "message": "GPS handler unavailable"}
                    else:
                        pos, msg = gps_fn()
                        if pos:
                            out = {"ok": True, "lat": pos[0], "lon": pos[1], "message": msg}
                        else:
                            out = {"ok": False, "message": msg}
                    self._send(200, json.dumps(out).encode("utf-8"), "application/json; charset=utf-8")
                    return

                m_tile = re.fullmatch(r"/tiles/(\d+)/(\d+)/(\d+)\.png", path)
                if m_tile:
                    z, x, y = int(m_tile.group(1)), int(m_tile.group(2)), int(m_tile.group(3))
                    data = tile_prov.get_tile(z, x, y)
                    if data:
                        self._send(200, data, "image/png", cache="public, max-age=86400")
                    else:
                        self._send(404, b"", "text/plain")
                    return

                self._send(200, WEB_UI_HTML.encode("utf-8"), "text/html; charset=utf-8")

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/api/reset-airports":
                    next_cfg = dict(get_cfg_fn())
                    next_cfg["airports"] = default_airports()
                    on_update_fn(next_cfg)
                    self._send(200, json.dumps(next_cfg).encode("utf-8"), "application/json")
                    return
                if path == "/api/airports/download-db":
                    ok, msg, count = download_ourairports_db()
                    self._send(
                        200 if ok else 500,
                        json.dumps({"ok": ok, "message": msg, "count": count}).encode("utf-8"),
                        "application/json",
                    )
                    return
                if path == "/api/config":
                    try:
                        length = min(512 * 1024, int(self.headers.get("Content-Length", "0")))
                        raw = self.rfile.read(length).decode("utf-8")
                        incoming = json.loads(raw)
                        if not isinstance(incoming, dict):
                            raise ValueError("Invalid JSON object")
                        next_cfg = dict(get_cfg_fn())
                        for key in (
                            "language", "units", "mode", "online_source", "location_source",
                            "center_label", "weather_icao", "local_feed_type", "local_json_url",
                            "local_beast_host", "map_style", "map_tile_dir", "web_ui_host",
                            "exclude_type_custom1", "exclude_type_custom2",
                        ):
                            if key in incoming and isinstance(incoming[key], str):
                                next_cfg[key] = incoming[key].strip()
                        if next_cfg.get("language") not in ("en", "de"):
                            next_cfg["language"] = "en"
                        if next_cfg.get("units") not in ("aviation", "metric"):
                            next_cfg["units"] = "aviation"
                        if next_cfg.get("mode") not in DATA_MODES:
                            next_cfg["mode"] = "online"
                        if next_cfg.get("online_source") not in ONLINE_SOURCES:
                            next_cfg["online_source"] = "airplanes.live"
                        if next_cfg.get("map_style") not in MAP_STYLES:
                            next_cfg["map_style"] = "dark-atc"
                        if next_cfg.get("location_source") not in LOCATION_SOURCES:
                            next_cfg["location_source"] = "manual"
                        next_cfg["weather_icao"] = re.sub(
                            r"[^A-Z0-9]", "", str(next_cfg.get("weather_icao", "")).upper()
                        )[:4]
                        next_cfg["exclude_type_custom1"] = re.sub(
                            r"[^A-Z0-9]", "", str(next_cfg.get("exclude_type_custom1", "")).upper()
                        )[:8]
                        next_cfg["exclude_type_custom2"] = re.sub(
                            r"[^A-Z0-9]", "", str(next_cfg.get("exclude_type_custom2", "")).upper()
                        )[:8]
                        if "font_size_offset" in incoming:
                            next_cfg["font_size_offset"] = max(
                                0, min(4, int(incoming["font_size_offset"]))
                            )
                        if "map_opacity" in incoming:
                            next_cfg["map_opacity"] = max(0, min(100, int(incoming["map_opacity"])))
                        if "startup_range_nm" in incoming:
                            sr = match_range_step(incoming["startup_range_nm"], float(next_cfg.get("startup_range_nm", 50.0)))
                            next_cfg["startup_range_nm"] = sr
                            next_cfg["range_nm"] = sr
                        if "range_nm" in incoming:
                            rn = match_range_step(incoming["range_nm"], float(next_cfg.get("range_nm", 50.0)))
                            next_cfg["range_nm"] = rn
                        if "custom_rings" in incoming:
                            next_cfg["custom_rings"] = sanitize_custom_rings(incoming["custom_rings"])
                        for fkey, lo, hi in (("center_lat", -90.0, 90.0), ("center_lon", -180.0, 180.0)):
                            if fkey in incoming:
                                val = float(incoming[fkey])
                                if lo <= val <= hi:
                                    next_cfg[fkey] = val
                        if "poll_interval_sec" in incoming:
                            next_cfg["poll_interval_sec"] = max(5, min(30, int(incoming["poll_interval_sec"])))
                        if "local_beast_port" in incoming:
                            next_cfg["local_beast_port"] = max(1, min(65535, int(incoming["local_beast_port"])))
                        if "web_ui_port" in incoming:
                            next_cfg["web_ui_port"] = max(1024, min(65535, int(incoming["web_ui_port"])))
                        for bkey in (
                            "show_airports", "show_weather", "show_coastlines", "show_sweep",
                            "show_map_underlay", "custom_rings_enabled",
                            "exclude_type_gnd", "exclude_type_twr",
                            "exclude_type_custom1_enabled", "exclude_type_custom2_enabled",
                            "online_auto_fallback",
                            "local_auto_launch_decoder", "aiov2_sdr_control", "aiov2_gps_control",
                        ):
                            if bkey in incoming:
                                next_cfg[bkey] = bool(incoming[bkey])
                        if "airports" in incoming:
                            next_cfg["airports"] = sanitize_airports(incoming["airports"])
                        tile_prov.set_tile_dir(str(next_cfg.get("map_tile_dir") or DEFAULT_TILE_DIR))
                        on_update_fn(next_cfg)
                        self._send(200, json.dumps(next_cfg).encode("utf-8"), "application/json")
                    except Exception as exc:
                        self._send(400, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json")
                    return
                self._send(404, b"Not found", "text/plain")

        bound_desc: List[str] = []
        errors: List[str] = []

        if clean_host in ("0.0.0.0", "::", ""):
            try:
                srv6 = _ReusableIPv6Server(("::", port), Handler, dual_stack=True)
                self._servers.append(srv6)
                bound_desc.append(f"0.0.0.0 & :: :{port}")
            except Exception as exc6:
                errors.append(str(exc6))
                try:
                    srv4 = _ReusableIPv4Server(("0.0.0.0", port), Handler)
                    self._servers.append(srv4)
                    bound_desc.append(f"0.0.0.0:{port}")
                except Exception as exc4:
                    errors.append(str(exc4))
            self.primary_url = f"http://localhost:{port}"
        elif clean_host in ("127.0.0.1", "localhost", "::1"):
            try:
                srv4 = _ReusableIPv4Server(("127.0.0.1", port), Handler)
                self._servers.append(srv4)
                bound_desc.append(f"127.0.0.1:{port}")
            except Exception as exc4:
                errors.append(f"IPv4: {exc4}")
            try:
                srv6 = _ReusableIPv6Server(("::1", port), Handler, dual_stack=False)
                self._servers.append(srv6)
                bound_desc.append(f"[::1]:{port}")
            except Exception:
                pass
            self.primary_url = f"http://localhost:{port}"
        else:
            try:
                srv = _ReusableIPv4Server((clean_host, port), Handler)
                self._servers.append(srv)
                bound_desc.append(f"{clean_host}:{port}")
            except Exception as exc:
                errors.append(str(exc))
            self.primary_url = f"http://{clean_host}:{port}"

        for srv in self._servers:
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            self._threads.append(th)

        if bound_desc:
            self.status = f"Running on http://localhost:{port} ({', '.join(bound_desc)})"
        else:
            self.status = f"Failed to bind port {port}: {'; '.join(errors) or 'unknown error'}"

    def stop(self) -> None:
        for srv in self._servers:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._servers.clear()
        self._threads.clear()
        self.status = "Disabled"


class AioV2Controller:
    """Zero-Autostart hook for Hacker Gadgets AIO v2 SDR & GPS rails (aiov2_ctl + 2.0s enumeration wait)."""

    def __init__(self) -> None:
        self.rail_turned_on_by_app = False
        self.gps_turned_on_by_app = False

    def set_sdr(self, enable: bool, allow_hook: bool) -> Tuple[bool, str]:
        if enable and not allow_hook:
            return False, ""
        binary = shutil.which("aiov2_ctl")
        if not binary:
            if enable:
                return False, "aiov2_ctl not found (toggle SDR manually)"
            return False, ""
        cmd = [binary, "SDR", "on" if enable else "off"]
        try:
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
            if enable:
                time.sleep(2.0)  # Matches aio-launch USB enumeration wait on CM5 AIO v2
            self.rail_turned_on_by_app = enable
            return enable, f"AIO v2 SDR Rail {'ON' if enable else 'OFF'}"
        except Exception as exc:
            return self.rail_turned_on_by_app, f"aiov2_ctl error: {exc}"

    def set_gps(self, enable: bool, allow_hook: bool) -> Tuple[bool, str]:
        if enable and not allow_hook:
            return False, ""
        binary = shutil.which("aiov2_ctl")
        if not binary:
            return False, ""
        cmd = [binary, "GPS", "on" if enable else "off"]
        try:
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
            if enable:
                time.sleep(2.0)
            self.gps_turned_on_by_app = enable
            return enable, f"AIO v2 GPS Rail {'ON' if enable else 'OFF'}"
        except Exception as exc:
            return self.gps_turned_on_by_app, f"aiov2_ctl GPS error: {exc}"


class LocalDecoderManager:
    """Zero-Autostart on-demand child launcher for readsb / dump1090 (non-root via 20-rtlsdr.rules).
    Automatically falls back to an `rtl_sdr | readsb --device-type ifile` pipeline when Debian/Parrot
    APT `readsb` is compiled without native `rtlsdr` support.
    """

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._sdr_proc: Optional[subprocess.Popen] = None
        self._log_fh: Optional[Any] = None
        self._json_dir = Path("/tmp/uconsole-adsb-radar-json")
        self._log_path = self._json_dir / "decoder.log"
        self.json_file_path = str(self._json_dir / "aircraft.json")
        self.last_error: str = ""
        self.active_binary: str = ""
        self.started_at: float = 0.0

    def _port_open(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=0.6):
                return True
        except OSError:
            return False

    def _find_binary(self, names: Tuple[str, ...]) -> Tuple[Optional[str], Optional[str]]:
        for name in names:
            binary = shutil.which(name)
            if not binary:
                for directory in ("/usr/bin", "/usr/sbin", "/usr/local/bin"):
                    cand = os.path.join(directory, name)
                    if os.path.isfile(cand) and os.access(cand, os.X_OK):
                        binary = cand
                        break
            if binary:
                return name, binary
        return None, None

    def _find_decoder_binary(self) -> Tuple[Optional[str], Optional[str]]:
        return self._find_binary(("readsb", "dump1090-fa", "dump1090-mutability", "dump1090"))

    def _read_error_tail(self) -> str:
        try:
            if self._log_path.exists():
                raw = self._log_path.read_text(encoding="utf-8", errors="replace")
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                if lines:
                    return " | ".join(lines[:4] if len(lines) <= 4 else (lines[:2] + lines[-2:]))[:260]
        except Exception:
            pass
        return ""

    def _probe_help(self, binary: str) -> str:
        try:
            res = subprocess.run(
                [binary, "--help"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=2.5,
                check=False,
            )
            return res.stdout or ""
        except Exception:
            return ""

    def _readsb_has_native_rtlsdr(self, help_text: str) -> bool:
        if not help_text:
            return True
        return "rtlsdr" in help_text.lower()

    def _build_decoder_cmd(
        self, name: str, binary: str, beast_port: int, help_text: str, use_ifile: bool = False
    ) -> List[str]:
        cmd: List[str] = [binary]
        if use_ifile:
            cmd.extend(["--device-type", "ifile", "--ifile", "-", "--iformat", "UC8"])
        elif name == "readsb":
            if (not help_text) or ("--device-type" in help_text):
                cmd.extend(["--device-type", "rtlsdr"])
        if (not help_text) or ("--net" in help_text):
            cmd.append("--net")
        if (not help_text) or ("--net-bo-port" in help_text):
            cmd.extend(["--net-bo-port", str(beast_port)])
        if (not help_text) or ("--write-json" in help_text):
            cmd.extend(["--write-json", str(self._json_dir)])
        if (not help_text) or ("--quiet" in help_text):
            cmd.append("--quiet")
        return cmd

    def _format_exit_error(self, name: str, rc: int, tail: str, sdr_hook_enabled: bool) -> str:
        low = tail.lower()
        hint = ""
        if any(k in low for k in ("not recognized", "unknown device type", "unsupported sdr")):
            hint = " — install rtl-sdr (sudo apt install rtl-sdr) for automatic rtl_sdr|readsb pipeline"
        elif any(k in low for k in ("no supported", "no such device", "rtlsdr_open", "found 0 device", "no supported devices")):
            if shutil.which("aiov2_ctl") and not sdr_hook_enabled:
                hint = " — enable 'AIO v2 SDR Power Hook' in Web UI -> Data Sources"
            else:
                hint = " — check RTL-SDR power rail (aiov2_ctl SDR on) & USB connection"
        elif any(k in low for k in ("usb_claim_interface", "resource busy", "busy", "error -6", "could not open")):
            hint = " — RTL-SDR busy (stop background service: sudo systemctl disable --now readsb)"
        elif any(k in low for k in ("permission", "access denied", "error -3")):
            hint = " — USB permission denied (check /etc/udev/rules.d/20-rtlsdr.rules)"
        detail = f": {tail}" if tail else ""
        return f"{name} exited ({rc}){detail}{hint}"

    def is_running(self) -> bool:
        if self._proc is None or self._proc.poll() is not None:
            return False
        if self._sdr_proc is not None and self._sdr_proc.poll() is not None:
            return False
        return True

    def is_starting(self) -> bool:
        return self.is_running() and (time.time() - self.started_at < 4.0)

    def _terminate_proc(self, proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass

    def check_alive(self, sdr_hook_enabled: bool = True) -> bool:
        if self._proc is None:
            return False
        rc_dec = self._proc.poll()
        rc_sdr = self._sdr_proc.poll() if self._sdr_proc is not None else None
        if rc_dec is None and rc_sdr is None:
            return True
        failed_name = "rtl_sdr" if (rc_sdr is not None and rc_dec is None) else (self.active_binary or "readsb")
        failed_rc = rc_sdr if (rc_sdr is not None and rc_dec is None) else (rc_dec if rc_dec is not None else 1)
        self._terminate_proc(self._sdr_proc)
        self._terminate_proc(self._proc)
        self._sdr_proc = None
        self._proc = None
        self._close_log()
        tail = self._read_error_tail()
        self.last_error = self._format_exit_error(failed_name, int(failed_rc), tail, sdr_hook_enabled)
        return False

    def _close_log(self) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None

    def _prepare_log_and_dir(self) -> None:
        self._json_dir.mkdir(parents=True, exist_ok=True)
        try:
            old_json = Path(self.json_file_path)
            if old_json.exists():
                old_json.unlink()
        except Exception:
            pass
        self._close_log()
        self._log_fh = self._log_path.open("w", encoding="utf-8")

    def _wait_for_startup(
        self, label: str, beast_port: int, feed_type: str, sdr_hook_enabled: bool
    ) -> Tuple[bool, str]:
        deadline = time.time() + 2.4
        port_ready = False
        while time.time() < deadline:
            if not self.check_alive(sdr_hook_enabled=sdr_hook_enabled):
                return False, self.last_error
            if not port_ready and self._port_open("127.0.0.1", beast_port):
                port_ready = True
                if feed_type == "beast":
                    break
            if feed_type == "json" and os.path.exists(self.json_file_path):
                break
            time.sleep(0.15)
        if not self.check_alive(sdr_hook_enabled=sdr_hook_enabled):
            return False, self.last_error
        return True, f"Started on-demand {label} (Beast :{beast_port})"

    def _launch_rtl_ifile_pipeline(
        self,
        readsb_bin: str,
        help_text: str,
        beast_port: int,
        feed_type: str,
        sdr_hook_enabled: bool,
    ) -> Tuple[bool, str]:
        _, rtl_bin = self._find_binary(("rtl_sdr",))
        if not rtl_bin:
            self.last_error = (
                "Installed readsb lacks native rtlsdr — install rtl-sdr "
                "(sudo apt install rtl-sdr) for automatic rtl_sdr | readsb pipeline"
            )
            return False, self.last_error
        try:
            self._prepare_log_and_dir()
            sdr_cmd = [rtl_bin, "-f", "1090000000", "-s", "2400000", "-"]
            dec_cmd = self._build_decoder_cmd("readsb", readsb_bin, beast_port, help_text, use_ifile=True)
            self.active_binary = "rtl_sdr|readsb"
            self.started_at = time.time()
            self._sdr_proc = subprocess.Popen(
                sdr_cmd,
                stdout=subprocess.PIPE,
                stderr=self._log_fh,
                start_new_session=True,
            )
            self._proc = subprocess.Popen(
                dec_cmd,
                stdin=self._sdr_proc.stdout,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            if self._sdr_proc.stdout is not None:
                try:
                    self._sdr_proc.stdout.close()
                except Exception:
                    pass
            return self._wait_for_startup("rtl_sdr | readsb", beast_port, feed_type, sdr_hook_enabled)
        except Exception as exc:
            self.stop()
            self.last_error = f"Failed to launch rtl_sdr|readsb pipeline: {exc}"
            return False, self.last_error

    def ensure_running(
        self,
        beast_host: str,
        beast_port: int,
        json_url: str,
        feed_type: str,
        sdr_hook_enabled: bool = True,
    ) -> Tuple[bool, str]:
        self.last_error = ""
        if self.check_alive(sdr_hook_enabled=sdr_hook_enabled):
            return True, ""

        is_local_beast = beast_host in ("127.0.0.1", "localhost", "::1")
        beast_already_open = is_local_beast and self._port_open("127.0.0.1", beast_port)
        if feed_type == "beast" and beast_already_open:
            return True, f"Using active local Beast feed (:{beast_port})"

        if feed_type == "json":
            if json_url.startswith(("http://127.0.0.1", "http://localhost")):
                try:
                    p = urllib.parse.urlparse(json_url)
                    if self._port_open("127.0.0.1", p.port or 80):
                        return True, ""
                except Exception:
                    pass
            if any(
                os.path.exists(p)
                for p in (
                    "/run/readsb/aircraft.json",
                    "/run/dump1090-fa/aircraft.json",
                    "/run/dump1090-mutability/aircraft.json",
                )
            ):
                return True, ""
            if beast_already_open:
                self.last_error = (
                    f"Beast TCP :{beast_port} is already active (JSON :8080 unavailable) "
                    "— switch Local Feed Protocol to Mode-S Beast TCP in Web UI -> Data Sources"
                )
                return False, self.last_error

        name, binary = self._find_decoder_binary()
        if not name or not binary:
            self.last_error = "No readsb/dump1090 binary found — install via: sudo apt install readsb rtl-sdr"
            return False, self.last_error

        help_text = self._probe_help(binary)

        # Debian 13 / Parrot 7.5 APT readsb is built without native rtlsdr support -> use rtl_sdr | readsb ifile
        if name == "readsb" and not self._readsb_has_native_rtlsdr(help_text):
            return self._launch_rtl_ifile_pipeline(binary, help_text, beast_port, feed_type, sdr_hook_enabled)

        try:
            self._prepare_log_and_dir()
            cmd = self._build_decoder_cmd(name, binary, beast_port, help_text, use_ifile=False)
            self.active_binary = name
            self.started_at = time.time()
            self._proc = subprocess.Popen(
                cmd,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            ok, msg = self._wait_for_startup(name, beast_port, feed_type, sdr_hook_enabled)
            if not ok and name == "readsb":
                low = (self.last_error or "").lower()
                if any(k in low for k in ("not recognized", "unknown device type", "unsupported sdr")):
                    return self._launch_rtl_ifile_pipeline(
                        binary, help_text, beast_port, feed_type, sdr_hook_enabled
                    )
            return ok, msg
        except Exception as exc:
            self.stop()
            self.last_error = f"Failed to launch {name}: {exc}"
            return False, self.last_error

    def stop(self) -> None:
        self._terminate_proc(self._sdr_proc)
        self._terminate_proc(self._proc)
        self._sdr_proc = None
        self._proc = None
        self._close_log()
        self.last_error = ""
        self.started_at = 0.0



# --- Pure-Python Mode-S Beast TCP Decoder (DF17/DF18 ADS-B) ---

ADS_B_CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"


def _cpr_nl(lat: float) -> int:
    if abs(lat) >= 87.0:
        return 1
    nz = 15.0
    a = 1.0 - math.cos(math.pi / (2.0 * nz))
    b = math.cos(math.radians(lat)) ** 2
    if b <= 0.0:
        return 1
    try:
        return max(1, int(math.floor(2.0 * math.pi / math.acos(1.0 - a / b))))
    except ValueError:
        return 1


def _decode_cpr_local(
    ref_lat: float, ref_lon: float, cpr_lat: int, cpr_lon: int, is_odd: bool
) -> Optional[Tuple[float, float]]:
    dlat = 360.0 / (59.0 if is_odd else 60.0)
    lat_frac = cpr_lat / 131072.0
    j = math.floor(ref_lat / dlat) + math.floor(0.5 + ((ref_lat % dlat) / dlat) - lat_frac)
    lat = dlat * (j + lat_frac)
    if lat < -90.0 or lat > 90.0:
        return None
    nl = max(1, _cpr_nl(lat) - (1 if is_odd else 0))
    dlon = 360.0 / nl
    lon_frac = cpr_lon / 131072.0
    m = math.floor(ref_lon / dlon) + math.floor(0.5 + ((ref_lon % dlon) / dlon) - lon_frac)
    lon = dlon * (m + lon_frac)
    if lon > 180.0:
        lon -= 360.0
    elif lon < -180.0:
        lon += 360.0
    return lat, lon


class BeastTcpReader:
    """Reads Mode-S Beast binary stream (port 30005) on a background thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._aircraft: Dict[str, Aircraft] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._host = "127.0.0.1"
        self._port = 30005
        self._ref_lat = 50.0379
        self._ref_lon = 8.5622
        self.connected = False
        self.status = "Beast disconnected"

    def start(self, host: str, port: int, ref_lat: float, ref_lon: float) -> None:
        self.stop()
        self._host = host
        self._port = port
        self._ref_lat = ref_lat
        self._ref_lon = ref_lon
        self.connected = False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def update_reference(self, ref_lat: float, ref_lon: float) -> None:
        self._ref_lat = ref_lat
        self._ref_lon = ref_lon

    def stop(self) -> None:
        self._stop.set()
        self.connected = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def snapshot(self) -> List[Aircraft]:
        now = time.time()
        with self._lock:
            stale = [k for k, v in self._aircraft.items() if now - v.last_seen > 60.0]
            for k in stale:
                del self._aircraft[k]
            return [ac for ac in self._aircraft.values() if ac.lat != 0.0 or ac.lon != 0.0]

    def _run(self) -> None:
        while not self._stop.is_set():
            sock: Optional[socket.socket] = None
            try:
                self.connected = False
                self.status = f"Connecting Beast {self._host}:{self._port}..."
                sock = socket.create_connection((self._host, self._port), timeout=4.0)
                sock.settimeout(2.0)
                self.connected = True
                self.status = f"Beast active ({self._host}:{self._port})"
                buf = bytearray()
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        self._parse_buffer(buf)
                    except socket.timeout:
                        continue
            except Exception as exc:
                self.connected = False
                self.status = f"Beast offline ({self._host}:{self._port}): {exc}"
                time.sleep(2.5)
            finally:
                self.connected = False
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass

    def _parse_buffer(self, buf: bytearray) -> None:
        while True:
            idx = buf.find(0x1A)
            if idx < 0:
                buf.clear()
                return
            if idx > 0:
                del buf[:idx]
            if len(buf) < 2:
                return
            msg_type = buf[1]
            payload_len = {0x31: 2, 0x32: 7, 0x33: 14}.get(msg_type)
            if payload_len is None:
                del buf[:2]
                continue
            needed = 7 + payload_len
            raw = bytearray()
            pos = 2
            while len(raw) < needed and pos < len(buf):
                b = buf[pos]
                if b == 0x1A:
                    if pos + 1 >= len(buf):
                        return
                    if buf[pos + 1] == 0x1A:
                        raw.append(0x1A)
                        pos += 2
                    else:
                        del buf[:pos]
                        raw.clear()
                        break
                else:
                    raw.append(b)
                    pos += 1
            if len(raw) < needed:
                return
            del buf[:pos]
            if msg_type == 0x33:
                signal_byte = raw[6]
                msg = bytes(raw[7:21])
                self._decode_df17(msg, signal_byte)

    def _decode_df17(self, msg: bytes, signal_byte: int) -> None:
        df = (msg[0] >> 3) & 0x1F
        if df not in (17, 18):
            return
        icao = f"{msg[1]:02X}{msg[2]:02X}{msg[3]:02X}"
        me = msg[4:11]
        tc = (me[0] >> 3) & 0x1F
        rssi = round(20.0 * math.log10(max(1, signal_byte) / 255.0), 1)
        now = time.time()

        with self._lock:
            ac = self._aircraft.get(icao)
            if ac is None:
                ac = Aircraft(icao=icao, source="LOCAL-SDR")
                self._aircraft[icao] = ac
            ac.last_seen = now
            ac.rssi_db = rssi

            if 1 <= tc <= 4:
                cat_grp = {1: "D", 2: "C", 3: "B", 4: "A"}[tc]
                cat_sub = me[0] & 0x07
                if cat_sub > 0:
                    ac.category = f"{cat_grp}{cat_sub}"
                bits = int.from_bytes(me[1:7], "big")
                chars = [ADS_B_CHARSET[(bits >> shift) & 0x3F] for shift in range(42, -1, -6)]
                cs = "".join(chars).replace("#", "").strip()
                if cs:
                    ac.callsign = cs

            elif 9 <= tc <= 18:
                alt_code = ((me[1] << 4) | (me[2] >> 4)) & 0x0FFF
                if (alt_code >> 4) & 1:
                    n = ((alt_code & 0xFE0) >> 1) | (alt_code & 0x0F)
                    ac.alt_ft = max(0, n * 25 - 1000)
                is_odd = bool((me[2] >> 2) & 1)
                cpr_lat = ((me[2] & 0x03) << 15) | (me[3] << 7) | (me[4] >> 1)
                cpr_lon = ((me[4] & 0x01) << 16) | (me[5] << 8) | me[6]
                pos = _decode_cpr_local(self._ref_lat, self._ref_lon, cpr_lat, cpr_lon, is_odd)
                if pos:
                    lat, lon = pos
                    dist, brg = compute_distance_bearing(self._ref_lat, self._ref_lon, lat, lon)
                    if dist <= 260.0:
                        if ac.lat != 0.0 and (abs(ac.lat - lat) > 0.0005 or abs(ac.lon - lon) > 0.0005):
                            ac.trail.append((ac.lat, ac.lon))
                            if len(ac.trail) > 18:
                                ac.trail = ac.trail[-18:]
                        ac.lat, ac.lon = lat, lon
                        ac.distance_nm, ac.bearing_deg = dist, brg

            elif tc == 19:
                subtype = me[0] & 0x07
                if subtype in (1, 2):
                    ew_dir = (me[1] >> 2) & 1
                    ew_vel = (((me[1] & 0x03) << 8) | me[2]) - 1
                    ns_dir = (me[3] >> 7) & 1
                    ns_vel = (((me[3] & 0x7F) << 3) | (me[4] >> 5)) - 1
                    if ew_vel >= 0 and ns_vel >= 0:
                        vx = -ew_vel if ew_dir else ew_vel
                        vy = -ns_vel if ns_dir else ns_vel
                        scale = 4.0 if subtype == 2 else 1.0
                        ac.speed_kt = round(math.hypot(vx, vy) * scale, 1)
                        ac.heading_deg = (math.degrees(math.atan2(vx, vy)) + 360.0) % 360.0
                    vr_sign = (me[4] >> 3) & 1
                    vr_val = (((me[4] & 0x07) << 6) | (me[5] >> 2)) - 1
                    if vr_val >= 0:
                        ac.vertical_rate_fpm = (-vr_val if vr_sign else vr_val) * 64


class DemoTrafficSimulator:
    """Built-in demo traffic simulator for offline testing without Wi-Fi or SDR."""

    SEEDS = [
        ("3C6444", "DLH401", "D-ABYA", "B748", 14.5, 249, 4800, 195, 69, -750, "1000", 0.0),
        ("3C66A1", "DLH118", "D-AINB", "A20N", 8.2, 64, 6400, 245, 42, 1950, "2412", 0.0),
        ("44019A", "AUA211", "OE-LBO", "A320", 26.4, 118, 18500, 340, 294, -1200, "1000", 0.0),
        ("4B1805", "SWR107", "HB-JCA", "BCS3", 34.0, 185, 24200, 392, 12, 0, "5211", 0.0),
        ("40768F", "BAW904", "G-TTNG", "A20N", 41.2, 292, 35000, 458, 114, 0, "4421", 0.0),
        ("394A01", "AFR1318", "F-HZUC", "BCS3", 31.8, 235, 28000, 412, 58, -650, "1000", 0.0),
        ("484F72", "KLM1765", "PH-EXV", "E75L", 22.1, 325, 13200, 298, 146, -1100, "6234", 0.0),
        ("3C4B28", "CFG204", "D-ANRA", "A339", 54.0, 204, 37000, 476, 208, 350, "1000", 0.0),
        ("A2C419", "UAL944", "N27901", "B788", 76.5, 304, 39000, 492, 121, 0, "2145", 0.0),
        ("89643C", "UAE045", "A6-EUN", "A388", 62.4, 132, 36000, 484, 314, 0, "1000", 0.0),
        ("4CA9D2", "RYR8814", "EI-HEN", "B38M", 45.8, 28, 31000, 438, 204, 0, "5410", 0.0),
        ("3C70C5", "GEC8412", "D-ALFA", "B77L", 18.9, 158, 9800, 268, 162, 1650, "1000", 0.0),
        ("3D1A94", "D-EKLB", "D-EKLB", "C172", 11.4, 352, 3200, 108, 95, 0, "7000", 0.45),
        ("3E8810", "CHX02", "D-HBYH", "EC35", 6.8, 194, 1900, 124, 340, 150, "0021", 0.0),
        ("4BB148", "THY1587", "TC-JSL", "A321", 88.0, 112, 34000, 446, 298, 0, "1000", 0.0),
        ("4787D2", "SAS635", "LN-RGL", "A20N", 68.2, 14, 33000, 441, 192, -400, "3522", 0.0),
    ]

    def __init__(self, center_lat: float, center_lon: float) -> None:
        self.aircraft: List[Aircraft] = []
        self.turn_rates: Dict[str, float] = {}
        self.tick = 0
        self.reset(center_lat, center_lon)

    def reset(self, center_lat: float, center_lon: float) -> None:
        self.aircraft.clear()
        self.turn_rates.clear()
        now = time.time()
        for seed in self.SEEDS:
            icao, cs, reg, ac_type, dist, brg, alt, spd, hdg, vr, sqk, turn = seed
            lat, lon = offset_latlon(center_lat, center_lon, dist, brg)
            d, b = compute_distance_bearing(center_lat, center_lon, lat, lon)
            trail: List[Tuple[float, float]] = []
            rev = (hdg + 180.0) % 360.0
            step_nm = (spd / 3600.0) * 6.0
            for i in range(10, 0, -1):
                trail.append(offset_latlon(lat, lon, step_nm * i, rev))
            self.aircraft.append(
                Aircraft(
                    icao=icao, callsign=cs, registration=reg, aircraft_type=ac_type,
                    lat=lat, lon=lon, alt_ft=alt, speed_kt=spd, heading_deg=hdg,
                    vertical_rate_fpm=vr, squawk=sqk, distance_nm=d, bearing_deg=b,
                    last_seen=now, source="DEMO", trail=trail,
                )
            )
            self.turn_rates[icao] = turn

    def step(self, center_lat: float, center_lon: float, dt: float = 1.0) -> List[Aircraft]:
        self.tick += 1
        now = time.time()
        for ac in self.aircraft:
            ac.heading_deg = (ac.heading_deg + self.turn_rates.get(ac.icao, 0.0) * dt) % 360.0
            step_nm = (ac.speed_kt / 3600.0) * dt
            n_lat, n_lon = offset_latlon(ac.lat, ac.lon, step_nm, ac.heading_deg)
            alt = ac.alt_ft + int((ac.vertical_rate_fpm / 60.0) * dt)
            if alt < 1500 and ac.vertical_rate_fpm < 0:
                alt = 1500
                ac.vertical_rate_fpm = 1500
            elif alt > 41000 and ac.vertical_rate_fpm > 0:
                alt = 41000
                ac.vertical_rate_fpm = 0
            d, b = compute_distance_bearing(center_lat, center_lon, n_lat, n_lon)
            if d > 185.0:
                n_lat, n_lon = offset_latlon(center_lat, center_lon, 150.0, (b + 180.0) % 360.0)
                d, b = compute_distance_bearing(center_lat, center_lon, n_lat, n_lon)
                ac.trail.clear()
            elif self.tick % 4 == 0:
                ac.trail.append((ac.lat, ac.lon))
                if len(ac.trail) > 18:
                    ac.trail = ac.trail[-18:]
            ac.lat, ac.lon = n_lat, n_lon
            ac.alt_ft = alt
            ac.distance_nm, ac.bearing_deg = d, b
            ac.last_seen = now
        return list(self.aircraft)


def fetch_json_url(url: str, timeout: float = 5.0) -> Dict[str, Any]:
    headers = {"User-Agent": "uConsole-ADSB-Radar/1.1 (+https://github.com/MajorFinding/uconsole-adsb-radar)"}
    if requests is not None:
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return json.loads(fh.read().decode("utf-8"))


def fetch_text_url(url: str, timeout: float = 5.0) -> str:
    headers = {"User-Agent": "uConsole-ADSB-Radar/1.2 (+https://github.com/MajorFinding/uconsole-adsb-radar)"}
    if requests is not None:
        resp = requests.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.text
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return fh.read().decode("utf-8", errors="replace")


def resolve_weather_icao(cfg: Dict[str, Any]) -> str:
    explicit = re.sub(r"[^A-Z0-9]", "", str(cfg.get("weather_icao", "")).upper())
    if len(explicit) == 4:
        return explicit
    lbl = str(cfg.get("center_label", "")).strip().upper()
    if re.fullmatch(r"[A-Z]{4}", lbl):
        return lbl
    airports = cfg.get("airports") or []
    if airports:
        c_lat = float(cfg.get("center_lat", 50.0379))
        c_lon = float(cfg.get("center_lon", 8.5622))
        best = min(
            airports,
            key=lambda a: compute_distance_bearing(c_lat, c_lon, float(a["lat"]), float(a["lon"]))[0],
        )
        return str(best["icao"]).upper()[:4]
    return "EDDF"


def _parse_raw_metar(icao: str, raw: str) -> Dict[str, Any]:
    raw_clean = " ".join(raw.strip().split())
    wdir: Any = None
    wspd: Optional[int] = None
    wgst: Optional[int] = None
    m_wind = re.search(r"\b(VRB|\d{3})(\d{2,3})(?:G(\d{2,3}))?KT\b", raw_clean)
    if m_wind:
        wdir = "VRB" if m_wind.group(1) == "VRB" else int(m_wind.group(1))
        wspd = int(m_wind.group(2))
        wgst = int(m_wind.group(3)) if m_wind.group(3) else None
    temp_c: Optional[int] = None
    dewp_c: Optional[int] = None
    m_temp = re.search(r"\b(M?\d{2})/(M?\d{2})\b", raw_clean)
    if m_temp:
        t_s, d_s = m_temp.group(1), m_temp.group(2)
        temp_c = -int(t_s[1:]) if t_s.startswith("M") else int(t_s)
        dewp_c = -int(d_s[1:]) if d_s.startswith("M") else int(d_s)
    qnh: Optional[int] = None
    m_qnh = re.search(r"\bQ(\d{4})\b", raw_clean)
    if m_qnh:
        qnh = int(m_qnh.group(1))
    else:
        m_alt = re.search(r"\bA(\d{4})\b", raw_clean)
        if m_alt:
            qnh = int(round((int(m_alt.group(1)) / 100.0) * 33.8639))
    sky = "CAVOK" if "CAVOK" in raw_clean else "CLR"
    m_cld = re.findall(r"\b(FEW|SCT|BKN|OVC|VV)(\d{3})\b", raw_clean)
    if m_cld:
        sky = f"{m_cld[-1][0]}{m_cld[-1][1]}"
    flt_cat = "VFR"
    if any(c in ("BKN", "OVC", "VV") and int(h) < 5 for c, h in m_cld):
        flt_cat = "LIFR"
    elif any(c in ("BKN", "OVC", "VV") and int(h) < 10 for c, h in m_cld):
        flt_cat = "IFR"
    elif any(c in ("BKN", "OVC") and int(h) <= 30 for c, h in m_cld):
        flt_cat = "MVFR"
    return {
        "icao": icao,
        "flight_category": flt_cat,
        "wind_dir": wdir,
        "wind_kt": wspd,
        "wind_gust_kt": wgst,
        "temp_c": temp_c,
        "dewpoint_c": dewp_c,
        "qnh_hpa": qnh,
        "sky": sky,
        "raw": raw_clean,
    }


def fetch_airport_metar(icao: str) -> Optional[Dict[str, Any]]:
    clean = re.sub(r"[^A-Z0-9]", "", icao.upper())[:4]
    if len(clean) != 4:
        return None
    # 1. NOAA AviationWeather.gov open JSON API (no API key)
    try:
        url = f"https://aviationweather.gov/api/data/metar?ids={urllib.parse.quote(clean)}&format=json"
        data = fetch_json_url(url, timeout=5.0)
        if isinstance(data, list) and data and isinstance(data[0], dict):
            item = data[0]
            raw_ob = str(item.get("rawOb") or "").strip()
            parsed = _parse_raw_metar(clean, raw_ob) if raw_ob else {"icao": clean, "raw": clean}
            if item.get("fltCat"):
                parsed["flight_category"] = str(item["fltCat"]).upper()
            if item.get("wdir") is not None:
                parsed["wind_dir"] = item["wdir"]
            if isinstance(item.get("wspd"), (int, float)):
                parsed["wind_kt"] = int(round(float(item["wspd"])))
            if isinstance(item.get("wgst"), (int, float)):
                parsed["wind_gust_kt"] = int(round(float(item["wgst"])))
            if isinstance(item.get("temp"), (int, float)):
                parsed["temp_c"] = int(round(float(item["temp"])))
            if isinstance(item.get("dewp"), (int, float)):
                parsed["dewpoint_c"] = int(round(float(item["dewp"])))
            if isinstance(item.get("altim"), (int, float)):
                parsed["qnh_hpa"] = int(round(float(item["altim"])))
            return parsed
    except Exception:
        pass
    # 2. VATSIM plain-text METAR fallback
    try:
        txt = fetch_text_url(
            f"https://metar.vatsim.net/metar.php?id={urllib.parse.quote(clean)}", timeout=4.5
        ).strip()
        if txt and clean in txt.upper():
            return _parse_raw_metar(clean, txt.splitlines()[0])
    except Exception:
        pass
    return None


def query_gpsd_once(
    host: str = "127.0.0.1", port: int = 2947, timeout: float = 3.0
) -> Tuple[Optional[Tuple[float, float]], str]:
    """Queries a single 2D/3D fix from gpsd (localhost:2947) with mode & satellite diagnostics."""
    sock: Optional[socket.socket] = None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        sock.sendall(b'?WATCH={"enable":true,"json":true}\n')
        deadline = time.time() + timeout
        buf = ""
        last_mode: Optional[int] = None
        sats_used = 0
        sats_vis = 0
        while time.time() < deadline:
            chunk = sock.recv(4096).decode("utf-8", errors="ignore")
            if not chunk:
                break
            buf += chunk
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                cls = obj.get("class")
                if cls == "SKY":
                    sats = obj.get("satellites")
                    if isinstance(sats, list):
                        sats_vis = len(sats)
                        sats_used = sum(1 for s in sats if isinstance(s, dict) and s.get("used"))
                elif cls == "TPV":
                    mode_v = int(obj.get("mode", 0) or 0)
                    last_mode = mode_v
                    if mode_v >= 2:
                        lat = obj.get("lat")
                        lon = obj.get("lon")
                        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                            mode_txt = "3D" if mode_v >= 3 else "2D"
                            sat_txt = f" · {sats_used}/{sats_vis} sats" if sats_vis else ""
                            return (float(lat), float(lon)), f"gpsd {mode_txt} Fix ({lat:.5f}, {lon:.5f}{sat_txt})"
        sat_note = f", sats {sats_used}/{sats_vis}" if sats_vis else ""
        mode_note = f"mode {last_mode}" if last_mode is not None else "no TPV yet"
        return None, f"gpsd connected ({mode_note}{sat_note}) — waiting for satellite fix"
    except Exception as exc:
        return None, f"gpsd unavailable ({host}:{port}): {exc}"
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass


def _parse_nmea_coord(val: str, hemi: str) -> Optional[float]:
    if not val or "." not in val:
        return None
    try:
        dot = val.index(".")
        deg_len = dot - 2
        if deg_len < 1:
            return None
        deg = float(val[:deg_len])
        mins = float(val[deg_len:])
        out = deg + mins / 60.0
        if hemi in ("S", "W"):
            out = -out
        return out
    except Exception:
        return None


def _query_nmea_serial_once(timeout: float = 3.5) -> Tuple[Optional[Tuple[float, float]], str]:
    """Direct NMEA fallback on uConsole AIO v2 UART (/dev/serial0, /dev/ttyAMA0, /dev/ttyACM0)."""
    candidates = ["/dev/serial0", "/dev/ttyAMA0", "/dev/ttyS0", "/dev/ttyACM0", "/dev/ttyUSB0"]
    last_err = "No NMEA UART/USB GPS device found"
    for dev in candidates:
        if not os.path.exists(dev):
            continue
        try:
            stty = shutil.which("stty")
            if stty:
                subprocess.run(
                    [stty, "-F", dev, "9600", "raw", "-echo"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
            fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
            try:
                deadline = time.time() + timeout
                buf = ""
                saw_nmea = False
                nmea_sats = 0
                nmea_sentences = 0
                while time.time() < deadline:
                    try:
                        chunk = os.read(fd, 512).decode("ascii", errors="ignore")
                    except BlockingIOError:
                        time.sleep(0.1)
                        continue
                    if not chunk:
                        time.sleep(0.1)
                        continue
                    buf += chunk
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line.startswith("$"):
                            continue
                        saw_nmea = True
                        nmea_sentences += 1
                        parts = line.split("*")
                        fields = parts[0].split(",")
                        talker = fields[0][3:] if len(fields[0]) >= 6 else ""
                        if talker == "GGA" and len(fields) >= 8:
                            try:
                                if fields[7].isdigit():
                                    nmea_sats = max(nmea_sats, int(fields[7]))
                            except Exception:
                                pass
                            if fields[6] not in ("", "0"):
                                lat = _parse_nmea_coord(fields[2], fields[3])
                                lon = _parse_nmea_coord(fields[4], fields[5])
                                if lat is not None and lon is not None:
                                    sat_s = f" · {nmea_sats} sats" if nmea_sats else ""
                                    return (lat, lon), f"NMEA Fix via {dev} ({lat:.5f}, {lon:.5f}{sat_s})"
                        elif talker == "GSV" and len(fields) >= 4:
                            try:
                                if fields[3].isdigit():
                                    nmea_sats = max(nmea_sats, int(fields[3]))
                            except Exception:
                                pass
                        elif talker == "RMC" and len(fields) >= 7 and fields[2] == "A":
                            lat = _parse_nmea_coord(fields[3], fields[4])
                            lon = _parse_nmea_coord(fields[5], fields[6])
                            if lat is not None and lon is not None:
                                sat_s = f" · {nmea_sats} sats" if nmea_sats else ""
                                return (lat, lon), f"NMEA Fix via {dev} ({lat:.5f}, {lon:.5f}{sat_s})"
                if saw_nmea:
                    sat_s = f" · {nmea_sats} sats in view" if nmea_sats else ""
                    return (
                        None,
                        f"GPS active on {dev} ({nmea_sentences} NMEA msgs{sat_s}) — waiting for satellite fix",
                    )
                last_err = f"{dev} open, no NMEA data received (check GPS rail / baud rate)"
            finally:
                os.close(fd)
        except Exception as exc:
            last_err = f"{dev}: {exc}"
    return None, last_err


def query_uconsole_gps(
    aio: Optional["AioV2Controller"] = None,
    allow_rail_hook: bool = True,
    status_cb: Optional[Callable[[str], None]] = None,
) -> Tuple[Optional[Tuple[float, float]], str]:
    """Queries uConsole AIO v2 GPS: optional aiov2_ctl GPS on (+2s), Polkit gpsd start, gpsd JSON, NMEA fallback."""
    def _emit(text: str) -> None:
        if status_cb is not None:
            try:
                status_cb(text)
            except Exception:
                pass

    if aio is not None and allow_rail_hook and not aio.gps_turned_on_by_app:
        _emit("Enabling AIO v2 GPS power rail (aiov2_ctl GPS on + 2.0s wait)...")
        ok_rail, rail_msg = aio.set_gps(True, True)
        if rail_msg:
            _emit(rail_msg)
        elif not ok_rail:
            _emit("aiov2_ctl not found — probing gpsd & UART directly")
    elif aio is not None and aio.gps_turned_on_by_app:
        _emit("AIO v2 GPS power rail already ON")
    elif not allow_rail_hook:
        _emit("AIO v2 GPS rail hook disabled — probing gpsd & UART directly")

    _emit("Querying gpsd (127.0.0.1:2947)...")
    pos, msg = query_gpsd_once(timeout=2.5)
    if pos:
        _emit(msg)
        return pos, msg
    _emit(msg)

    if allow_rail_hook and "unavailable" in msg.lower():
        systemctl = shutil.which("systemctl")
        if systemctl:
            _emit("Starting gpsd.socket / gpsd.service (Polkit, no sudo)...")
            try:
                subprocess.run(
                    [systemctl, "--no-ask-password", "start", "gpsd.socket", "gpsd.service"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.5,
                )
                time.sleep(0.8)
            except Exception as exc:
                _emit(f"systemctl start gpsd note: {exc}")
            pos2, msg2 = query_gpsd_once(timeout=2.5)
            if pos2:
                _emit(msg2)
                return pos2, msg2
            _emit(msg2)
            msg = msg2

    _emit("Checking direct NMEA UART (/dev/serial0, /dev/ttyAMA0, /dev/ttyACM0)...")
    nmea_pos, nmea_msg = _query_nmea_serial_once(timeout=3.0)
    _emit(nmea_msg)
    if nmea_pos:
        return nmea_pos, nmea_msg
    if "waiting for satellite fix" in nmea_msg.lower():
        return None, nmea_msg
    return None, f"{msg} | NMEA: {nmea_msg}"


class DataFetcherSignals(QObject):
    data_ready = pyqtSignal(list, str)
    error_occurred = pyqtSignal(str)
    gps_ready = pyqtSignal(object, str)
    weather_ready = pyqtSignal(object)
    web_config_updated = pyqtSignal(dict)
    tile_ready = pyqtSignal()



class RadarScopeWidget(QWidget):
    """Circular ATC Radar Scope (700x720 px) rendered with QPainter."""

    aircraft_selected = pyqtSignal(str)
    zoom_requested = pyqtSignal(int)
    center_panned = pyqtSignal(float, float, bool)

    SCOPE_W = 700
    SCOPE_H = 720
    CX = 350.0
    CY = 360.0
    RADIUS = 302.0

    def __init__(
        self,
        tile_provider: Optional["TileProvider"] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SCOPE_W, self.SCOPE_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self.tile_provider = tile_provider
        self._tile_pixmaps: Dict[Tuple[str, int, int, int], Optional[QPixmap]] = {}
        self._tile_pending: set = set()
        self._panning: bool = False
        self._pan_start_x: float = 0.0
        self._pan_start_y: float = 0.0
        self._pan_start_lat: float = 50.0379
        self._pan_start_lon: float = 8.5622

        self.aircraft: List[Aircraft] = []
        self.airports: List[Dict[str, Any]] = default_airports()
        self.selected_icao: Optional[str] = None
        self.range_nm: float = 50.0
        self.custom_rings_enabled: bool = False
        self.custom_rings: List[float] = [1.0, 2.0, 3.0, 4.0]
        self.theme: Dict[str, str] = THEMES["atc-green"]
        self.language: str = "en"
        self.label_mode: str = "full"
        self.units: str = "aviation"
        self.font_size_offset: int = 3
        self.center_lat: float = 50.0379
        self.center_lon: float = 8.5622
        self.center_label: str = "EDDF"
        self.show_airports: bool = True
        self.show_coastlines: bool = True
        self.show_sweep: bool = True
        self.show_map_underlay: bool = False
        self.map_opacity: int = 45
        self.map_style: str = "dark-atc"
        self.sweep_angle: float = 0.0
        self.last_update_ts: float = time.time()
        self.cursor_info: Optional[Tuple[float, float]] = None

        self._sweep_timer = QTimer(self)
        self._sweep_timer.timeout.connect(self._advance_sweep)
        self._sweep_timer.start(40)

    def clear_tile_cache(self) -> None:
        self._tile_pixmaps.clear()
        self._tile_pending.clear()

    def _on_tile_ready(self) -> None:
        self.update()

    def _style_tile_pixmap(self, raw_bytes: bytes, style: str) -> Optional[QPixmap]:
        img = QImage()
        if not img.loadFromData(raw_bytes):
            return None
        if style == "dark-atc":
            img = img.convertToFormat(QImage.Format.Format_ARGB32)
            # Fast dark-ATC tone pass using Qt's native invert + grayscale/contrast overlay
            img.invertPixels(QImage.InvertMode.InvertRgb)
            dark_img = QImage(img.size(), QImage.Format.Format_ARGB32)
            dark_img.fill(QColor(4, 14, 10, 255))
            p = QPainter(dark_img)
            p.setOpacity(0.72)
            p.drawImage(0, 0, img)
            tint = QColor(self.theme["bg_scope"])
            tint.setAlpha(115)
            p.setOpacity(1.0)
            p.fillRect(dark_img.rect(), tint)
            p.end()
            return QPixmap.fromImage(dark_img)
        return QPixmap.fromImage(img)

    def _request_tile_async(self, z: int, x: int, y: int, style: str, signal_cb: Optional[Callable[[], None]]) -> None:
        key = (style, z, x, y)
        if key in self._tile_pending or self.tile_provider is None:
            return
        self._tile_pending.add(key)

        def _worker() -> None:
            raw = self.tile_provider.get_tile(z, x, y) if self.tile_provider else None
            # Store raw bytes or None; convert to QPixmap lazily on GUI thread
            self._tile_raw_cache[key] = raw
            self._tile_pending.discard(key)
            if signal_cb:
                signal_cb()

        if not hasattr(self, "_tile_raw_cache"):
            self._tile_raw_cache: Dict[Tuple[str, int, int, int], Optional[bytes]] = {}
        threading.Thread(target=_worker, daemon=True).start()

    def _draw_map_underlay(self, painter: QPainter, cx: float, cy: float, radius: float) -> None:
        if not self.show_map_underlay or self.map_opacity <= 0 or self.tile_provider is None:
            return
        if not hasattr(self, "_tile_raw_cache"):
            self._tile_raw_cache = {}
        earth_circ_nm = 21600.0
        lat_rad = math.radians(max(-85.0, min(85.0, self.center_lat)))
        # Continuous zoom calculation: crisp tiles from 1-4 km airport view (z=13..15) out to 200 NM (z=6..7)
        ideal_nm_per_tile = max(0.04, float(self.range_nm) / 2.2)
        z = int(round(math.log2(max(1.0, (earth_circ_nm * math.cos(lat_rad)) / ideal_nm_per_tile))))
        z = max(5, min(15, z))
        n = float(1 << z)
        c_tx = ((self.center_lon + 180.0) / 360.0) * n
        c_ty = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n

        # NM per tile at center latitude
        nm_per_tile = max(0.005, (earth_circ_nm * math.cos(lat_rad)) / n)
        px_per_nm = radius / float(self.range_nm)
        tile_px = nm_per_tile * px_per_nm
        if tile_px < 12.0:
            return
        tiles_span = int(math.ceil(radius / tile_px)) + 1
        tiles_span = min(5, tiles_span)

        base_x = int(math.floor(c_tx))
        base_y = int(math.floor(c_ty))
        style_key = (
            "no-tint"
            if self.map_style == "no-tint"
            else f"{self.map_style}:{self.theme['bg_scope']}"
        )

        painter.save()
        if self.map_style == "no-tint":
            # Neutral black backing so map_opacity darkens cleanly without green/amber/blue app tint
            painter.setOpacity(1.0)
            painter.fillRect(
                QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0),
                QColor(0, 0, 0, 255),
            )
        painter.setOpacity(max(0.0, min(1.0, self.map_opacity / 100.0)))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        for dy in range(-tiles_span, tiles_span + 1):
            ty = base_y + dy
            if ty < 0 or ty >= int(n):
                continue
            for dx in range(-tiles_span, tiles_span + 1):
                tx = (base_x + dx) % int(n)
                draw_x = cx + (base_x + dx - c_tx) * tile_px
                draw_y = cy + (ty - c_ty) * tile_px
                if draw_x + tile_px < cx - radius or draw_x > cx + radius:
                    continue
                if draw_y + tile_px < cy - radius or draw_y > cy + radius:
                    continue
                key = (style_key, z, tx, ty)
                pix = self._tile_pixmaps.get(key)
                if pix is None and key in self._tile_raw_cache:
                    raw = self._tile_raw_cache.pop(key)
                    pix = self._style_tile_pixmap(raw, self.map_style) if raw else QPixmap()
                    if len(self._tile_pixmaps) > 120:
                        self._tile_pixmaps.clear()
                    self._tile_pixmaps[key] = pix
                if pix is None:
                    self._request_tile_async(z, tx, ty, style_key, getattr(self, "on_tile_loaded_cb", None))
                elif not pix.isNull():
                    painter.drawPixmap(QRectF(draw_x, draw_y, tile_px + 0.6, tile_px + 0.6), pix, QRectF(pix.rect()))

        painter.restore()

    def _advance_sweep(self) -> None:
        if self.show_sweep:
            self.sweep_angle = (self.sweep_angle + 2.4) % 360.0
            self.update()

    def _nm_to_xy(self, east_nm: float, north_nm: float) -> Tuple[float, float]:
        px_per_nm = self.RADIUS / float(self.range_nm)
        return self.CX + east_nm * px_per_nm, self.CY - north_nm * px_per_nm

    def _alt_color(self, ac: Aircraft) -> QColor:
        if ac.squawk in ("7700", "7600", "7500"):
            return QColor(self.theme["alert"])
        if ac.alt_ft < 10000:
            return QColor(self.theme["alt_low"])
        if ac.alt_ft <= 25000:
            return QColor(self.theme["alt_mid"])
        return QColor(self.theme["alt_high"])

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        pos = event.position()
        px, py = pos.x(), pos.y()
        if event.button() == Qt.MouseButton.RightButton:
            self._panning = True
            self._pan_start_x = px
            self._pan_start_y = py
            self._pan_start_lat = self.center_lat
            self._pan_start_lon = self.center_lon
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        best_icao = None
        best_d = 26.0
        for ac in self.aircraft:
            if ac.distance_nm > self.range_nm * 1.02:
                continue
            east, north = latlon_to_local_nm(self.center_lat, self.center_lon, ac.lat, ac.lon)
            ax, ay = self._nm_to_xy(east, north)
            d = math.hypot(ax - px, ay - py)
            if d < best_d:
                best_d = d
                best_icao = ac.icao
        if best_icao:
            self.aircraft_selected.emit(best_icao)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        pos = event.position()
        if self._panning and (event.buttons() & Qt.MouseButton.RightButton):
            dx_px = pos.x() - self._pan_start_x
            dy_px = pos.y() - self._pan_start_y
            nm_per_px = float(self.range_nm) / self.RADIUS
            d_lat = (dy_px * nm_per_px) / 60.0
            cos_lat = max(0.15, math.cos(math.radians(self._pan_start_lat)))
            d_lon = -(dx_px * nm_per_px) / (60.0 * cos_lat)
            new_lat = max(-85.0, min(85.0, self._pan_start_lat + d_lat))
            new_lon = ((self._pan_start_lon + d_lon + 180.0) % 360.0) - 180.0
            self.center_panned.emit(new_lat, new_lon, False)
            return
        dx = pos.x() - self.CX
        dy = self.CY - pos.y()
        dist_px = math.hypot(dx, dy)
        if dist_px <= self.RADIUS:
            dist_nm = (dist_px / self.RADIUS) * self.range_nm
            brg = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
            self.cursor_info = (dist_nm, brg)
        else:
            self.cursor_info = None
        if not self.show_sweep:
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.RightButton and self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.center_panned.emit(self.center_lat, self.center_lon, True)
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self.cursor_info = None
        if not self.show_sweep:
            self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta > 0:
            self.zoom_requested.emit(-1)
        elif delta < 0:
            self.zoom_requested.emit(1)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        t = self.theme
        s_txt = UI_STRINGS.get(self.language, UI_STRINGS["en"])
        cx, cy, radius = self.CX, self.CY, self.RADIUS
        pt = max(0, min(4, int(self.font_size_offset)))
        hud_pt = 8 + min(3, pt)
        lbl_pt = 8 + pt

        painter.fillRect(self.rect(), QColor(t["bg_canvas"]))

        painter.save()
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), radius, radius)
        grad = QRadialGradient(QPointF(cx, cy), radius)
        grad.setColorAt(0.0, QColor(t["bg_panel_alt"]))
        grad.setColorAt(1.0, QColor(t["bg_scope"]))
        painter.fillPath(clip, QBrush(grad))
        painter.setClipPath(clip)

        self._draw_map_underlay(painter, cx, cy, radius)

        if self.show_coastlines:
            painter.setPen(QPen(QColor(t["coastline"]), 1.1))
            for poly in MAP_POLYLINES:
                path = QPainterPath()
                for idx, (lat, lon) in enumerate(poly):
                    e, n = latlon_to_local_nm(self.center_lat, self.center_lon, lat, lon)
                    x, y = self._nm_to_xy(e, n)
                    if idx == 0:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                painter.drawPath(path)

        unit_suf = "km" if self.units == "metric" else "NM"
        if self.custom_rings_enabled:
            rings_vals = sanitize_custom_rings(self.custom_rings)
            outer_val = rings_vals[3]
            ring_specs = [(v / outer_val, format_distance_short(v, unit_suf)) for v in rings_vals]
        else:
            ring_specs = [
                (
                    frac,
                    format_distance_short(
                        self.range_nm * frac * (NM_TO_KM if self.units == "metric" else 1.0),
                        unit_suf,
                    ),
                )
                for frac in (0.25, 0.50, 0.75, 1.0)
            ]

        for frac, _ in ring_specs:
            r = radius * frac
            pen = QPen(
                QColor(t["ring_major"] if frac >= 0.999 else t["ring"]),
                1.4 if frac >= 0.999 else 1.0,
            )
            painter.setPen(pen)
            painter.drawEllipse(QPointF(cx, cy), r, r)

        painter.setPen(QPen(QColor(t["ring"]), 0.9))
        painter.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
        painter.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))

        if self.show_sweep:
            sweep_color = QColor(t["accent"])
            for s in range(10):
                sweep_color.setAlpha(int(36 * (1.0 - s / 10.0)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(sweep_color)
                start_qt = int((90.0 - self.sweep_angle + s * 3.0) * 16)
                painter.drawPie(
                    QRectF(cx - radius, cy - radius, radius * 2, radius * 2), start_qt, 48
                )
            rad = math.radians(self.sweep_angle - 90.0)
            line_col = QColor(t["accent"])
            line_col.setAlpha(160)
            painter.setPen(QPen(line_col, 1.4))
            painter.drawLine(
                QPointF(cx, cy),
                QPointF(cx + math.cos(rad) * radius, cy + math.sin(rad) * radius),
            )

        # User-editable airports & runways
        if self.show_airports:
            apt_font = QFont("Monospace", lbl_pt, QFont.Weight.DemiBold)
            painter.setFont(apt_font)
            for apt in self.airports:
                e, n = latlon_to_local_nm(self.center_lat, self.center_lon, apt["lat"], apt["lon"])
                if math.hypot(e, n) > self.range_nm * 1.05:
                    continue
                ax, ay = self._nm_to_xy(e, n)
                painter.setPen(QPen(QColor(t["airport"]), 2.0))
                for rwy in apt.get("runways", []):
                    half_px = max(6.0, ((float(rwy["length_nm"]) * 0.5) / self.range_nm) * radius)
                    rr = math.radians(float(rwy["heading_deg"]))
                    dx, dy = math.sin(rr) * half_px, -math.cos(rr) * half_px
                    painter.drawLine(QPointF(ax - dx, ay - dy), QPointF(ax + dx, ay + dy))
                painter.setPen(QPen(QColor(t["airport"]), 1.1))
                iata_lbl = str(apt.get("iata") or "").strip()
                apt_code = f"{iata_lbl}/{apt['icao']}" if iata_lbl else str(apt["icao"])
                painter.drawText(QPointF(ax + 7, ay - 4), apt_code)

        ring_font = QFont("Monospace", hud_pt)
        painter.setFont(ring_font)
        painter.setPen(QColor(t["text_muted"]))
        for frac, lbl in ring_specs:
            r = radius * frac
            painter.drawText(QPointF(cx + 5, cy - r + 13 + pt), lbl)

        painter.setPen(QPen(QColor(t["accent"]), 1.5))
        painter.drawLine(QPointF(cx - 7, cy), QPointF(cx + 7, cy))
        painter.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 7))

        show_trails = self.label_mode != "minimal"
        show_full = self.label_mode == "full"
        show_cs = self.label_mode == "callsign"

        for ac in self.aircraft:
            if ac.distance_nm > self.range_nm * 1.02:
                continue
            e, n = latlon_to_local_nm(self.center_lat, self.center_lon, ac.lat, ac.lon)
            px, py = self._nm_to_xy(e, n)
            col = self._alt_color(ac)
            is_sel = ac.icao == self.selected_icao

            if is_sel:
                dash = QPen(QColor(t["accent"]), 1.0, Qt.PenStyle.DashLine)
                painter.setPen(dash)
                painter.drawLine(QPointF(cx, cy), QPointF(px, py))

            if show_trails and ac.trail:
                painter.setPen(Qt.PenStyle.NoPen)
                total_t = len(ac.trail)
                for idx, (tlat, tlon) in enumerate(ac.trail):
                    te, tn = latlon_to_local_nm(self.center_lat, self.center_lon, tlat, tlon)
                    tx, ty = self._nm_to_xy(te, tn)
                    tc = QColor(col)
                    tc.setAlpha(int(180 * ((idx + 1) / (total_t + 1))))
                    painter.setBrush(tc)
                    rad_pt = 2.0 if is_sel else 1.5
                    painter.drawEllipse(QPointF(tx, ty), rad_pt, rad_pt)

            hr = math.radians(ac.heading_deg)
            one_min_nm = ac.speed_kt / 60.0
            vec_px = max(14.0, min(44.0, (one_min_nm / self.range_nm) * radius * 1.4))
            painter.setPen(QPen(col, 1.8 if is_sel else 1.25))
            painter.drawLine(
                QPointF(px, py),
                QPointF(px + math.sin(hr) * vec_px, py - math.cos(hr) * vec_px),
            )

            painter.save()
            painter.translate(px, py)
            painter.rotate(ac.heading_deg)
            poly = QPolygonF(
                [QPointF(0, -7), QPointF(5.2, 5.5), QPointF(0, 2.5), QPointF(-5.2, 5.5)]
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawPolygon(poly)
            painter.restore()

            if ac.squawk in ("7700", "7600", "7500"):
                painter.setPen(QPen(QColor(t["alert"]), 1.6))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(px, py), 13, 13)

            if is_sel:
                b, arm = 12.0, 5.0
                painter.setPen(QPen(QColor(t["text_primary"]), 1.8))
                painter.drawLine(QPointF(px - b, py - b + arm), QPointF(px - b, py - b))
                painter.drawLine(QPointF(px - b, py - b), QPointF(px - b + arm, py - b))
                painter.drawLine(QPointF(px + b - arm, py - b), QPointF(px + b, py - b))
                painter.drawLine(QPointF(px + b, py - b), QPointF(px + b, py - b + arm))
                painter.drawLine(QPointF(px + b, py + b - arm), QPointF(px + b, py + b))
                painter.drawLine(QPointF(px + b, py + b), QPointF(px + b - arm, py + b))
                painter.drawLine(QPointF(px - b + arm, py + b), QPointF(px - b, py + b))
                painter.drawLine(QPointF(px - b, py + b), QPointF(px - b, py + b - arm))

            if show_full or show_cs or is_sel:
                lx, ly = px + 11.0, py - 6.0
                cs_pt = (lbl_pt + 1) if is_sel else lbl_pt
                painter.setFont(
                    QFont(
                        "Monospace",
                        cs_pt,
                        QFont.Weight.Bold if is_sel else QFont.Weight.DemiBold,
                    )
                )
                painter.setPen(QColor(t["text_primary"]) if is_sel else col)
                painter.drawText(QPointF(lx, ly), ac.callsign or ac.icao)
                if show_full or is_sel:
                    v_arr = (
                        "↑"
                        if ac.vertical_rate_fpm > 250
                        else ("↓" if ac.vertical_rate_fpm < -250 else "")
                    )
                    if self.units == "metric":
                        alt_s = f"{int(round(ac.alt_ft * FT_TO_M / 100) * 100)}m"
                    elif ac.alt_ft >= 10000:
                        alt_s = f"FL{int(round(ac.alt_ft / 100)):03d}"
                    else:
                        alt_s = f"{int(round(ac.alt_ft / 100) * 100)}"
                    painter.setFont(QFont("Monospace", max(8, lbl_pt - 1)))
                    painter.setPen(QColor(t["text_secondary"]))
                    painter.drawText(QPointF(lx, ly + cs_pt * 1.45), f"{alt_s}{v_arr}")

        painter.restore()

        painter.setPen(QPen(QColor(t["border_strong"]), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        painter.setFont(QFont("Monospace", hud_pt, QFont.Weight.DemiBold))
        for deg in range(0, 360, 5):
            rad = math.radians(deg - 90.0)
            is_maj = deg % 30 == 0
            is_med = deg % 10 == 0
            in_r = radius - (9.0 if is_maj else (6.0 if is_med else 3.0))
            painter.setPen(
                QPen(
                    QColor(t["text_secondary"] if is_maj else t["ring_major"]),
                    1.4 if is_maj else 0.9,
                )
            )
            painter.drawLine(
                QPointF(cx + math.cos(rad) * in_r, cy + math.sin(rad) * in_r),
                QPointF(cx + math.cos(rad) * radius, cy + math.sin(rad) * radius),
            )
            if is_maj:
                lbl_r = radius + 19.0 + min(4, pt)
                lx = cx + math.cos(rad) * lbl_r
                ly = cy + math.sin(rad) * lbl_r
                txt = {0: "N", 90: "E", 180: "S", 270: "W"}.get(deg, f"{deg:03d}")
                painter.setPen(
                    QColor(t["accent"] if deg in (0, 90, 180, 270) else t["text_muted"])
                )
                painter.drawText(
                    QRectF(lx - 24, ly - 11, 48, 22), Qt.AlignmentFlag.AlignCenter, txt
                )

        hud_font = QFont("Monospace", hud_pt)
        line_h = hud_pt + 7
        painter.setFont(hud_font)
        painter.setPen(QColor(t["text_secondary"]))
        painter.drawText(10, 14 + hud_pt, s_txt["alt_band"])
        bands = [
            (t["alt_low"], "< 3000 m" if self.units == "metric" else "< 10k ft"),
            (t["alt_mid"], "3–7.6 km" if self.units == "metric" else "10k–25k"),
            (t["alt_high"], "> 7600 m" if self.units == "metric" else "> FL250"),
        ]
        for idx, (c_hex, label) in enumerate(bands):
            y = 14 + hud_pt + (idx + 1) * line_h
            painter.fillRect(10, int(y - hud_pt + 1), 9, 9, QColor(c_hex))
            painter.setPen(QColor(t["text_muted"]))
            painter.drawText(24, int(y), label)

        rng_txt = (
            format_distance_short(self.range_nm * NM_TO_KM, " km")
            if self.units == "metric"
            else format_distance_short(self.range_nm, " NM")
        )
        painter.setFont(QFont("Monospace", hud_pt + 2, QFont.Weight.Bold))
        painter.setPen(QColor(t["accent"]))
        painter.drawText(QRectF(520, 8, 170, 26), Qt.AlignmentFlag.AlignRight, rng_txt)
        painter.setFont(hud_font)
        painter.setPen(QColor(t["text_muted"]))
        age = max(0, int(time.time() - self.last_update_ts))
        painter.drawText(QRectF(520, 14 + hud_pt + 8, 170, 20), Qt.AlignmentFlag.AlignRight, f"UPD {age}s")
        if self.show_map_underlay:
            painter.setPen(QColor(t["accent"]))
            painter.drawText(
                QRectF(520, 14 + hud_pt + 8 + line_h, 170, 20),
                Qt.AlignmentFlag.AlignRight,
                f"MAP {self.map_opacity}%",
            )

        if self.cursor_info:
            d_nm, brg = self.cursor_info
            d_txt = f"{d_nm * NM_TO_KM:.1f} km" if self.units == "metric" else f"{d_nm:.1f} NM"
            painter.setPen(QColor(t["text_secondary"]))
            painter.drawText(10, int(708 - line_h), f"BRG {int(round(brg)):03d}°")
            painter.setPen(QColor(t["text_muted"]))
            painter.drawText(10, 708, f"DST {d_txt}")

        painter.setPen(QColor(t["text_secondary"]))
        painter.drawText(
            QRectF(420, int(692 - line_h), 270, 22), Qt.AlignmentFlag.AlignRight, self.center_label
        )
        painter.setPen(QColor(t["text_muted"]))
        coord_s = f"{format_coord(self.center_lat, 'N', 'S')} {format_coord(self.center_lon, 'E', 'W')}"
        painter.drawText(QRectF(420, 692, 270, 22), Qt.AlignmentFlag.AlignRight, coord_s)


class AircraftDetailsDialog(QDialog):
    """Popup window showing live Planespotters.net photo & hexdb metadata."""

    details_loaded = pyqtSignal(dict)

    def __init__(
        self,
        ac: Aircraft,
        theme: Dict[str, str],
        units: str = "aviation",
        language: str = "en",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.ac = ac
        self.theme = theme
        self.units = units
        self.language = language
        s = UI_STRINGS.get(language, UI_STRINGS["en"])
        self.setWindowTitle(f"{ac.callsign or ac.icao} — Planespotters.net")
        self.resize(575, 515)
        self.setMaximumSize(900, 680)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(7)

        # Header: Callsign | SQK (left of HEX) | HEX | Planespotters button
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        emg = ac.squawk in ("7700", "7600", "7500")
        sqk_col = theme["alert"] if emg else theme["text_secondary"]
        sqk_prefix = s["emg_sqk"] if emg else "SQK "
        title_lbl = QLabel(
            f"<b style='font-size:14pt;color:{theme['accent']}'>{ac.callsign or ac.icao}</b>  "
            f"<b style='color:{sqk_col}'>{sqk_prefix}{ac.squawk or '----'}</b>  "
            f"<span style='color:{theme['text_secondary']}'>HEX {ac.icao}</span>"
        )
        self.btn_open_ps = QPushButton(s["det_open_ps"])
        self.btn_open_ps.clicked.connect(
            lambda: open_url_in_browser(f"https://www.planespotters.net/hex/{ac.icao.lower()}")
        )

        hdr.addWidget(title_lbl, stretch=1)
        hdr.addWidget(self.btn_open_ps)
        root.addLayout(hdr)

        # Photo area (RAM-only QPixmap)
        self.lbl_photo = QLabel(s["det_loading"])
        self.lbl_photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_photo.setMinimumHeight(195)
        self.lbl_photo.setStyleSheet(
            f"background-color:{theme['bg_canvas']};border:1px solid {theme['border']};"
            f"color:{theme['text_muted']};padding:6px;"
        )
        root.addWidget(self.lbl_photo)

        self.lbl_credit = QLabel("")
        self.lbl_credit.setStyleSheet(f"color:{theme['text_muted']};font-size:9pt;")
        root.addWidget(self.lbl_credit)

        # Two balanced columns:
        # Left column: Operator / Airline (top) + 3-line Route (below) — never squished by long airline names
        # Right column: Aircraft Type (top) + Manufacturer (middle) + Registration (under Manufacturer)
        info_frame = QFrame()
        info_frame.setStyleSheet(
            f"background-color:{theme['bg_panel_alt']};border:1px solid {theme['border']};padding:8px;"
        )
        cols = QHBoxLayout(info_frame)
        cols.setContentsMargins(10, 8, 10, 8)
        cols.setSpacing(16)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        right_col = QVBoxLayout()
        right_col.setSpacing(8)

        self._info_labels: Dict[str, QLabel] = {}

        def _make_field(key: str, cap: str, val: str) -> QVBoxLayout:
            c_lbl = QLabel(cap.upper())
            c_lbl.setStyleSheet(f"color:{theme['text_muted']};font-size:9pt;border:none;padding:0;")
            v_lbl = QLabel(val)
            v_lbl.setStyleSheet(
                f"color:{theme['text_primary']};font-weight:700;font-size:12.5pt;border:none;padding:0;"
            )
            v_lbl.setWordWrap(True)
            v_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            box = QVBoxLayout()
            box.setSpacing(1)
            box.addWidget(c_lbl)
            box.addWidget(v_lbl)
            self._info_labels[key] = v_lbl
            return box

        # Left column: Operator / Airline + 3-line Route
        left_col.addLayout(_make_field("operator", "Operator / Airline", "—"))

        route_cap = QLabel("ROUTE (ICAO · IATA · CITIES)")
        route_cap.setStyleSheet(f"color:{theme['text_muted']};font-size:9pt;border:none;padding:0;")
        self.lbl_route_icao = QLabel("—")
        self.lbl_route_icao.setStyleSheet(
            f"color:{theme['text_primary']};font-weight:700;font-size:12.5pt;border:none;padding:0;"
        )
        self.lbl_route_iata = QLabel("")
        self.lbl_route_iata.setStyleSheet(
            f"color:{theme['accent']};font-weight:700;font-size:12pt;border:none;padding:0;"
        )
        self.lbl_route_iata.setVisible(False)
        self.lbl_route_cities = QLabel("")
        self.lbl_route_cities.setStyleSheet(
            f"color:{theme['text_secondary']};font-weight:500;font-size:11.5pt;border:none;padding:0;"
        )
        self.lbl_route_cities.setWordWrap(True)
        self.lbl_route_cities.setVisible(False)
        route_box = QVBoxLayout()
        route_box.setSpacing(2)
        route_box.addWidget(route_cap)
        route_box.addWidget(self.lbl_route_icao)
        route_box.addWidget(self.lbl_route_iata)
        route_box.addWidget(self.lbl_route_cities)
        left_col.addLayout(route_box)
        left_col.addStretch(1)

        # Right column: Aircraft Type, Manufacturer, Registration (under Manufacturer)
        right_col.addLayout(_make_field("type", "Aircraft Type", ac.aircraft_type or "—"))
        right_col.addLayout(_make_field("mfr", "Manufacturer", "—"))
        right_col.addLayout(_make_field("reg", "Registration", ac.registration or "—"))
        right_col.addStretch(1)

        cols.addLayout(left_col, stretch=3)
        cols.addLayout(right_col, stretch=2)
        root.addWidget(info_frame)

        # Live telemetry footer: strictly 2 lines (single break before V/S)
        metric = units == "metric"
        alt_s = f"{int(round(ac.alt_ft * FT_TO_M))} m" if metric else (f"FL{int(round(ac.alt_ft / 100)):03d}" if ac.alt_ft >= 10000 else f"{ac.alt_ft} ft")
        spd_s = f"{int(round(ac.speed_kt * KT_TO_KMH))} km/h" if metric else f"{int(round(ac.speed_kt))} kt"
        dst_s = f"{ac.distance_nm * NM_TO_KM:.1f} km" if metric else f"{ac.distance_nm:.1f} NM"
        if metric:
            vr_ms = ac.vertical_rate_fpm * 0.00508
            vr_s = f"{'+' if vr_ms > 0.05 else ''}{vr_ms:.1f} m/s"
        else:
            vr_s = f"{'+' if ac.vertical_rate_fpm > 0 else ''}{ac.vertical_rate_fpm} fpm"
        telem = QLabel(
            f"ALT: <b>{alt_s}</b> · SPD: <b>{spd_s}</b> · HDG: <b>{int(round(ac.heading_deg)):03d}°</b> · "
            f"DIST: <b>{dst_s}</b><br/>"
            f"V/S: <b>{vr_s}</b> · POS: <b>{format_coord(ac.lat, 'N', 'S')} {format_coord(ac.lon, 'E', 'W')}</b>"
        )
        telem.setStyleSheet(f"color:{theme['text_secondary']};font-size:10pt;")
        telem.setWordWrap(False)
        root.addWidget(telem)

        self.details_loaded.connect(self._on_details_loaded)
        threading.Thread(
            target=lambda: self.details_loaded.emit(fetch_aircraft_details(ac)),
            daemon=True,
        ).start()

    def _on_details_loaded(self, data: Dict[str, Any]) -> None:
        s = UI_STRINGS.get(self.language, UI_STRINGS["en"])
        if data.get("registration"):
            self._info_labels["reg"].setText(str(data["registration"]))
        if data.get("type_full"):
            self._info_labels["type"].setText(str(data["type_full"]))
        if data.get("operator"):
            self._info_labels["operator"].setText(str(data["operator"]))
        if data.get("manufacturer"):
            self._info_labels["mfr"].setText(str(data["manufacturer"]))

        r_icao = str(data.get("route_icao") or data.get("route") or "").strip()
        r_iata = str(data.get("route_iata") or "").strip()
        r_cities = str(data.get("route_cities") or "").strip()
        self.lbl_route_icao.setText(r_icao or "—")
        self.lbl_route_iata.setText(r_iata)
        self.lbl_route_iata.setVisible(bool(r_iata))
        self.lbl_route_cities.setText(r_cities)
        self.lbl_route_cities.setVisible(bool(r_cities))

        img_bytes = data.get("photo_bytes")
        if img_bytes:
            pix = QPixmap()
            if pix.loadFromData(img_bytes):
                scaled = pix.scaled(
                    540,
                    215,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.lbl_photo.setPixmap(scaled)
                self.lbl_photo.setText("")
            else:
                self.lbl_photo.setText(s["det_no_photo"])
        else:
            self.lbl_photo.setText(data.get("error") or s["det_no_photo"])

        photographer = data.get("photographer") or ""
        if photographer:
            self.lbl_credit.setText(f"Photo © {photographer} via Planespotters.net (RAM only)")
        else:
            self.lbl_credit.setText("Source: Planespotters.net + adsbdb.com + hexdb.io")


class ConfigDialog(QDialog):
    """Tabbed configuration dialog for Station, Map Underlay, Font Size, Units, Weather, Airports, GPS & Web UI."""

    _gps_log_sig = pyqtSignal(str)
    _gps_state_sig = pyqtSignal(str)
    _gps_fix_sig = pyqtSignal(float, float, str)

    def __init__(
        self,
        cfg: Dict[str, Any],
        web_ui_status: str = "",
        web_ui_url: str = "http://localhost:8088",
        aio: Optional["AioV2Controller"] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = dict(cfg)
        self._web_ui_url = web_ui_url
        self._aio = aio
        self._gps_stop_event = threading.Event()
        self._gps_running = False
        self._gps_fix_coords: Optional[Tuple[float, float]] = None
        self._gps_used = False
        self._gps_log_sig.connect(self._append_gps_log)
        self._gps_state_sig.connect(self._set_gps_state_label)
        self._gps_fix_sig.connect(self._on_gps_fix_update)
        self.airports: List[Dict[str, Any]] = json.loads(
            json.dumps(cfg.get("airports", default_airports()))
        )
        lang = cfg.get("language", "en")
        self.setWindowTitle(UI_STRINGS.get(lang, UI_STRINGS["en"])["cfg_title"])
        self.resize(840, 640)
        self.setMaximumSize(1240, 695)

        root = QVBoxLayout(self)
        tabs = QTabWidget()

        # Tab 1: Station, Units, Font Size, Weather, OSM Map Underlay & Custom Radar Rings
        tab_station_scroll = QScrollArea()
        tab_station_scroll.setWidgetResizable(True)
        tab_station_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tab_station_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tab_station = QWidget()
        g1 = QGridLayout(tab_station)
        g1.setHorizontalSpacing(10)
        g1.setVerticalSpacing(7)
        g1.setContentsMargins(6, 6, 8, 8)
        g1.setColumnStretch(1, 1)
        g1.setColumnStretch(3, 1)

        self.lang_combo = QComboBox()
        self.lang_combo.addItem("English (Default)", "en")
        self.lang_combo.addItem("Deutsch", "de")
        self.lang_combo.setCurrentIndex(0 if lang == "en" else 1)

        self.units_combo = QComboBox()
        self.units_combo.addItem("Aviation (ft · kt · NM)", "aviation")
        self.units_combo.addItem("Metric (m · km/h · km)", "metric")
        self.units_combo.setCurrentIndex(1 if cfg.get("units") == "metric" else 0)

        self.font_combo = QComboBox()
        font_labels = [
            (0, "Compact (0 pt)"),
            (1, "Small (+1 pt)"),
            (2, "Medium (+2 pt)"),
            (3, 'Large (+3 pt · uConsole 5")'),
            (4, "Extra Large (+4 pt)"),
        ]
        cur_fo = max(0, min(4, int(cfg.get("font_size_offset", 3))))
        for val, lbl in font_labels:
            self.font_combo.addItem(lbl, val)
        self.font_combo.setCurrentIndex(cur_fo)

        self.preset_combo = QComboBox()
        self._rebuild_preset_combo()
        self.preset_combo.currentIndexChanged.connect(self._on_preset)

        self.lat_edit = QLineEdit(f"{cfg['center_lat']:.4f}")
        self.lon_edit = QLineEdit(f"{cfg['center_lon']:.4f}")
        self.lbl_edit = QLineEdit(str(cfg["center_label"]))

        self.wx_icao_edit = QLineEdit(str(cfg.get("weather_icao", "")))
        self.wx_icao_edit.setPlaceholderText("Auto (nearest / center)")
        self.wx_icao_edit.setMaxLength(4)

        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(5, 30)
        self.poll_spin.setValue(int(cfg["poll_interval_sec"]))
        self.poll_spin.setSuffix(" s")

        g1.addWidget(QLabel("Measurement Units:"), 0, 0)
        g1.addWidget(self.units_combo, 0, 1)
        g1.addWidget(QLabel("UI Font Size:"), 0, 2)
        g1.addWidget(self.font_combo, 0, 3)

        g1.addWidget(QLabel("Language / Sprache:"), 1, 0)
        g1.addWidget(self.lang_combo, 1, 1)
        g1.addWidget(QLabel("Online Polling:"), 1, 2)
        g1.addWidget(self.poll_spin, 1, 3)

        g1.addWidget(QLabel("Quick Center:"), 2, 0)
        g1.addWidget(self.preset_combo, 2, 1, 1, 3)

        g1.addWidget(QLabel("Latitude:"), 3, 0)
        g1.addWidget(self.lat_edit, 3, 1)
        g1.addWidget(QLabel("Longitude:"), 3, 2)
        g1.addWidget(self.lon_edit, 3, 3)

        g1.addWidget(QLabel("Station Label:"), 4, 0)
        g1.addWidget(self.lbl_edit, 4, 1)
        g1.addWidget(QLabel("Weather ICAO:"), 4, 2)
        g1.addWidget(self.wx_icao_edit, 4, 3)

        self.apt_chk = QCheckBox("Show Airports & Runways")
        self.apt_chk.setChecked(bool(cfg["show_airports"]))
        self.wx_chk = QCheckBox("Show Airport Weather (METAR)")
        self.wx_chk.setChecked(bool(cfg.get("show_weather", True)))
        self.coast_chk = QCheckBox("Show Coastlines & Borders")
        self.coast_chk.setChecked(bool(cfg["show_coastlines"]))
        self.sweep_chk = QCheckBox("Radar Sweep Animation")
        self.sweep_chk.setChecked(bool(cfg["show_sweep"]))

        g1.addWidget(self.apt_chk, 5, 0, 1, 2)
        g1.addWidget(self.wx_chk, 5, 2, 1, 2)
        g1.addWidget(self.coast_chk, 6, 0, 1, 2)
        g1.addWidget(self.sweep_chk, 6, 2, 1, 2)

        # OpenStreetMap Radar Underlay controls
        self.map_chk = QCheckBox("Show OSM Radar Underlay [B]")
        self.map_chk.setChecked(bool(cfg.get("show_map_underlay", False)))
        self.map_style_combo = QComboBox()
        self.map_style_combo.addItem("Dark ATC Tint (low glare)", "dark-atc")
        self.map_style_combo.addItem("Original OpenStreetMap", "osm")
        self.map_style_combo.addItem("No Tint", "no-tint")
        cur_ms = str(cfg.get("map_style", "dark-atc"))
        ms_idx = 0
        for idx_m in range(self.map_style_combo.count()):
            if self.map_style_combo.itemData(idx_m) == cur_ms:
                ms_idx = idx_m
                break
        self.map_style_combo.setCurrentIndex(ms_idx)

        op_row = QHBoxLayout()
        self.map_opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.map_opacity_slider.setRange(0, 100)
        self.map_opacity_slider.setValue(int(cfg.get("map_opacity", 45)))
        self.map_opacity_lbl = QLabel(f"{self.map_opacity_slider.value()}%")
        self.map_opacity_lbl.setMinimumWidth(40)
        self.map_opacity_slider.valueChanged.connect(lambda v: self.map_opacity_lbl.setText(f"{v}%"))
        op_row.addWidget(self.map_opacity_slider, stretch=1)
        op_row.addWidget(self.map_opacity_lbl)

        self.map_tile_dir_edit = QLineEdit(str(cfg.get("map_tile_dir", DEFAULT_TILE_DIR)))
        self.map_tile_dir_edit.setPlaceholderText("Folder with {z}/{x}/{y}.png or *.mbtiles")

        g1.addWidget(self.map_chk, 7, 0, 1, 2)
        g1.addWidget(QLabel("Map Style:"), 7, 2)
        g1.addWidget(self.map_style_combo, 7, 3)
        g1.addWidget(QLabel("Map Opacity:"), 8, 0)
        g1.addLayout(op_row, 8, 1, 1, 3)
        g1.addWidget(QLabel("Offline Tile Dir:"), 9, 0)
        g1.addWidget(self.map_tile_dir_edit, 9, 1, 1, 3)

        # Custom Radar Rings (Radius R1–R4) in compact 2x2 grid so dialog stays narrow
        self.custom_rings_chk = QCheckBox("Custom Radar Rings (Radius R1–R4)")
        self.custom_rings_chk.setChecked(bool(cfg.get("custom_rings_enabled", False)))
        btn_rings_1234 = QPushButton("Preset 1-2-3-4")
        btn_rings_1234.setToolTip("Set rings 1..4 to 1, 2, 3, 4 (km/NM)")

        rings_grid = QGridLayout()
        rings_grid.setHorizontalSpacing(10)
        rings_grid.setVerticalSpacing(4)
        init_rings = sanitize_custom_rings(cfg.get("custom_rings"))
        unit_suf_init = " km" if cfg.get("units") == "metric" else " NM"
        self.ring_spins: List[QDoubleSpinBox] = []
        for idx_r in range(4):
            rr, rc = divmod(idx_r, 2)
            sp = QDoubleSpinBox()
            sp.setRange(0.2, 400.0)
            sp.setDecimals(1)
            sp.setSingleStep(0.5)
            sp.setValue(float(init_rings[idx_r]))
            sp.setSuffix(unit_suf_init)
            self.ring_spins.append(sp)
            rings_grid.addWidget(QLabel(f"R{idx_r + 1}:"), rr, rc * 2)
            rings_grid.addWidget(sp, rr, rc * 2 + 1)

        def _apply_preset_1234() -> None:
            for i_s, sp_w in enumerate(self.ring_spins):
                sp_w.setValue(float(i_s + 1))
            self.custom_rings_chk.setChecked(True)

        def _sync_ring_unit_suffix() -> None:
            suf = " km" if self.units_combo.currentData() == "metric" else " NM"
            for sp_w in self.ring_spins:
                sp_w.setSuffix(suf)

        btn_rings_1234.clicked.connect(_apply_preset_1234)
        self.units_combo.currentIndexChanged.connect(lambda _i: _sync_ring_unit_suffix())

        g1.addWidget(self.custom_rings_chk, 10, 0, 1, 3)
        g1.addWidget(btn_rings_1234, 10, 3)
        g1.addWidget(QLabel("Ring Radii:"), 11, 0)
        g1.addLayout(rings_grid, 11, 1, 1, 3)

        # Exclude ICAO Types (GND/C1-C2, TWR/C3, Custom 1 & Custom 2)
        self.excl_gnd_chk = QCheckBox("GND (C1/C2)")
        self.excl_gnd_chk.setChecked(bool(cfg.get("exclude_type_gnd", False)))
        self.excl_twr_chk = QCheckBox("TWR (C3)")
        self.excl_twr_chk.setChecked(bool(cfg.get("exclude_type_twr", False)))

        self.excl_c1_chk = QCheckBox("Custom 1:")
        self.excl_c1_chk.setChecked(bool(cfg.get("exclude_type_custom1_enabled", False)))
        self.excl_c1_edit = QLineEdit(str(cfg.get("exclude_type_custom1", "")))
        self.excl_c1_edit.setMaxLength(8)
        self.excl_c1_edit.setPlaceholderText("e.g. GLID")

        self.excl_c2_chk = QCheckBox("Custom 2:")
        self.excl_c2_chk.setChecked(bool(cfg.get("exclude_type_custom2_enabled", False)))
        self.excl_c2_edit = QLineEdit(str(cfg.get("exclude_type_custom2", "")))
        self.excl_c2_edit.setMaxLength(8)
        self.excl_c2_edit.setPlaceholderText("e.g. EC35")

        excl_box = QGridLayout()
        excl_box.setHorizontalSpacing(8)
        excl_box.setVerticalSpacing(4)
        excl_box.addWidget(self.excl_gnd_chk, 0, 0, 1, 2)
        excl_box.addWidget(self.excl_twr_chk, 0, 2, 1, 2)
        excl_box.addWidget(self.excl_c1_chk, 1, 0)
        excl_box.addWidget(self.excl_c1_edit, 1, 1)
        excl_box.addWidget(self.excl_c2_chk, 1, 2)
        excl_box.addWidget(self.excl_c2_edit, 1, 3)

        g1.addWidget(QLabel("Exclude ICAO Types:"), 12, 0, Qt.AlignmentFlag.AlignTop)
        g1.addLayout(excl_box, 12, 1, 1, 3)
        g1.setRowStretch(13, 1)
        tab_station_scroll.setWidget(tab_station)
        tabs.addTab(tab_station_scroll, "General & Map")

        # Tab 2: Custom Airports & Runways (with City / ICAO Search)
        tab_apts = QWidget()
        v2 = QVBoxLayout(tab_apts)
        search_row = QHBoxLayout()
        self.apt_search_edit = QLineEdit()
        self.apt_search_edit.setPlaceholderText("Search city, airport name, ICAO or IATA (e.g. Vienna, Munich, LOWI)...")
        btn_search_apt = QPushButton("Search")
        btn_search_apt.clicked.connect(self._search_airports_catalog)
        self.apt_search_edit.returnPressed.connect(self._search_airports_catalog)
        search_row.addWidget(self.apt_search_edit, stretch=1)
        search_row.addWidget(btn_search_apt)
        v2.addLayout(search_row)

        self.search_results_list = QListWidget()
        self.search_results_list.setMaximumHeight(115)
        self.search_results_list.setVisible(False)
        self.search_results_list.itemDoubleClicked.connect(self._save_search_result)
        v2.addWidget(self.search_results_list)

        self.btn_save_found = QPushButton("Save Selected Search Result to My Airports")
        self.btn_save_found.setVisible(False)
        self.btn_save_found.clicked.connect(lambda: self._save_search_result(self.search_results_list.currentItem()))
        v2.addWidget(self.btn_save_found)

        self.apt_list = QListWidget()
        self._refresh_apt_list()
        v2.addWidget(self.apt_list, stretch=1)

        add_grid = QGridLayout()
        add_grid.setHorizontalSpacing(8)
        add_grid.setVerticalSpacing(4)
        self.a_iata = QLineEdit()
        self.a_iata.setPlaceholderText("INN")
        self.a_iata.setMaxLength(4)
        self.a_icao = QLineEdit()
        self.a_icao.setPlaceholderText("LOWI")
        self.a_name = QLineEdit()
        self.a_name.setPlaceholderText("Name / City")
        self.a_lat = QLineEdit()
        self.a_lat.setPlaceholderText("47.2602")
        self.a_lon = QLineEdit()
        self.a_lon.setPlaceholderText("11.3440")
        self.a_hdg = QLineEdit("90")
        self.a_hdg.setPlaceholderText("78, 160")
        self.a_len = QLineEdit("1.80")
        # Compact 2-row grid prevents Tab 2 from forcing dialog wide
        add_grid.addWidget(QLabel("IATA"), 0, 0)
        add_grid.addWidget(QLabel("ICAO"), 0, 1)
        add_grid.addWidget(QLabel("Name / City"), 0, 2, 1, 2)
        add_grid.addWidget(self.a_iata, 1, 0)
        add_grid.addWidget(self.a_icao, 1, 1)
        add_grid.addWidget(self.a_name, 1, 2, 1, 2)
        add_grid.addWidget(QLabel("Lat"), 2, 0)
        add_grid.addWidget(QLabel("Lon"), 2, 1)
        add_grid.addWidget(QLabel("RWY °"), 2, 2)
        add_grid.addWidget(QLabel("Len NM"), 2, 3)
        add_grid.addWidget(self.a_lat, 3, 0)
        add_grid.addWidget(self.a_lon, 3, 1)
        add_grid.addWidget(self.a_hdg, 3, 2)
        add_grid.addWidget(self.a_len, 3, 3)
        v2.addLayout(add_grid)

        apt_btns = QHBoxLayout()
        b_add = QPushButton("Add / Update")
        b_cen = QPushButton("Set as Center")
        b_del = QPushButton("Remove Selected")
        b_rst = QPushButton("Reset Defaults")
        b_add.clicked.connect(self._add_airport)
        b_cen.clicked.connect(self._center_selected_airport)
        b_del.clicked.connect(self._remove_selected_airport)
        b_rst.clicked.connect(self._reset_airports)
        for b in (b_add, b_cen, b_del, b_rst):
            apt_btns.addWidget(b)
        v2.addLayout(apt_btns)
        tabs.addTab(tab_apts, "Airports & Runways")

        # Tab 3: Data Sources, AIO v2 Hardware & Local Web UI (scrollable for max font size)
        tab_feeds_scroll = QScrollArea()
        tab_feeds_scroll.setWidgetResizable(True)
        tab_feeds_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tab_feeds_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tab_feeds = QWidget()
        f3 = QFormLayout(tab_feeds)
        f3.setVerticalSpacing(6)
        f3.setContentsMargins(6, 6, 8, 8)

        self.online_src_combo = QComboBox()
        self.online_src_combo.addItem("Airplanes.live (Primary point API)", "airplanes.live")
        self.online_src_combo.addItem("ADSB.lol (Open point API)", "adsb.lol")
        self.online_src_combo.addItem("ADSB.fi (Open distance API)", "adsb.fi")
        cur_src = str(cfg.get("online_source", "airplanes.live"))
        for i in range(self.online_src_combo.count()):
            if self.online_src_combo.itemData(i) == cur_src:
                self.online_src_combo.setCurrentIndex(i)
                break
        f3.addRow("Online Feed:", self.online_src_combo)

        self.fallback_chk = QCheckBox("Auto-fallback to other open APIs if primary feed fails")
        self.fallback_chk.setChecked(bool(cfg.get("online_auto_fallback", True)))
        f3.addRow(self.fallback_chk)

        self.feed_combo = QComboBox()
        self.feed_combo.addItem("Mode-S Beast TCP (Port 30005)", "beast")
        self.feed_combo.addItem("readsb / dump1090 aircraft.json", "json")
        self.feed_combo.setCurrentIndex(0 if cfg["local_feed_type"] == "beast" else 1)
        f3.addRow("Local SDR Feed:", self.feed_combo)

        self.json_edit = QLineEdit(str(cfg["local_json_url"]))
        self.beast_host_edit = QLineEdit(str(cfg["local_beast_host"]))
        self.beast_port_spin = QSpinBox()
        self.beast_port_spin.setRange(1, 65535)
        self.beast_port_spin.setValue(int(cfg["local_beast_port"]))
        f3.addRow("JSON URL / Path:", self.json_edit)
        f3.addRow("Beast Host:", self.beast_host_edit)
        f3.addRow("Beast Port:", self.beast_port_spin)

        self.autolaunch_chk = QCheckBox("Auto-launch readsb/dump1090 on demand in Local mode (Zero-Autostart)")
        self.autolaunch_chk.setChecked(bool(cfg.get("local_auto_launch_decoder", True)))
        f3.addRow(self.autolaunch_chk)

        self.aio_chk = QCheckBox("AIO v2 SDR Hook (aiov2_ctl SDR on/off + 2s USB wait)")
        self.aio_chk.setChecked(bool(cfg["aiov2_sdr_control"]))
        f3.addRow(self.aio_chk)

        self.aio_gps_chk = QCheckBox("AIO v2 GPS Hook (aiov2_ctl GPS on + Polkit gpsd / NMEA)")
        self.aio_gps_chk.setChecked(bool(cfg.get("aiov2_gps_control", True)))
        f3.addRow(self.aio_gps_chk)

        self.web_chk = QCheckBox("Enable Browser Settings UI (http://localhost:<port>)")
        self.web_chk.setChecked(bool(cfg.get("web_ui_enabled", True)))
        self.web_host_combo = QComboBox()
        self.web_host_combo.addItem("Localhost only (127.0.0.1 + ::1)", "127.0.0.1")
        self.web_host_combo.addItem("LAN + Localhost (0.0.0.0 — all interfaces)", "0.0.0.0")
        cur_host = str(cfg.get("web_ui_host", "127.0.0.1")).strip()
        self.web_host_combo.setCurrentIndex(1 if cur_host in ("0.0.0.0", "::", "") else 0)
        self.web_port_spin = QSpinBox()
        self.web_port_spin.setRange(1024, 65535)
        self.web_port_spin.setValue(int(cfg.get("web_ui_port", 8088)))
        f3.addRow(self.web_chk)
        f3.addRow("Web UI Bind:", self.web_host_combo)
        f3.addRow("Web UI Port:", self.web_port_spin)

        lbl_wstat_key = QLabel("Web UI Status:")
        lbl_wstat_key.setContentsMargins(0, 4, 0, 0)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 4, 0, 0)
        lbl_wstat = QLabel(web_ui_status or "—")
        lbl_wstat.setWordWrap(True)
        btn_open_web = QPushButton("Open in Firefox")
        btn_open_web.clicked.connect(lambda: open_url_in_browser(self._web_ui_url))
        status_row.addWidget(lbl_wstat, stretch=1)
        status_row.addWidget(btn_open_web)
        f3.addRow(lbl_wstat_key, status_row)
        tab_feeds_scroll.setWidget(tab_feeds)
        tabs.addTab(tab_feeds_scroll, "Data Sources & Hardware")

        # Tab 4: Dedicated GPS Control, Live Status Log & Use GPS Position
        tab_gps = QWidget()
        v_gps = QVBoxLayout(tab_gps)
        v_gps.setContentsMargins(10, 10, 10, 10)
        v_gps.setSpacing(8)

        gps_ctrl_row = QHBoxLayout()
        gps_ctrl_row.setSpacing(8)
        self.btn_gps_start = QPushButton("Activate GPS")
        self.btn_gps_start.clicked.connect(self._start_gps_poll)
        self.btn_gps_stop = QPushButton("Deactivate GPS")
        self.btn_gps_stop.setEnabled(bool(self._aio and self._aio.gps_turned_on_by_app))
        self.btn_gps_stop.clicked.connect(self._stop_gps_poll)
        self.lbl_gps_state = QLabel(
            "Status: GPS Rail ON (ready)"
            if (self._aio and self._aio.gps_turned_on_by_app)
            else "Status: Idle (GPS OFF)"
        )
        self.lbl_gps_state.setWordWrap(True)
        gps_ctrl_row.addWidget(self.btn_gps_start)
        gps_ctrl_row.addWidget(self.btn_gps_stop)
        gps_ctrl_row.addWidget(self.lbl_gps_state, stretch=1)
        v_gps.addLayout(gps_ctrl_row)

        lbl_log_hdr = QLabel("GPS Status & Diagnostics Log:")
        v_gps.addWidget(lbl_log_hdr)

        self.gps_log = QPlainTextEdit()
        self.gps_log.setReadOnly(True)
        self.gps_log.setPlaceholderText(
            "Click 'Activate GPS' to enable the AIO v2 GPS power rail, check gpsd / UART NMEA, and watch live satellite status..."
        )
        v_gps.addWidget(self.gps_log, stretch=1)

        loc_lbl = QLabel("Current Location:")
        v_gps.addWidget(loc_lbl)

        self.gps_loc_edit = QLineEdit()
        self.gps_loc_edit.setReadOnly(True)
        self.gps_loc_edit.setPlaceholderText("Waiting for GPS fix...")
        v_gps.addWidget(self.gps_loc_edit)

        self.btn_use_gps = QPushButton("Use GPS Position")
        self.btn_use_gps.setEnabled(False)
        self.btn_use_gps.clicked.connect(self._apply_gps_position)
        v_gps.addWidget(self.btn_use_gps)

        tabs.addTab(tab_gps, "GPS")

        # Tab 5: Give tip (Ko-fi support)
        tab_tip = QWidget()
        v_tip = QVBoxLayout(tab_tip)
        v_tip.setContentsMargins(16, 16, 16, 16)
        v_tip.setSpacing(12)

        lbl_tip_hdr = QLabel("<b>Support uConsole ADS-B Radar</b>")
        lbl_tip_hdr.setStyleSheet("font-size:13pt;")
        v_tip.addWidget(lbl_tip_hdr)

        tip_lang = str(cfg.get("language", "en"))
        tip_msg = (
            "Wenn dir uConsole ADS-B Radar gefällt und nützlich ist, kannst du dem Ersteller "
            "gerne ein kleines Trinkgeld über Ko-fi geben. Vielen Dank!"
            if tip_lang == "de"
            else "If you enjoy using uConsole ADS-B Radar and find it useful, you can support the "
            "creator with a small tip on Ko-fi. Thank you!"
        )
        lbl_tip_body = QLabel(tip_msg)
        lbl_tip_body.setWordWrap(True)
        lbl_tip_body.setStyleSheet("font-size:10.5pt;")
        v_tip.addWidget(lbl_tip_body)

        lbl_tip_link = QLabel(
            '<a href="https://ko-fi.com/majorfinding" style="color:#38BDF8;">https://ko-fi.com/majorfinding</a>'
        )
        lbl_tip_link.setOpenExternalLinks(True)
        lbl_tip_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        lbl_tip_link.setStyleSheet("font-size:11pt;")
        v_tip.addWidget(lbl_tip_link)

        btn_kofi = QPushButton("Open Ko-fi (ko-fi.com/majorfinding)")
        btn_kofi.setMaximumWidth(320)
        btn_kofi.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://ko-fi.com/majorfinding"))
        )
        v_tip.addWidget(btn_kofi)
        v_tip.addStretch(1)

        tabs.addTab(tab_tip, "Give tip")

        root.addWidget(tabs)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _append_gps_log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.gps_log.appendPlainText(f"[{ts}] {msg}")
        sb = self.gps_log.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _set_gps_state_label(self, txt: str) -> None:
        self.lbl_gps_state.setText(f"Status: {txt}")

    def _on_gps_fix_update(self, lat: float, lon: float, info: str) -> None:
        self._gps_fix_coords = (lat, lon)
        lat_hemi = "N" if lat >= 0 else "S"
        lon_hemi = "E" if lon >= 0 else "W"
        self.gps_loc_edit.setText(f"{abs(lat):.5f}° {lat_hemi}, {abs(lon):.5f}° {lon_hemi}  ({info})")
        self.btn_use_gps.setEnabled(True)
        self.lbl_gps_state.setText("Status: GPS Fix acquired")

    def _start_gps_poll(self) -> None:
        if self._gps_running:
            return
        self._gps_running = True
        self._gps_stop_event.clear()
        self.btn_gps_start.setEnabled(False)
        self.btn_gps_stop.setEnabled(True)
        self._set_gps_state_label("Activating GPS & acquiring fix...")
        allow_hook = self.aio_gps_chk.isChecked()

        def _worker() -> None:
            attempt = 0
            while not self._gps_stop_event.is_set():
                attempt += 1
                self._gps_log_sig.emit(f"--- GPS scan #{attempt} ---")
                pos, msg = query_uconsole_gps(
                    self._aio,
                    allow_rail_hook=allow_hook,
                    status_cb=lambda line: self._gps_log_sig.emit(line),
                )
                if self._gps_stop_event.is_set():
                    break
                if pos is not None:
                    lat, lon = pos
                    self._gps_fix_sig.emit(lat, lon, msg)
                    self._gps_state_sig.emit("GPS Fix acquired (updating every 4s)")
                    self._gps_stop_event.wait(4.0)
                else:
                    self._gps_state_sig.emit("Searching for satellites...")
                    self._gps_stop_event.wait(2.5)
            self._gps_running = False

        threading.Thread(target=_worker, daemon=True).start()

    def _stop_gps_poll(self) -> None:
        self._gps_stop_event.set()
        self._gps_running = False
        self.btn_gps_start.setEnabled(True)
        self.btn_gps_stop.setEnabled(False)
        if self._aio is not None and self._aio.gps_turned_on_by_app:
            _, rail_msg = self._aio.set_gps(False, True)
            self._append_gps_log(rail_msg or "AIO v2 GPS Rail OFF")
        else:
            self._append_gps_log("GPS polling stopped.")
        self._set_gps_state_label("GPS stopped (OFF)")

    def _apply_gps_position(self) -> None:
        if self._gps_fix_coords is None:
            return
        lat, lon = self._gps_fix_coords
        self._gps_stop_event.set()
        self._gps_running = False
        self.lat_edit.setText(f"{lat:.5f}")
        self.lon_edit.setText(f"{lon:.5f}")
        self.lbl_edit.setText("GPS Position")
        self._gps_used = True
        self.accept()

    def done(self, result: int) -> None:  # type: ignore[override]
        self._gps_stop_event.set()
        self._gps_running = False
        super().done(result)

    def _search_airports_catalog(self) -> None:
        q = self.apt_search_edit.text().strip()
        results = search_airports_catalog(q, limit=25)
        self.search_results_list.clear()
        for a in results:
            rw = ", ".join(f"{int(round(r['heading_deg']))}°" for r in a.get("runways", []))
            city = a.get("city", "")
            code = f"{a['iata']}/{a['icao']}" if a.get("iata") else a["icao"]
            txt = f"{code} — {a['name']} ({city}) · RWY: {rw}"
            item = QListWidgetItem(txt)
            item.setData(Qt.ItemDataRole.UserRole, a)
            self.search_results_list.addItem(item)
        has_res = len(results) > 0
        self.search_results_list.setVisible(has_res)
        self.btn_save_found.setVisible(has_res)
        if has_res:
            self.search_results_list.setCurrentRow(0)

    def _save_search_result(self, item: Optional[QListWidgetItem]) -> None:
        if not item:
            return
        a = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(a, dict):
            return
        entry = {
            "iata": str(a.get("iata") or "").strip().upper()[:4],
            "icao": a["icao"],
            "name": a["name"],
            "lat": float(a["lat"]),
            "lon": float(a["lon"]),
            "runways": list(a.get("runways") or [{"heading_deg": 90.0, "length_nm": 1.8}]),
        }
        self.airports = [entry] + [x for x in self.airports if x["icao"] != entry["icao"]]
        self._refresh_apt_list()
        self._rebuild_preset_combo()

    def _rebuild_preset_combo(self) -> None:
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("Custom / Keep Current", None)
        for a in self.airports:
            iata_s = str(a.get("iata") or "").strip()
            code = f"{iata_s}/{a['icao']}" if iata_s else a["icao"]
            self.preset_combo.addItem(f"{code} — {a['name']}", a)
        self.preset_combo.blockSignals(False)

    def _refresh_apt_list(self) -> None:
        self.apt_list.clear()
        for a in self.airports:
            rw = ", ".join(f"{int(round(r['heading_deg']))}°" for r in a.get("runways", []))
            iata_s = str(a.get("iata") or "").strip() or "—"
            txt = f"{iata_s:4s} {a['icao']:6s} {a['name']:20s} ({a['lat']:.3f}, {a['lon']:.3f}) RWY: {rw}"
            item = QListWidgetItem(txt)
            item.setData(Qt.ItemDataRole.UserRole, a["icao"])
            self.apt_list.addItem(item)

    def _on_preset(self, idx: int) -> None:
        data = self.preset_combo.itemData(idx)
        if isinstance(data, dict):
            self.lbl_edit.setText(str(data["icao"]))
            self.lat_edit.setText(f"{float(data['lat']):.4f}")
            self.lon_edit.setText(f"{float(data['lon']):.4f}")

    def _add_airport(self) -> None:
        iata = re.sub(r"[^A-Z0-9]", "", self.a_iata.text().strip().upper())[:4]
        icao = self.a_icao.text().strip().upper()[:6]
        if not icao:
            return
        if not iata:
            iata = _lookup_known_iata(icao)
        try:
            lat = float(self.a_lat.text().strip())
            lon = float(self.a_lon.text().strip())
        except ValueError:
            return
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return
        try:
            ln = max(0.4, min(4.0, float(self.a_len.text().strip())))
        except ValueError:
            ln = 1.8
        rwys = []
        for token in self.a_hdg.text().replace("/", ",").split(","):
            token = token.strip()
            if not token:
                continue
            try:
                rwys.append({"heading_deg": float(token) % 360.0, "length_nm": ln})
            except ValueError:
                pass
        if not rwys:
            rwys = [{"heading_deg": 90.0, "length_nm": ln}]
        entry = {
            "iata": iata,
            "icao": icao,
            "name": self.a_name.text().strip() or icao,
            "lat": lat,
            "lon": lon,
            "runways": rwys,
        }
        self.airports = [entry] + [a for a in self.airports if a["icao"] != icao]
        self._refresh_apt_list()
        self._rebuild_preset_combo()

    def _center_selected_airport(self) -> None:
        item = self.apt_list.currentItem()
        if not item:
            return
        icao = item.data(Qt.ItemDataRole.UserRole)
        match = next((a for a in self.airports if a["icao"] == icao), None)
        if match:
            self.lbl_edit.setText(match["icao"])
            self.lat_edit.setText(f"{match['lat']:.4f}")
            self.lon_edit.setText(f"{match['lon']:.4f}")

    def _remove_selected_airport(self) -> None:
        item = self.apt_list.currentItem()
        if not item:
            return
        icao = item.data(Qt.ItemDataRole.UserRole)
        self.airports = [a for a in self.airports if a["icao"] != icao]
        self._refresh_apt_list()
        self._rebuild_preset_combo()

    def _reset_airports(self) -> None:
        self.airports = default_airports()
        self._refresh_apt_list()
        self._rebuild_preset_combo()

    def result_config(self) -> Dict[str, Any]:
        out = dict(self.cfg)
        out["language"] = self.lang_combo.currentData()
        out["units"] = self.units_combo.currentData()
        out["font_size_offset"] = int(self.font_combo.currentData())
        try:
            lat = float(self.lat_edit.text().strip())
            lon = float(self.lon_edit.text().strip())
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                out["center_lat"] = lat
                out["center_lon"] = lon
        except ValueError:
            pass
        lbl_val = self.lbl_edit.text().strip()[:16] or "CENTER"
        out["center_label"] = lbl_val
        if self._gps_used or lbl_val == "GPS Position":
            out["location_source"] = "gps"
        elif out.get("location_source") == "gps":
            out["location_source"] = "manual"
        out["weather_icao"] = re.sub(r"[^A-Z0-9]", "", self.wx_icao_edit.text().upper())[:4]
        out["poll_interval_sec"] = self.poll_spin.value()
        out["online_source"] = str(self.online_src_combo.currentData() or "airplanes.live")
        out["online_auto_fallback"] = self.fallback_chk.isChecked()
        out["local_feed_type"] = self.feed_combo.currentData()
        out["local_json_url"] = self.json_edit.text().strip()
        out["local_beast_host"] = self.beast_host_edit.text().strip() or "127.0.0.1"
        out["local_beast_port"] = self.beast_port_spin.value()
        out["local_auto_launch_decoder"] = self.autolaunch_chk.isChecked()
        out["aiov2_sdr_control"] = self.aio_chk.isChecked()
        out["aiov2_gps_control"] = self.aio_gps_chk.isChecked()
        out["show_airports"] = self.apt_chk.isChecked()
        out["show_weather"] = self.wx_chk.isChecked()
        out["show_coastlines"] = self.coast_chk.isChecked()
        out["show_sweep"] = self.sweep_chk.isChecked()
        out["show_map_underlay"] = self.map_chk.isChecked()
        out["map_opacity"] = int(self.map_opacity_slider.value())
        out["map_style"] = str(self.map_style_combo.currentData() or "dark-atc")
        out["map_tile_dir"] = self.map_tile_dir_edit.text().strip() or str(DEFAULT_TILE_DIR)
        out["custom_rings_enabled"] = self.custom_rings_chk.isChecked()
        out["custom_rings"] = sanitize_custom_rings([sp.value() for sp in self.ring_spins])
        out["exclude_type_gnd"] = self.excl_gnd_chk.isChecked()
        out["exclude_type_twr"] = self.excl_twr_chk.isChecked()
        out["exclude_type_custom1_enabled"] = self.excl_c1_chk.isChecked()
        out["exclude_type_custom1"] = re.sub(r"[^A-Z0-9]", "", self.excl_c1_edit.text().upper())[:8]
        out["exclude_type_custom2_enabled"] = self.excl_c2_chk.isChecked()
        out["exclude_type_custom2"] = re.sub(r"[^A-Z0-9]", "", self.excl_c2_edit.text().upper())[:8]
        out["web_ui_enabled"] = self.web_chk.isChecked()
        out["web_ui_host"] = str(self.web_host_combo.currentData() or "127.0.0.1")
        out["web_ui_port"] = self.web_port_spin.value()
        out["airports"] = self.airports
        return out


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self.setWindowTitle(APP_NAME)
        self.resize(1280, 720)
        self.setMinimumSize(1280, 720)

        self.aircraft_all: List[Aircraft] = []
        self.aircraft_visible: List[Aircraft] = []
        self.trail_cache: Dict[str, List[Tuple[float, float]]] = {}
        self._hex_meta_cache: Dict[str, Tuple[str, str]] = {}
        self._hex_lookup_inflight: set[str] = set()
        self.selected_icao: Optional[str] = None
        self.sort_key: str = "distance"
        self.sort_asc: bool = True
        self.gps_active: bool = (
            str(self.cfg.get("location_source", "")) == "gps"
            or str(self.cfg.get("center_label", "")) == "GPS Position"
        )
        self.follow_active: bool = False
        self.status_notice: str = ""
        self.sdr_rail_on: bool = False
        self.weather_data: Optional[Dict[str, Any]] = None
        self.weather_loading: bool = False

        self.aio = AioV2Controller()
        self.decoder_mgr = LocalDecoderManager()
        self.tile_provider = TileProvider(str(self.cfg.get("map_tile_dir", DEFAULT_TILE_DIR)))
        self.beast = BeastTcpReader()
        self.demo = DemoTrafficSimulator(self.cfg["center_lat"], self.cfg["center_lon"])
        self.signals = DataFetcherSignals()
        self.signals.data_ready.connect(self._on_data_ready)
        self.signals.error_occurred.connect(self._on_fetch_error)
        self.signals.gps_ready.connect(self._on_gps_ready)
        self.signals.weather_ready.connect(self._on_weather_ready)
        self.signals.web_config_updated.connect(self._apply_external_config)
        self.signals.tile_ready.connect(self._on_tile_ready)

        self.web_ui = LocalWebConfigServer(
            get_cfg=lambda: dict(self.cfg),
            on_update=lambda next_cfg: self.signals.web_config_updated.emit(next_cfg),
            tile_provider=self.tile_provider,
            gps_query_fn=lambda: query_uconsole_gps(
                self.aio, bool(self.cfg.get("aiov2_gps_control", True))
            ),
        )

        self._build_ui()
        self._apply_theme()
        self._sync_scope_settings()
        self._sync_web_ui()

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_data)
        self.poll_timer.start(int(self.cfg["poll_interval_sec"]) * 1000)

        self.fast_timer = QTimer(self)
        self.fast_timer.timeout.connect(self._on_fast_tick)
        self.fast_timer.start(1000)

        self.weather_timer = QTimer(self)
        self.weather_timer.timeout.connect(self._poll_weather)
        self.weather_timer.start(300_000)  # refresh METAR every 5 minutes

        self._apply_mode_hooks()
        self._poll_data()
        self._poll_weather()

        if self.cfg.get("fullscreen"):
            self.showFullScreen()

    def _tr(self) -> Dict[str, Any]:
        return UI_STRINGS.get(str(self.cfg.get("language", "en")), UI_STRINGS["en"])

    def _font_offset(self) -> int:
        return max(0, min(4, int(self.cfg.get("font_size_offset", 3))))

    def _sync_web_ui(self) -> None:
        if self.cfg.get("web_ui_enabled", True):
            self.web_ui.start(
                str(self.cfg.get("web_ui_host", "127.0.0.1")),
                int(self.cfg.get("web_ui_port", 8088)),
            )
            if self.web_ui.status.startswith("Failed"):
                self._set_notice(f"Web UI: {self.web_ui.status}")
        else:
            self.web_ui.stop()

    def _apply_external_config(self, next_cfg: Dict[str, Any]) -> None:
        self.cfg = next_cfg
        self.follow_active = False
        self.gps_active = (
            str(self.cfg.get("location_source", "")) == "gps"
            or str(self.cfg.get("center_label", "")) == "GPS Position"
        )
        save_config(self.cfg)
        self.poll_timer.setInterval(int(self.cfg["poll_interval_sec"]) * 1000)
        self.beast.update_reference(self.cfg["center_lat"], self.cfg["center_lon"])
        self._apply_theme()
        self._sync_scope_settings()
        self._apply_mode_hooks()
        if self.cfg["mode"] == "demo":
            self.demo.reset(self.cfg["center_lat"], self.cfg["center_lon"])
        self._poll_data()
        self._poll_weather()
        self._refresh_views()
        self._set_notice("Config updated from Browser Web UI")

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        h_layout = QHBoxLayout(root)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(0)

        self.scope = RadarScopeWidget(tile_provider=self.tile_provider)
        self.scope.on_tile_loaded_cb = lambda: self.signals.tile_ready.emit()
        self.scope.aircraft_selected.connect(self._select_aircraft)
        self.scope.zoom_requested.connect(self._step_range)
        self.scope.center_panned.connect(self._on_scope_panned)
        h_layout.addWidget(self.scope)

        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(580)
        sb = QVBoxLayout(self.sidebar)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(0)

        self.status_bar_frame = QFrame()
        st_l = QHBoxLayout(self.status_bar_frame)
        st_l.setContentsMargins(10, 0, 10, 0)
        self.lbl_status_left = QLabel()
        self.lbl_status_right = QLabel()
        self.lbl_status_right.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        st_l.addWidget(self.lbl_status_left)
        st_l.addWidget(self.lbl_status_right)
        sb.addWidget(self.status_bar_frame)

        self.ctrl_frame = QFrame()
        cl = QHBoxLayout(self.ctrl_frame)
        cl.setContentsMargins(5, 3, 5, 3)
        cl.setSpacing(2)

        self.btn_zoom_in = QPushButton("-")
        self.btn_zoom_out = QPushButton("+")
        self.btn_mode = QPushButton("M")
        self.btn_theme = QPushButton("T")
        self.btn_labels = QPushButton("L")
        self.btn_units = QPushButton("U")
        self.btn_map = QPushButton("B:MAP")
        self.btn_weather = QPushButton("W:WX")
        self.btn_cfg = QPushButton("[C]")

        self.btn_zoom_in.clicked.connect(lambda: self._step_range(-1))
        self.btn_zoom_out.clicked.connect(lambda: self._step_range(1))
        self.btn_mode.clicked.connect(self._cycle_mode)
        self.btn_theme.clicked.connect(self._cycle_theme)
        self.btn_labels.clicked.connect(self._cycle_label_mode)
        self.btn_units.clicked.connect(self._toggle_units)
        self.btn_map.clicked.connect(self._toggle_map_underlay)
        self.btn_weather.clicked.connect(self._toggle_weather)
        self.btn_cfg.clicked.connect(self._open_config)

        for btn in (
            self.btn_zoom_in, self.btn_zoom_out, self.btn_mode, self.btn_theme,
            self.btn_labels, self.btn_units, self.btn_map, self.btn_weather,
            self.btn_cfg,
        ):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            cl.addWidget(btn)
        sb.addWidget(self.ctrl_frame)

        # Toggleable Airport Weather (METAR) Strip
        self.weather_frame = QFrame()
        wl = QVBoxLayout(self.weather_frame)
        wl.setContentsMargins(10, 4, 10, 4)
        wl.setSpacing(1)
        wx_top = QHBoxLayout()
        wx_top.setSpacing(6)
        self.lbl_wx_main = QLabel("")
        self.lbl_wx_main.setObjectName("wxMain")
        self.lbl_wx_right = QLabel("")
        self.lbl_wx_right.setObjectName("wxMain")
        self.lbl_wx_right.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        wx_top.addWidget(self.lbl_wx_main, stretch=1)
        wx_top.addWidget(self.lbl_wx_right)
        self.lbl_wx_raw = QLabel("")
        self.lbl_wx_raw.setObjectName("wxRaw")
        wl.addLayout(wx_top)
        wl.addWidget(self.lbl_wx_raw)
        sb.addWidget(self.weather_frame)

        self.lbl_notice = QLabel("")
        self.lbl_notice.setContentsMargins(10, 3, 10, 3)
        self.lbl_notice.setVisible(False)
        sb.addWidget(self.lbl_notice)

        self.table = QTableWidget(0, 6)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Pixel-exact custom cell delegate:
        # Col 0 (CALLSIGN): 5px left inset, left-aligned (matching CALLSIGN header)
        # Cols 1-5 (ALT..V/S): shifted 4px left (8px right inset vs 4px header padding)
        main_win = self

        class _RadarTableDelegate(QStyledItemDelegate):
            def paint(self, painter, option, index) -> None:  # type: ignore[override]
                t_pal = THEMES.get(main_win.cfg["theme"], THEMES["atc-green"])
                is_sel = bool(option.state & QStyle.StateFlag.State_Selected)
                painter.save()
                bg = QColor(t_pal["bg_selected"] if is_sel else t_pal["bg_panel"])
                painter.fillRect(option.rect, bg)
                text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
                fg = index.data(Qt.ItemDataRole.ForegroundRole)
                if isinstance(fg, QBrush):
                    pen_color = fg.color()
                elif isinstance(fg, QColor):
                    pen_color = fg
                else:
                    pen_color = QColor(t_pal["text_primary"])
                painter.setFont(option.font)
                col_idx = index.column()
                if col_idx == 0:
                    rect = option.rect.adjusted(5, 0, -2, 0)
                    painter.setClipRect(rect)
                    cs_color = QColor(t_pal["text_primary"] if is_sel else t_pal["text_secondary"])
                    painter.setPen(cs_color)
                    align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                    painter.drawText(rect, align, text)
                    ac_type = str(index.data(Qt.ItemDataRole.UserRole + 1) or "").strip()
                    if ac_type:
                        cs_w = QFontMetrics(option.font).horizontalAdvance(text)
                        type_rect = rect.adjusted(cs_w + 5, 0, 0, 0)
                        if type_rect.width() > 8:
                            type_font = QFont(option.font)
                            base_sz = type_font.pointSizeF()
                            if base_sz > 0:
                                type_font.setPointSizeF(max(7.0, base_sz - 2.0))
                            type_font.setBold(False)
                            painter.setFont(type_font)
                            painter.setPen(QColor(t_pal["text_muted"]))
                            painter.drawText(type_rect, align, ac_type)
                else:
                    painter.setPen(pen_color)
                    rect = option.rect.adjusted(0, 0, -8, 0)
                    align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    painter.drawText(rect, align, text)
                painter.restore()

        self._tbl_delegate = _RadarTableDelegate(self.table)
        self.table.setItemDelegate(self._tbl_delegate)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
        hdr.sectionClicked.connect(self._on_header_clicked)
        self.table.cellClicked.connect(self._on_row_clicked)
        sb.addWidget(self.table, stretch=1)

        self.detail_frame = QFrame()
        self.detail_frame.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        dl = QVBoxLayout(self.detail_frame)
        dl.setContentsMargins(12, 5, 12, 5)
        dl.setSpacing(4)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(6)
        self.lbl_det_title = QLabel()
        self.btn_det_details = QPushButton("Details")
        self.btn_det_details.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_det_details.setVisible(False)
        self.btn_det_details.clicked.connect(self._open_aircraft_details)
        self.btn_det_follow = QPushButton("Follow")
        self.btn_det_follow.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_det_follow.setVisible(False)
        self.btn_det_follow.clicked.connect(self._toggle_follow)
        hdr_row.addWidget(self.lbl_det_title, stretch=1)
        hdr_row.addWidget(self.btn_det_details)
        hdr_row.addWidget(self.btn_det_follow)
        dl.addLayout(hdr_row)

        grid = QGridLayout()
        grid.setContentsMargins(0, 1, 0, 1)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self.det_captions: Dict[str, QLabel] = {}
        self.det_fields: Dict[str, QLabel] = {}
        specs = [
            ("alt", 0, 0), ("spd", 0, 1), ("hdg", 0, 2), ("vr", 0, 3),
            ("dist", 1, 0), ("brg", 1, 1), ("pos", 1, 2),
        ]
        for key, r, c in specs:
            box = QVBoxLayout()
            box.setSpacing(0)
            cap = QLabel("")
            cap.setObjectName("detCaption")
            val = QLabel("—")
            val.setObjectName("detValue")
            box.addWidget(cap)
            box.addWidget(val)
            self.det_captions[key] = cap
            self.det_fields[key] = val
            grid.addLayout(box, r, c, 1, 2 if key == "pos" else 1)
        dl.addLayout(grid)

        self.lbl_keys = QLabel("")
        self.lbl_keys.setObjectName("keyHint")
        self.lbl_keys.setWordWrap(False)
        dl.addWidget(self.lbl_keys)

        sb.addWidget(self.detail_frame, stretch=0)
        h_layout.addWidget(self.sidebar)

    def _apply_theme(self) -> None:
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        pt = self._font_offset()
        base_pt = 9 + pt
        btn_pt = 8 + min(3, pt)
        tbl_pt = 9.5 + pt
        hdr_pt = 8.5 + min(3, pt)
        cap_pt = 7.5 + min(2.5, pt)
        val_pt = 10.5 + min(3.5, pt)
        key_pt = 8.5 + min(2.5, pt)
        wx_pt = 8.5 + min(3, pt)
        wx_raw_pt = 7.5 + min(2.5, pt)

        self.status_bar_frame.setFixedHeight(40 + pt * 2)
        self.ctrl_frame.setFixedHeight(36 + pt * 2)

        # Shift ALT..V/S ~6px left (shrinking Callsign right edge by ~4pt) so V/S has generous room
        col_widths = (
            (1, 82 + pt * 4),
            (2, 60 + pt * 4),
            (3, 62 + pt * 4),
            (4, 56 + pt * 3),
            (5, 56 + pt * 3),
        )
        for col, width in col_widths:
            self.table.setColumnWidth(col, width)

        self.scope.theme = t
        self.scope.font_size_offset = pt
        self.scope.update()

        self.setStyleSheet(
            f"""
            QMainWindow, QWidget {{
                background-color: {t['bg_panel']};
                color: {t['text_primary']};
                font-family: "DejaVu Sans Mono", "JetBrains Mono", "Liberation Mono", monospace;
                font-size: {base_pt}pt;
            }}
            QFrame {{ border: none; }}
            QPushButton {{
                background-color: {t['bg_panel_alt']};
                color: {t['text_secondary']};
                border: 1px solid {t['border']};
                padding: 2px 4px;
                font-size: {btn_pt}pt;
                font-weight: 600;
            }}
            QPushButton:hover {{ border-color: {t['accent']}; color: {t['text_primary']}; }}
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget, QPlainTextEdit {{
                background-color: {t['bg_canvas']};
                color: {t['text_primary']};
                border: 1px solid {t['border']};
                padding: 3px 6px;
                font-size: {max(9, base_pt - 1)}pt;
            }}
            QTableWidget {{
                background-color: {t['bg_panel']};
                color: {t['text_primary']};
                selection-background-color: {t['bg_selected']};
                selection-color: {t['text_primary']};
                border-top: 1px solid {t['border']};
                border-bottom: 1px solid {t['border_strong']};
                font-size: {tbl_pt}pt;
            }}
            QHeaderView::section {{
                background-color: {t['bg_panel_alt']};
                color: {t['text_muted']};
                border: none;
                border-bottom: 1px solid {t['border']};
                padding: 4px 4px;
                font-size: {hdr_pt}pt;
                font-weight: 700;
            }}
            QHeaderView::section:first {{
                padding-left: 5px;
                text-align: left;
            }}
            QLabel#wxMain {{ color: {t['text_primary']}; font-size: {wx_pt}pt; }}
            QLabel#wxRaw {{ color: {t['text_muted']}; font-size: {wx_raw_pt}pt; }}
            QLabel#detCaption {{ color: {t['text_muted']}; font-size: {cap_pt}pt; }}
            QLabel#detValue {{ color: {t['text_primary']}; font-size: {val_pt}pt; font-weight: 700; }}
            QLabel#keyHint {{ color: {t['text_muted']}; font-size: {key_pt}pt; border-top: 1px solid {t['border']}; padding-top: 3px; }}
            """
        )
        self.status_bar_frame.setStyleSheet(
            f"background-color: {t['bg_panel_alt']}; border-bottom: 1px solid {t['border']};"
        )
        self.weather_frame.setStyleSheet(
            f"background-color: {t['bg_panel_alt']}; border-bottom: 1px solid {t['border']};"
        )
        self.detail_frame.setStyleSheet(
            f"background-color: {t['bg_panel_alt']}; border-top: 1px solid {t['border_strong']};"
        )
        self.lbl_notice.setStyleSheet(
            f"background-color: {t['bg_panel_alt']}; color: {t['alt_low']}; border-bottom: 1px solid {t['border']};"
        )
        self._refresh_weather_bar()
        self._refresh_header_labels()

    def _on_tile_ready(self) -> None:
        self.scope._on_tile_ready()

    def _sync_scope_settings(self) -> None:
        self.tile_provider.set_tile_dir(str(self.cfg.get("map_tile_dir", DEFAULT_TILE_DIR)))
        self.scope.range_nm = effective_range_nm(self.cfg)
        self.scope.custom_rings_enabled = bool(self.cfg.get("custom_rings_enabled", False))
        self.scope.custom_rings = sanitize_custom_rings(self.cfg.get("custom_rings"))
        self.scope.language = str(self.cfg.get("language", "en"))
        self.scope.label_mode = str(self.cfg["label_mode"])
        self.scope.units = str(self.cfg["units"])
        self.scope.font_size_offset = self._font_offset()
        self.scope.center_lat = float(self.cfg["center_lat"])
        self.scope.center_lon = float(self.cfg["center_lon"])
        self.scope.center_label = (
            "GPS Position"
            if self.gps_active or str(self.cfg.get("location_source", "")) == "gps"
            else format_airport_display_code(str(self.cfg["center_label"]), self.cfg.get("airports"))
        )
        self.scope.show_airports = bool(self.cfg["show_airports"])
        self.scope.show_coastlines = bool(self.cfg["show_coastlines"])
        self.scope.show_sweep = bool(self.cfg["show_sweep"])
        self.scope.show_map_underlay = bool(self.cfg.get("show_map_underlay", False))
        self.scope.map_opacity = max(0, min(100, int(self.cfg.get("map_opacity", 45))))
        self.scope.map_style = str(self.cfg.get("map_style", "dark-atc"))
        self.scope.airports = list(self.cfg.get("airports", default_airports()))
        self.scope.update()
        self._refresh_weather_bar()
        self._refresh_header_labels()

    def _apply_mode_hooks(self) -> None:
        mode = self.cfg["mode"]
        if mode == "local":
            allow_sdr_hook = bool(self.cfg["aiov2_sdr_control"])
            on, msg = self.aio.set_sdr(True, allow_sdr_hook)
            self.sdr_rail_on = on
            notices = [msg] if msg else []
            if bool(self.cfg.get("local_auto_launch_decoder", True)):
                ok_dec, dec_msg = self.decoder_mgr.ensure_running(
                    beast_host=str(self.cfg.get("local_beast_host", "127.0.0.1")),
                    beast_port=int(self.cfg.get("local_beast_port", 30005)),
                    json_url=str(self.cfg.get("local_json_url", "")),
                    feed_type=str(self.cfg.get("local_feed_type", "beast")),
                    sdr_hook_enabled=allow_sdr_hook,
                )
                if dec_msg:
                    notices.append(dec_msg)
            if notices:
                self._set_notice(" · ".join(notices))
            if self.cfg["local_feed_type"] == "beast":
                self.beast.start(
                    self.cfg["local_beast_host"],
                    int(self.cfg["local_beast_port"]),
                    float(self.cfg["center_lat"]),
                    float(self.cfg["center_lon"]),
                )
            else:
                self.beast.stop()
        else:
            self.beast.stop()
            self.decoder_mgr.stop()
            if self.aio.rail_turned_on_by_app:
                on, msg = self.aio.set_sdr(False, True)
                self.sdr_rail_on = on
                if msg:
                    self._set_notice(msg)
            else:
                self.sdr_rail_on = False

    def _set_notice(self, text: str) -> None:
        self.status_notice = text
        self.lbl_notice.setText(text)
        self.lbl_notice.setVisible(bool(text))

    def _poll_weather(self) -> None:
        if not self.cfg.get("show_weather", True):
            self.weather_frame.setVisible(False)
            return
        icao = resolve_weather_icao(self.cfg)
        self.weather_loading = True
        self._refresh_weather_bar()
        threading.Thread(
            target=lambda: self.signals.weather_ready.emit(fetch_airport_metar(icao)),
            daemon=True,
        ).start()

    def _on_weather_ready(self, data: Optional[Dict[str, Any]]) -> None:
        self.weather_loading = False
        if data:
            self.weather_data = data
        self._refresh_weather_bar()

    def _refresh_weather_bar(self) -> None:
        show_wx = bool(self.cfg.get("show_weather", True))
        self.weather_frame.setVisible(show_wx)
        if not show_wx:
            return
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        s = self._tr()
        wx = self.weather_data
        if not wx:
            self.lbl_wx_main.setText(s["wx_loading"] if self.weather_loading else s["wx_unavailable"])
            self.lbl_wx_right.setText(
                format_airport_display_code(resolve_weather_icao(self.cfg), self.cfg.get("airports"))
            )
            self.lbl_wx_raw.setText("")
            return

        cat = str(wx.get("flight_category") or "VFR").upper()
        cat_col = {
            "VFR": t["accent"],
            "MVFR": t["alt_high"],
            "IFR": t["alt_low"],
            "LIFR": t["alert"],
        }.get(cat, t["text_secondary"])

        metric = self.cfg.get("units") == "metric"
        wspd = wx.get("wind_kt")
        wdir = wx.get("wind_dir")
        wgst = wx.get("wind_gust_kt")
        if wspd is None:
            wind_s = "WIND —"
        elif wspd == 0:
            wind_s = "CALM"
        else:
            d_s = "VRB" if wdir == "VRB" else (f"{int(wdir):03d}°" if isinstance(wdir, (int, float)) else "—")
            if metric:
                sp = int(round(wspd * KT_TO_KMH))
                gs = f"G{int(round(wgst * KT_TO_KMH))}" if wgst else ""
                wind_s = f"{d_s} {sp}{gs}km/h"
            else:
                gs = f"G{int(wgst)}" if wgst else ""
                wind_s = f"{d_s} {int(wspd)}{gs}kt"

        tc = wx.get("temp_c")
        dc = wx.get("dewpoint_c")
        temp_s = f"{tc}°/{dc}°C" if (tc is not None and dc is not None) else (f"{tc}°C" if tc is not None else "")
        qnh = wx.get("qnh_hpa")
        qnh_s = f"Q{qnh}" if qnh else ""
        sky_s = str(wx.get("sky") or "")
        wx_code = format_airport_display_code(str(wx.get("icao") or ""), self.cfg.get("airports"))

        self.lbl_wx_main.setText(
            f"<b style='color:{t['accent']}'>{wx_code}</b> "
            f"<b style='color:{cat_col}'>[{cat}]</b> "
            f"{wind_s}  <span style='color:{t['text_secondary']}'>{temp_s}</span>"
        )
        self.lbl_wx_right.setText(
            f"<span style='color:{t['text_secondary']}'>{qnh_s} {sky_s}</span>".strip()
        )
        raw_txt = str(wx.get("raw") or "")
        if len(raw_txt) > 64:
            raw_txt = raw_txt[:63] + "…"
        self.lbl_wx_raw.setText(raw_txt)

    def _on_fast_tick(self) -> None:
        mode = self.cfg["mode"]
        if mode == "demo":
            items = self.demo.step(self.cfg["center_lat"], self.cfg["center_lon"], 1.0)
            self._on_data_ready(items, "")
        elif mode == "local" and self.cfg["local_feed_type"] == "beast":
            self.decoder_mgr.check_alive(sdr_hook_enabled=bool(self.cfg.get("aiov2_sdr_control", True)))
            items = self.beast.snapshot()
            if items:
                notice = ""
            elif not self.beast.connected and self.decoder_mgr.last_error:
                notice = self.decoder_mgr.last_error
            else:
                notice = self.beast.status
            self._on_data_ready(items, notice)

    def _poll_data(self) -> None:
        mode = self.cfg["mode"]
        if mode == "demo":
            return
        if mode == "local" and self.cfg["local_feed_type"] == "beast":
            return
        threading.Thread(target=self._poll_worker, args=(mode,), daemon=True).start()

    def _poll_worker(self, mode: str) -> None:
        c_lat = float(self.cfg["center_lat"])
        c_lon = float(self.cfg["center_lon"])
        rng = min(250, max(25, int(round(effective_range_nm(self.cfg)))))
        now = time.time()

        if mode == "online":
            pref = str(self.cfg.get("online_source", "airplanes.live"))
            allow_fb = bool(self.cfg.get("online_auto_fallback", True))
            ordered = [pref] + ([k for k in ONLINE_SOURCES if k != pref] if allow_fb else [])
            last_err = "No online API reachable"
            for key in ordered:
                src_name, tmpl = ONLINE_ENDPOINTS_MAP[key]
                url = tmpl.format(lat=c_lat, lon=c_lon, dist=rng)
                try:
                    payload = fetch_json_url(url, timeout=5.5)
                    raw_list = payload.get("ac") or payload.get("aircraft") or []
                    parsed = self._parse_adsb_list(raw_list, c_lat, c_lon, src_name, now)
                    self.signals.data_ready.emit(parsed, "")
                    return
                except Exception as exc:
                    last_err = f"{src_name}: {exc}"
            self.signals.error_occurred.emit(
                f"Offline / API error ({last_err}) — press [M] for Demo/Local"
            )
            return

        if mode == "local":
            allow_sdr_hook = bool(self.cfg.get("aiov2_sdr_control", True))
            self.decoder_mgr.check_alive(sdr_hook_enabled=allow_sdr_hook)
            target = str(self.cfg["local_json_url"]).strip()
            candidates: List[str] = [target] if target else []
            for fallback_path in (
                self.decoder_mgr.json_file_path,
                "/run/readsb/aircraft.json",
                "/run/dump1090-fa/aircraft.json",
                "/run/dump1090-mutability/aircraft.json",
            ):
                if fallback_path and fallback_path not in candidates and os.path.exists(fallback_path):
                    candidates.append(fallback_path)
            for cand in candidates:
                try:
                    if cand.startswith(("http://", "https://")):
                        payload = fetch_json_url(cand, timeout=2.5)
                    else:
                        with open(cand, "r", encoding="utf-8") as fh:
                            payload = json.load(fh)
                    raw_list = payload.get("aircraft") or payload.get("ac") or []
                    parsed = self._parse_adsb_list(raw_list, c_lat, c_lon, "LOCAL-SDR", now)
                    self.signals.data_ready.emit(parsed, "")
                    return
                except Exception:
                    pass

            if self.decoder_mgr.is_starting():
                self.signals.error_occurred.emit(
                    "Starting local SDR decoder (waiting for aircraft.json)..."
                )
                return
            if self.decoder_mgr.last_error:
                self.signals.error_occurred.emit(f"Local SDR error: {self.decoder_mgr.last_error}")
                return
            beast_port = int(self.cfg.get("local_beast_port", 30005))
            if self.decoder_mgr._port_open("127.0.0.1", beast_port):
                self.signals.error_occurred.emit(
                    f"Local JSON ({target}) unavailable, but Beast TCP :{beast_port} is active — "
                    "switch Local Feed Protocol to Mode-S Beast TCP in Web UI -> Data Sources."
                )
                return
            if shutil.which("aiov2_ctl") and not allow_sdr_hook:
                self.signals.error_occurred.emit(
                    f"Local feed unreachable ({target}) — AIO v2 SDR Power Hook is OFF; "
                    "enable it & switch to Mode-S Beast TCP in Web UI -> Data Sources."
                )
                return
            hint = (
                "Switch Local Feed Protocol to Mode-S Beast TCP (:30005) & enable AIO v2 SDR Hook "
                "in Web UI -> Data Sources, or press [M] for Online/Demo."
            )
            self.signals.error_occurred.emit(f"Local feed unreachable ({target}): {hint}")

    def _parse_adsb_list(
        self, raw_list: List[Dict[str, Any]], c_lat: float, c_lon: float, src: str, now: float
    ) -> List[Aircraft]:
        out: List[Aircraft] = []
        for item in raw_list:
            lat = item.get("lat")
            lon = item.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            icao = str(item.get("hex", "")).upper().strip()
            if not icao:
                continue
            callsign = str(item.get("flight") or item.get("callsign") or "").strip()
            alt_raw = item.get("alt_baro")
            if alt_raw == "ground" or alt_raw is None:
                alt_ft = 0
            else:
                try:
                    alt_ft = int(float(alt_raw))
                except Exception:
                    alt_ft = 0
            spd = float(item.get("gs") or 0.0)
            hdg = float(item.get("track") or item.get("true_heading") or 0.0)
            vr = int(float(item.get("baro_rate") or item.get("geom_rate") or 0))
            sqk = str(item.get("squawk") or "").strip()
            reg = str(item.get("r") or item.get("reg") or "").strip()
            ac_type = str(item.get("t") or item.get("type") or "").strip()
            cat = str(item.get("category") or "").strip().upper()
            rssi = item.get("rssi")
            dist, brg = compute_distance_bearing(c_lat, c_lon, float(lat), float(lon))

            trail = list(self.trail_cache.get(icao, []))
            if not trail or abs(trail[-1][0] - lat) > 0.0005 or abs(trail[-1][1] - lon) > 0.0005:
                trail.append((float(lat), float(lon)))
                if len(trail) > 18:
                    trail = trail[-18:]
                self.trail_cache[icao] = trail

            out.append(
                Aircraft(
                    icao=icao, callsign=callsign, registration=reg, aircraft_type=ac_type,
                    lat=float(lat), lon=float(lon), alt_ft=alt_ft, speed_kt=spd,
                    heading_deg=hdg, vertical_rate_fpm=vr, squawk=sqk,
                    distance_nm=dist, bearing_deg=brg,
                    last_seen=now - float(item.get("seen_pos") or 0.0),
                    source=src, rssi_db=float(rssi) if isinstance(rssi, (int, float)) else None,
                    category=cat,
                    trail=trail[:-1],
                )
            )
        return out

    def _recompute_aircraft_distances(self, c_lat: float, c_lon: float) -> None:
        for ac in self.aircraft_all:
            ac.distance_nm, ac.bearing_deg = compute_distance_bearing(c_lat, c_lon, ac.lat, ac.lon)

    def _apply_follow_center(self) -> None:
        if not self.follow_active or not self.selected_icao:
            return
        ac = next((a for a in self.aircraft_all if a.icao == self.selected_icao), None)
        if ac is None:
            return
        self.cfg["center_lat"] = ac.lat
        self.cfg["center_lon"] = ac.lon
        self.scope.center_lat = ac.lat
        self.scope.center_lon = ac.lon
        self.scope.center_label = f"FLW {ac.callsign or ac.icao}"[:16]
        self.beast.update_reference(ac.lat, ac.lon)
        self._recompute_aircraft_distances(ac.lat, ac.lon)

    def _toggle_follow(self) -> None:
        if not self.selected_icao:
            return
        self.follow_active = not self.follow_active
        if self.follow_active:
            self.gps_active = False
            self._apply_follow_center()
            self._refresh_views()
        else:
            self._sync_scope_settings()
            self._refresh_detail_panel()

    def _on_scope_panned(self, lat: float, lon: float, finished: bool) -> None:
        self.follow_active = False
        self.gps_active = False
        self.cfg["center_lat"] = lat
        self.cfg["center_lon"] = lon
        self.cfg["center_label"] = "CUSTOM"
        self.cfg["location_source"] = "manual"
        self.scope.center_lat = lat
        self.scope.center_lon = lon
        self.scope.center_label = "CUSTOM"
        self._recompute_aircraft_distances(lat, lon)
        if finished:
            save_config(self.cfg)
            self.beast.update_reference(lat, lon)
            self._poll_data()
            self._poll_weather()
        self._refresh_views()

    def _on_data_ready(self, items: List[Aircraft], notice: str) -> None:
        missing_icaos: List[str] = []
        for ac in items:
            if ac.aircraft_type or ac.registration:
                prev_t, prev_r = self._hex_meta_cache.get(ac.icao, ("", ""))
                self._hex_meta_cache[ac.icao] = (ac.aircraft_type or prev_t, ac.registration or prev_r)
            cached = self._hex_meta_cache.get(ac.icao)
            if cached:
                if not ac.aircraft_type and cached[0]:
                    ac.aircraft_type = cached[0]
                if not ac.registration and cached[1]:
                    ac.registration = cached[1]
            elif (
                not ac.aircraft_type
                and ac.icao
                and ac.icao not in self._hex_lookup_inflight
                and len(missing_icaos) < 4
            ):
                missing_icaos.append(ac.icao)

        if missing_icaos:
            self._enrich_missing_types_async(missing_icaos)

        self.aircraft_all = items
        if self.follow_active:
            self._apply_follow_center()
        self.scope.last_update_ts = time.time()
        self._set_notice(notice)
        self._refresh_views()

    def _enrich_missing_types_async(self, icaos: List[str]) -> None:
        for code in icaos:
            self._hex_lookup_inflight.add(code)

        def _worker() -> None:
            for code in icaos:
                ac_type = ""
                reg = ""
                try:
                    data = fetch_json_url(
                        f"https://hexdb.io/api/v1/aircraft/{urllib.parse.quote(code)}",
                        timeout=2.5,
                    )
                    if isinstance(data, dict):
                        ac_type = str(data.get("ICAOTypeCode") or "").strip()
                        reg = str(data.get("Registration") or "").strip()
                except Exception:
                    pass
                self._hex_meta_cache[code] = (ac_type, reg)
                self._hex_lookup_inflight.discard(code)
            if len(self._hex_meta_cache) > 1200:
                for old_k in list(self._hex_meta_cache.keys())[:400]:
                    self._hex_meta_cache.pop(old_k, None)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_fetch_error(self, msg: str) -> None:
        self._set_notice(msg)
        self._refresh_header_labels()

    def _refresh_header_labels(self) -> None:
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        s = self._tr()
        pt = self._font_offset()
        compact = pt >= 2
        mode_map = {"online": s["mode_online"], "local": s["mode_local"], "demo": s["mode_demo"]}
        mode_short = {"online": "ONL", "local": "LOC", "demo": "DMO"}[self.cfg["mode"]]
        theme_short = {"atc-green": "GRN", "amber": "AMB", "night-dark": "NGT"}.get(self.cfg["theme"], "GRN")
        rng = effective_range_nm(self.cfg)
        rng_s = (
            format_distance_short(rng * NM_TO_KM, " km")
            if self.cfg["units"] == "metric"
            else format_distance_short(rng, " NM")
        )
        self.lbl_status_left.setText(
            f"<b style='color:{t['accent']}'>{mode_map[self.cfg['mode']]}</b> · {rng_s} · {len(self.aircraft_visible)}/{len(self.aircraft_all)}"
        )
        if self.follow_active and self.selected_icao:
            sel_ac = next((a for a in self.aircraft_all if a.icao == self.selected_icao), None)
            loc_s = f"FLW {(sel_ac.callsign or sel_ac.icao) if sel_ac else self.selected_icao}"
        elif self.gps_active or str(self.cfg.get("location_source", "")) == "gps":
            loc_s = "GPS Position"
        else:
            loc_s = format_airport_display_code(str(self.cfg["center_label"]), self.cfg.get("airports"))
        sdr_s = s["sdr_on"] if self.sdr_rail_on else s["sdr_off"]
        self.lbl_status_right.setText(f"{loc_s} · {sdr_s}")

        lbl_map = {"full": s["lbl_full"], "callsign": s["lbl_call"], "trails": s["lbl_trails"], "minimal": s["lbl_min"]}
        if compact:
            self.btn_mode.setText(f"M:{mode_short}")
            self.btn_theme.setText(f"T:{theme_short}")
            self.btn_labels.setText(f"L:{lbl_map[self.cfg['label_mode']][:3]}")
            self.btn_units.setText("U:km" if self.cfg["units"] == "metric" else "U:NM")
            self.btn_map.setText("B:MAP")
            self.btn_weather.setText("W:WX")
        else:
            self.btn_mode.setText(f"[M]{mode_short}")
            self.btn_theme.setText(f"[T]{theme_short}")
            self.btn_labels.setText(f"[L]{lbl_map[self.cfg['label_mode']][:3]}")
            self.btn_units.setText("[U]km" if self.cfg["units"] == "metric" else "[U]NM")
            self.btn_map.setText("[B]MAP")
            self.btn_weather.setText("[W]WX")

        active_btn_css = (
            f"background-color:{t['bg_selected']};color:{t['accent']};border:1px solid {t['accent']};"
        )
        wx_on = bool(self.cfg.get("show_weather", True))
        map_on = bool(self.cfg.get("show_map_underlay", False))
        self.btn_map.setStyleSheet(active_btn_css if map_on else "")
        self.btn_weather.setStyleSheet(active_btn_css if wx_on else "")
        self.btn_units.setStyleSheet(active_btn_css if self.cfg["units"] == "metric" else "")
        self.btn_det_details.setText(s["btn_details"])
        self.btn_det_details.setStyleSheet(
            f"background-color:{t['bg_panel']};color:{t['accent']};border:1px solid {t['accent']};padding:2px 8px;"
        )
        self.btn_det_follow.setText("Follow")
        self.btn_det_follow.setStyleSheet(
            f"background-color:{t['bg_selected']};color:{t['accent']};border:1px solid {t['accent']};padding:2px 8px;"
            if self.follow_active
            else f"background-color:{t['bg_panel']};color:{t['text_secondary']};border:1px solid {t['border']};padding:2px 8px;"
        )

        self.table.setHorizontalHeaderLabels(
            [
                "CALLSIGN",
                s["col_alt"],
                "KM/H" if self.cfg["units"] == "metric" else "KT",
                "KM" if self.cfg["units"] == "metric" else "NM",
                "HDG",
                "V/S",
            ]
        )
        hdr0 = self.table.horizontalHeaderItem(0)
        if hdr0 is not None:
            hdr0.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for col_i in range(1, 6):
            hdri = self.table.horizontalHeaderItem(col_i)
            if hdri is not None:
                hdri.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for key, str_key in (
            ("alt", "det_alt"), ("spd", "det_spd"), ("hdg", "det_hdg"), ("vr", "det_vr"),
            ("dist", "det_dist"), ("brg", "det_brg"), ("pos", "det_pos"),
        ):
            self.det_captions[key].setText(s[str_key])
        self.lbl_keys.setText(s["keys"])

    def _refresh_views(self) -> None:
        rng = effective_range_nm(self.cfg)
        vis = [
            ac
            for ac in self.aircraft_all
            if ac.distance_nm <= rng * 1.02 and not is_aircraft_excluded(ac, self.cfg)
        ]
        key_fn = {
            "distance": lambda a: a.distance_nm,
            "altitude": lambda a: a.alt_ft,
            "speed": lambda a: a.speed_kt,
            "callsign": lambda a: (a.callsign or a.icao),
        }[self.sort_key]
        vis.sort(key=key_fn, reverse=not self.sort_asc)
        self.aircraft_visible = vis

        if self.selected_icao and not any(a.icao == self.selected_icao for a in vis):
            self.selected_icao = vis[0].icao if vis else None
        elif not self.selected_icao and vis:
            self.selected_icao = vis[0].icao

        self.scope.aircraft = vis
        self.scope.selected_icao = self.selected_icao
        self.scope.update()

        self._populate_table()
        self._refresh_detail_panel()
        self._refresh_weather_bar()
        self._refresh_header_labels()

    def _populate_table(self) -> None:
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        metric = self.cfg["units"] == "metric"
        pt = self._font_offset()
        row_h = 24 + pt * 3
        self.table.setRowCount(len(self.aircraft_visible))
        sel_row = -1
        for row, ac in enumerate(self.aircraft_visible):
            if ac.icao == self.selected_icao:
                sel_row = row
            cs_txt = (ac.callsign or ac.icao).strip()
            if metric:
                alt_txt = f"{int(round(ac.alt_ft * FT_TO_M))}m"
                spd_txt = f"{int(round(ac.speed_kt * KT_TO_KMH))}"
                dst_txt = f"{ac.distance_nm * NM_TO_KM:.1f}"
            else:
                alt_txt = (
                    f"FL{int(round(ac.alt_ft / 100)):03d}"
                    if ac.alt_ft >= 10000
                    else f"{ac.alt_ft}"
                )
                spd_txt = f"{int(round(ac.speed_kt))}"
                dst_txt = f"{ac.distance_nm:.1f}"
            hdg_txt = f"{int(round(ac.heading_deg)):03d}°"
            vs_arr = "↑" if ac.vertical_rate_fpm > 200 else ("↓" if ac.vertical_rate_fpm < -200 else "·")
            vs_n = abs(int(round(ac.vertical_rate_fpm / 100)))
            vs_txt = f"{vs_arr}{vs_n if vs_n else ''}"

            vals = [cs_txt, alt_txt, spd_txt, dst_txt, hdg_txt, vs_txt]
            for col, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole + 1, ac.aircraft_type or "")
                else:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if col == 1:
                    item.setForeground(self.scope._alt_color(ac))
                elif col == 5:
                    c = (
                        t["accent"]
                        if ac.vertical_rate_fpm > 200
                        else (t["alt_low"] if ac.vertical_rate_fpm < -200 else t["text_muted"])
                    )
                    item.setForeground(QColor(c))
                self.table.setItem(row, col, item)
            self.table.setRowHeight(row, row_h)
        if sel_row >= 0:
            self.table.selectRow(sel_row)

    def _refresh_detail_panel(self) -> None:
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        s = self._tr()
        pt = self._font_offset()
        title_pt = 12.5 + min(3.5, pt)
        ac = next((a for a in self.aircraft_visible if a.icao == self.selected_icao), None)
        if not ac:
            self.lbl_det_title.setText(s["no_target"])
            self.btn_det_details.setVisible(False)
            self.btn_det_follow.setVisible(False)
            for lbl in self.det_fields.values():
                lbl.setText("—")
            return

        self.btn_det_details.setVisible(True)
        self.btn_det_follow.setVisible(True)
        self.btn_det_follow.setStyleSheet(
            f"background-color:{t['bg_selected']};color:{t['accent']};border:1px solid {t['accent']};padding:2px 8px;"
            if self.follow_active
            else f"background-color:{t['bg_panel']};color:{t['text_secondary']};border:1px solid {t['border']};padding:2px 8px;"
        )
        extra = " · ".join(x for x in (ac.aircraft_type, ac.registration) if x)
        self.lbl_det_title.setText(
            f"<b style='font-size:{title_pt}pt;color:{t['accent']}'>{ac.callsign or ac.icao}</b>"
            + (f"  <span style='color:{t['text_muted']}'>{extra}</span>" if extra else "")
        )

        metric = self.cfg["units"] == "metric"
        if metric:
            self.det_fields["alt"].setText(f"{int(round(ac.alt_ft * FT_TO_M))} m")
            self.det_fields["spd"].setText(f"{int(round(ac.speed_kt * KT_TO_KMH))} km/h")
            self.det_fields["dist"].setText(f"{ac.distance_nm * NM_TO_KM:.1f} km")
            self.det_fields["vr"].setText(f"{ac.vertical_rate_fpm * FPM_TO_MS:+.1f} m/s")
        else:
            alt_s = (
                f"FL{int(round(ac.alt_ft / 100)):03d}"
                if ac.alt_ft >= 10000
                else f"{ac.alt_ft} ft"
            )
            self.det_fields["alt"].setText(alt_s)
            self.det_fields["spd"].setText(f"{int(round(ac.speed_kt))} kt")
            self.det_fields["dist"].setText(f"{ac.distance_nm:.1f} NM")
            self.det_fields["vr"].setText(f"{ac.vertical_rate_fpm:+d} fpm")

        self.det_fields["hdg"].setText(f"{int(round(ac.heading_deg)):03d}°")
        self.det_fields["brg"].setText(f"{int(round(ac.bearing_deg)):03d}°")
        src_extra = f"{ac.rssi_db:.1f} dBFS" if ac.rssi_db is not None else ac.source
        self.det_fields["pos"].setText(
            f"{format_coord(ac.lat, 'N', 'S')} {format_coord(ac.lon, 'E', 'W')} · {src_extra}"
        )

    def _select_aircraft(self, icao: str) -> None:
        self.selected_icao = icao
        self.scope.selected_icao = icao
        if self.follow_active:
            self._apply_follow_center()
            self._refresh_views()
            return
        self.scope.update()
        self._populate_table()
        self._refresh_detail_panel()

    def _on_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self.aircraft_visible):
            self._select_aircraft(self.aircraft_visible[row].icao)

    def _on_header_clicked(self, col: int) -> None:
        mapping = {0: "callsign", 1: "altitude", 2: "speed", 3: "distance"}
        key = mapping.get(col)
        if not key:
            return
        if self.sort_key == key:
            self.sort_asc = not self.sort_asc
        else:
            self.sort_key = key
            self.sort_asc = key in ("distance", "callsign")
        self._refresh_views()

    def _step_range(self, delta: int) -> None:
        if bool(self.cfg.get("custom_rings_enabled", False)):
            cur = effective_range_nm(self.cfg)
            self.cfg["custom_rings_enabled"] = False
            if delta > 0:
                higher = [s for s in RANGE_STEPS if s > cur + 0.05]
                self.cfg["range_nm"] = higher[0] if higher else RANGE_STEPS[-1]
            else:
                lower = [s for s in RANGE_STEPS if s < cur - 0.05]
                self.cfg["range_nm"] = lower[-1] if lower else RANGE_STEPS[0]
        else:
            cur = match_range_step(self.cfg.get("range_nm", 50.0), 50.0)
            idx = RANGE_STEPS.index(cur) if cur in RANGE_STEPS else 3
            nxt = max(0, min(len(RANGE_STEPS) - 1, idx + delta))
            self.cfg["range_nm"] = RANGE_STEPS[nxt]
        save_config(self.cfg)
        self._sync_scope_settings()
        self._refresh_views()

    def _cycle_mode(self) -> None:
        idx = DATA_MODES.index(self.cfg["mode"]) if self.cfg["mode"] in DATA_MODES else 0
        self.cfg["mode"] = DATA_MODES[(idx + 1) % len(DATA_MODES)]
        save_config(self.cfg)
        self._set_notice("")
        self._apply_mode_hooks()
        if self.cfg["mode"] == "demo":
            self.demo.reset(self.cfg["center_lat"], self.cfg["center_lon"])
        self._poll_data()
        self._refresh_views()

    def _cycle_theme(self) -> None:
        idx = THEME_ORDER.index(self.cfg["theme"]) if self.cfg["theme"] in THEME_ORDER else 0
        self.cfg["theme"] = THEME_ORDER[(idx + 1) % len(THEME_ORDER)]
        save_config(self.cfg)
        self._apply_theme()
        self._refresh_views()

    def _cycle_label_mode(self) -> None:
        idx = LABEL_MODES.index(self.cfg["label_mode"]) if self.cfg["label_mode"] in LABEL_MODES else 0
        self.cfg["label_mode"] = LABEL_MODES[(idx + 1) % len(LABEL_MODES)]
        save_config(self.cfg)
        self._sync_scope_settings()

    def _toggle_units(self) -> None:
        self.cfg["units"] = "metric" if self.cfg["units"] == "aviation" else "aviation"
        save_config(self.cfg)
        self._sync_scope_settings()
        self._refresh_views()

    def _toggle_weather(self) -> None:
        self.cfg["show_weather"] = not bool(self.cfg.get("show_weather", True))
        save_config(self.cfg)
        self._refresh_weather_bar()
        self._refresh_header_labels()
        if self.cfg["show_weather"]:
            self._poll_weather()

    def _toggle_map_underlay(self) -> None:
        self.cfg["show_map_underlay"] = not bool(self.cfg.get("show_map_underlay", False))
        save_config(self.cfg)
        self._sync_scope_settings()

    def _open_aircraft_details(self) -> None:
        ac = next((a for a in self.aircraft_visible if a.icao == self.selected_icao), None)
        if not ac:
            return
        t = THEMES.get(self.cfg["theme"], THEMES["atc-green"])
        dlg = AircraftDetailsDialog(
            ac=ac,
            theme=t,
            units=str(self.cfg.get("units", "aviation")),
            language=str(self.cfg.get("language", "en")),
            parent=self,
        )
        dlg.exec()

    def _cycle_sort(self) -> None:
        order = ["distance", "altitude", "speed", "callsign"]
        nxt = order[(order.index(self.sort_key) + 1) % len(order)]
        self.sort_key = nxt
        self.sort_asc = nxt in ("distance", "callsign")
        self._refresh_views()

    def _on_gps_ready(self, pos: Optional[Tuple[float, float]], msg: str) -> None:
        if pos:
            lat, lon = pos
            self.cfg["center_lat"] = lat
            self.cfg["center_lon"] = lon
            self.cfg["center_label"] = "GPS Position"
            self.cfg["location_source"] = "gps"
            self.gps_active = True
            save_config(self.cfg)
            self.beast.update_reference(lat, lon)
            self._sync_scope_settings()
            if self.cfg["mode"] == "demo":
                self.demo.reset(lat, lon)
            self._poll_data()
            self._poll_weather()
        self._set_notice(msg)

    def _open_config(self) -> None:
        dlg = ConfigDialog(
            self.cfg,
            web_ui_status=self.web_ui.status,
            web_ui_url=self.web_ui.primary_url,
            aio=self.aio,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.cfg = dlg.result_config()
            self.follow_active = False
            self.gps_active = (
                str(self.cfg.get("location_source", "")) == "gps"
                or str(self.cfg.get("center_label", "")) == "GPS Position"
            )
            save_config(self.cfg)
            self.poll_timer.setInterval(int(self.cfg["poll_interval_sec"]) * 1000)
            self.beast.update_reference(self.cfg["center_lat"], self.cfg["center_lon"])
            self._apply_theme()
            self._sync_scope_settings()
            self._sync_web_ui()
            self._apply_mode_hooks()
            if self.cfg["mode"] == "demo":
                self.demo.reset(self.cfg["center_lat"], self.cfg["center_lon"])
            self._poll_data()
            self._poll_weather()
            self._refresh_views()

    def _step_selection(self, delta: int) -> None:
        if not self.aircraft_visible:
            return
        icaos = [a.icao for a in self.aircraft_visible]
        idx = icaos.index(self.selected_icao) if self.selected_icao in icaos else 0
        self._select_aircraft(icaos[(idx + delta) % len(icaos)])

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._step_range(1)
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self._step_range(-1)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Tab):
            self._step_selection(1)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Backtab):
            self._step_selection(-1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._open_aircraft_details()
        elif key == Qt.Key.Key_M:
            self._cycle_mode()
        elif key == Qt.Key.Key_T:
            self._cycle_theme()
        elif key == Qt.Key.Key_L:
            self._cycle_label_mode()
        elif key == Qt.Key.Key_U:
            self._toggle_units()
        elif key == Qt.Key.Key_B:
            self._toggle_map_underlay()
        elif key == Qt.Key.Key_W:
            self._toggle_weather()
        elif key == Qt.Key.Key_S:
            self._cycle_sort()
        elif key == Qt.Key.Key_C:
            self._open_config()
        elif key == Qt.Key.Key_F:
            if self.isFullScreen():
                self.showNormal()
                self.cfg["fullscreen"] = False
            else:
                self.showFullScreen()
                self.cfg["fullscreen"] = True
            save_config(self.cfg)
        elif key in (Qt.Key.Key_Q, Qt.Key.Key_Escape):
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.web_ui.stop()
        self.beast.stop()
        self.decoder_mgr.stop()
        if self.aio.rail_turned_on_by_app:
            self.aio.set_sdr(False, True)
        if self.aio.gps_turned_on_by_app:
            self.aio.set_gps(False, True)
        save_config(self.cfg)
        super().closeEvent(event)


def main() -> int:
    os.environ.setdefault("QT_SCALE_FACTOR", "1")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
