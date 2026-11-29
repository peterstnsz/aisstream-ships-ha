"""Pure AIS helpers: message parsing, code tables, geometry, port logic.

This module has no Home Assistant imports so it can be unit tested directly.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

# ---------------------------------------------------------------------------
# Code tables
# ---------------------------------------------------------------------------

# ITU-R M.1371 navigational status (AIS message 1/2/3 and 27).
NAV_STATUS = {
    0: "Under way using engine",
    1: "At anchor",
    2: "Not under command",
    3: "Restricted manoeuvrability",
    4: "Constrained by draught",
    5: "Moored",
    6: "Aground",
    7: "Engaged in fishing",
    8: "Under way sailing",
    9: "Reserved (HSC)",
    10: "Reserved (WIG)",
    11: "Towing astern",
    12: "Pushing ahead / towing alongside",
    13: "Reserved",
    14: "AIS-SART / MOB / EPIRB active",
    15: "Undefined",
}
# Short labels used in the one-line display sensors.
NAV_STATUS_SHORT = {
    0: "Underway",
    1: "Anchored",
    2: "NUC",
    3: "Restricted",
    4: "Draught-constrained",
    5: "Moored",
    6: "Aground",
    7: "Fishing",
    8: "Sailing",
    11: "Towing",
    12: "Pushing",
    14: "SART active",
}

SHIP_CATEGORIES = {
    "passenger": "Passenger",
    "cargo": "Cargo",
    "tanker": "Tanker",
    "high_speed": "High speed craft",
    "fishing": "Fishing",
    "tug": "Tug / towing",
    "pilot": "Pilot",
    "sar": "Search and rescue",
    "port_service": "Port tender / dredger / diving",
    "law_military": "Law enforcement / military",
    "sailing": "Sailing",
    "pleasure": "Pleasure craft",
    "other": "Other / unknown",
}


def ship_category(type_code: int | None) -> str:
    """Map an AIS ship type code (0-99) to a category key."""
    t = type_code or 0
    if 60 <= t <= 69:
        return "passenger"
    if 70 <= t <= 79:
        return "cargo"
    if 80 <= t <= 89:
        return "tanker"
    if 40 <= t <= 49:
        return "high_speed"
    if t == 30:
        return "fishing"
    if t in (31, 32, 52):
        return "tug"
    if t == 50:
        return "pilot"
    if t == 51:
        return "sar"
    if t in (33, 34, 53, 54, 58):
        return "port_service"
    if t in (35, 55):
        return "law_military"
    if t == 36:
        return "sailing"
    if t == 37:
        return "pleasure"
    return "other"


_TYPE_NAMES = {
    30: "Fishing", 31: "Towing", 32: "Towing (large)", 33: "Dredging",
    34: "Diving ops", 35: "Military ops", 36: "Sailing", 37: "Pleasure craft",
    50: "Pilot vessel", 51: "Search and rescue", 52: "Tug", 53: "Port tender",
    54: "Anti-pollution", 55: "Law enforcement", 58: "Medical transport",
    59: "Noncombatant",
}


def ship_type_name(type_code: int | None) -> str:
    """Human readable AIS ship type."""
    t = type_code or 0
    if t in _TYPE_NAMES:
        return _TYPE_NAMES[t]
    decade = {
        20: "Wing in ground", 40: "High speed craft", 60: "Passenger",
        70: "Cargo", 80: "Tanker", 90: "Other",
    }.get(t // 10 * 10)
    if decade:
        hazard = {1: " (hazard A)", 2: " (hazard B)", 3: " (hazard C)", 4: " (hazard D)"}
        return decade + hazard.get(t % 10, "")
    return "Unknown"


def nav_status_text(code: int | None) -> str:
    if code is None:
        return "Unknown"
    return NAV_STATUS.get(code, "Unknown")


def nav_status_short(code: int | None) -> str:
    if code is None or code == 15:
        return "Unknown"
    return NAV_STATUS_SHORT.get(code, NAV_STATUS.get(code, "Unknown"))


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

_MMSI_RE = re.compile(r"^\d{9}$")


def parse_mmsi_list(text: str) -> tuple[list[str], list[str]]:
    """Split free text into (valid 9-digit MMSIs, invalid tokens). Dedupes."""
    valid: list[str] = []
    invalid: list[str] = []
    for token in re.split(r"[\s,;]+", text or ""):
        if not token:
            continue
        if _MMSI_RE.match(token):
            if token not in valid:
                valid.append(token)
        else:
            invalid.append(token)
    return valid, invalid


def parse_bbox(text: str) -> list[list[list[float]]]:
    """Parse 'lat1, lon1, lat2, lon2' (one box per line or ';') to AISstream form."""
    boxes = []
    for chunk in re.split(r"[;\n]+", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [p for p in re.split(r"[\s,]+", chunk) if p]
        if len(parts) != 4:
            raise ValueError(chunk)
        lat1, lon1, lat2, lon2 = (float(p) for p in parts)
        for lat in (lat1, lat2):
            if not -90 <= lat <= 90:
                raise ValueError(chunk)
        for lon in (lon1, lon2):
            if not -180 <= lon <= 180:
                raise ValueError(chunk)
        boxes.append([[lat1, lon1], [lat2, lon2]])
    if not boxes:
        raise ValueError("empty")
    return boxes


def format_bbox(boxes: list) -> str:
    return "; ".join(
        f"{a[0]:g}, {a[1]:g}, {b[0]:g}, {b[1]:g}" for a, b in boxes
    )


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, 0-360."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def angle_diff(a: float, b: float) -> float:
    """Smallest absolute difference between two headings (0-180)."""
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def bbox_around(lat: float, lon: float, radius_km: float) -> list[list[float]]:
    """Bounding box (AISstream corner format) enclosing a circle."""
    dlat = math.degrees(radius_km / EARTH_RADIUS_KM)
    coslat = max(math.cos(math.radians(lat)), 0.01)
    dlon = min(math.degrees(radius_km / (EARTH_RADIUS_KM * coslat)), 180.0)
    return [
        [max(lat - dlat, -90.0), max(lon - dlon, -180.0)],
        [min(lat + dlat, 90.0), min(lon + dlon, 180.0)],
    ]


def in_bbox(lat: float, lon: float, box: list) -> bool:
    (a_lat, a_lon), (b_lat, b_lon) = box
    return (
        min(a_lat, b_lat) <= lat <= max(a_lat, b_lat)
        and min(a_lon, b_lon) <= lon <= max(a_lon, b_lon)
    )


# ---------------------------------------------------------------------------
# Ship state
# ---------------------------------------------------------------------------


def _clean_text(value: Any) -> str:
    """AIS 6-bit strings are padded with '@' and spaces."""
    if not isinstance(value, str):
        return ""
    return value.replace("@", " ").strip()


@dataclass
class Ship:
    """Everything we know about one vessel."""

    mmsi: int
    name: str = ""
    call_sign: str = ""
    imo: int | None = None
    ship_type: int = 0
    length_m: int = 0
    beam_m: int = 0
    draught_m: float | None = None
    destination: str = ""
    eta: str | None = None
    lat: float | None = None
    lon: float | None = None
    sog: float | None = None
    cog: float | None = None
    heading: int | None = None
    nav_status: int | None = None
    ais_class: str | None = None
    last_seen: datetime | None = None
    last_position: datetime | None = None
    last_static: datetime | None = None
    # per-port zone memory: port_id -> zone string
    zones: dict[str, str] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        return self.name or f"MMSI {self.mmsi}"

    @property
    def category(self) -> str:
        return ship_category(self.ship_type)

    @property
    def has_position(self) -> bool:
        return self.lat is not None and self.lon is not None

    def as_dict(self) -> dict[str, Any]:
        """Attributes exposed on entities and in diagnostics."""
        return {
            "mmsi": self.mmsi,
            "name": self.name or None,
            "call_sign": self.call_sign or None,
            "imo": self.imo,
            "ship_type": ship_type_name(self.ship_type),
            "ship_type_code": self.ship_type,
            "ais_class": self.ais_class,
            "status": nav_status_text(self.nav_status),
            "status_code": self.nav_status,
            "speed_knots": self.sog,
            "course": self.cog,
            "heading": self.heading,
            "length_m": self.length_m or None,
            "beam_m": self.beam_m or None,
            "draught_m": self.draught_m,
            "destination": self.destination or None,
            "eta": self.eta,
            "latitude": self.lat,
            "longitude": self.lon,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "last_position": (
                self.last_position.isoformat() if self.last_position else None
            ),
        }


def _dims(dim: Any) -> tuple[int, int]:
    if not isinstance(dim, dict):
        return 0, 0
    a, b, c, d = (int(dim.get(k) or 0) for k in ("A", "B", "C", "D"))
    return a + b, c + d


def _format_eta(eta: Any) -> str | None:
    if not isinstance(eta, dict):
        return None
    month, day = eta.get("Month") or 0, eta.get("Day") or 0
    hour, minute = eta.get("Hour", 24), eta.get("Minute", 60)
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if hour is None or not 0 <= hour <= 23:
        return f"{month:02d}-{day:02d}"
    if minute is None or not 0 <= minute <= 59:
        minute = 0
    return f"{month:02d}-{day:02d} {hour:02d}:{minute:02d} UTC"


def _apply_position(ship: Ship, data: dict, *, with_status: bool) -> bool:
    lat, lon = data.get("Latitude"), data.get("Longitude")
    # 91 / 181 = "not available" in AIS
    if (
        not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
        or not -90 <= lat <= 90
        or not -180 <= lon <= 180
    ):
        return False
    ship.lat, ship.lon = float(lat), float(lon)
    sog = data.get("Sog")
    ship.sog = round(float(sog), 1) if isinstance(sog, (int, float)) and sog < 102.3 else None
    cog = data.get("Cog")
    ship.cog = round(float(cog), 1) if isinstance(cog, (int, float)) and cog < 360 else None
    hdg = data.get("TrueHeading")
    ship.heading = int(hdg) if isinstance(hdg, (int, float)) and hdg < 360 else None
    if with_status:
        status = data.get("NavigationalStatus")
        ship.nav_status = int(status) if isinstance(status, int) else None
    return True


def apply_message(ships: dict[int, Ship], msg: dict, now: datetime) -> Ship | None:
    """Update the ship store from one AISstream envelope. Returns the ship."""
    meta = msg.get("MetaData") or {}
    mmsi = meta.get("MMSI")
    if not isinstance(mmsi, int) or mmsi <= 0:
        return None
    msg_type = msg.get("MessageType")
    data = (msg.get("Message") or {}).get(msg_type) or {}

    ship = ships.get(mmsi)
    if ship is None:
        ship = ships[mmsi] = Ship(mmsi=mmsi)
    # Local receive time (not MetaData.time_utc) so freshness is immune to
    # clock differences between AISstream and this host.
    ship.last_seen = now

    # MetaData.ShipName is attached to every message once AISstream knows the
    # name, so names appear long before the 6-minutely static report arrives.
    meta_name = _clean_text(meta.get("ShipName"))
    if meta_name and not ship.name:
        ship.name = meta_name

    if msg_type in ("PositionReport", "LongRangeAisBroadcastMessage"):
        if msg_type == "PositionReport":
            ship.ais_class = "A"
        if _apply_position(ship, data, with_status=True):
            ship.last_position = ship.last_seen

    elif msg_type == "StandardClassBPositionReport":
        ship.ais_class = "B"
        if _apply_position(ship, data, with_status=False):
            ship.last_position = ship.last_seen

    elif msg_type == "ExtendedClassBPositionReport":
        ship.ais_class = "B"
        if _apply_position(ship, data, with_status=False):
            ship.last_position = ship.last_seen
        if name := _clean_text(data.get("Name")):
            ship.name = name
        if data.get("Type"):
            ship.ship_type = int(data["Type"])
        length, beam = _dims(data.get("Dimension"))
        if length:
            ship.length_m, ship.beam_m = length, beam

    elif msg_type == "ShipStaticData":
        ship.ais_class = "A"
        ship.last_static = ship.last_seen
        if name := _clean_text(data.get("Name")):
            ship.name = name
        ship.call_sign = _clean_text(data.get("CallSign")) or ship.call_sign
        imo = data.get("ImoNumber")
        if isinstance(imo, int) and imo > 0:
            ship.imo = imo
        if data.get("Type"):
            ship.ship_type = int(data["Type"])
        ship.destination = _clean_text(data.get("Destination"))
        ship.eta = _format_eta(data.get("Eta"))
        draught = data.get("MaximumStaticDraught")
        if isinstance(draught, (int, float)) and draught > 0:
            ship.draught_m = round(float(draught), 1)
        length, beam = _dims(data.get("Dimension"))
        if length:
            ship.length_m, ship.beam_m = length, beam

    elif msg_type == "StaticDataReport":
        ship.ais_class = ship.ais_class or "B"
        ship.last_static = ship.last_seen
        report_a = data.get("ReportA") or {}
        report_b = data.get("ReportB") or {}
        if report_a.get("Valid", True) and (name := _clean_text(report_a.get("Name"))):
            ship.name = name
        if report_b.get("Valid", True):
            if report_b.get("ShipType"):
                ship.ship_type = int(report_b["ShipType"])
            ship.call_sign = _clean_text(report_b.get("CallSign")) or ship.call_sign
            length, beam = _dims(report_b.get("Dimension"))
            if length:
                ship.length_m, ship.beam_m = length, beam

    return ship


# ---------------------------------------------------------------------------
# Port logic
# ---------------------------------------------------------------------------

ZONE_IN_PORT = "in_port"
ZONE_INBOUND = "inbound"
ZONE_OUTBOUND = "outbound"
ZONE_WAITING = "waiting"  # stationary in the approach area (anchorage)
ZONE_PASSING = "passing"  # moving across the approach, neither in nor out
ZONE_OUTSIDE = "outside"

MOVING_KNOTS = 1.0
INBOUND_MAX_ANGLE = 60.0
OUTBOUND_MIN_ANGLE = 120.0


@dataclass
class PortVessel:
    """A vessel's relationship with a port at one moment."""

    ship: Ship
    zone: str
    distance_km: float
    eta_minutes: int | None
    destination_match: bool

    def as_dict(self) -> dict[str, Any]:
        s = self.ship
        return {
            "name": s.display_name,
            "mmsi": s.mmsi,
            "ship_type": ship_type_name(s.ship_type),
            "status": nav_status_text(s.nav_status),
            "speed_knots": s.sog,
            "course": s.cog,
            "distance_km": round(self.distance_km, 1),
            "eta_minutes": self.eta_minutes,
            "destination": s.destination or None,
            "destination_match": self.destination_match,
            "length_m": s.length_m or None,
            "latitude": s.lat,
            "longitude": s.lon,
        }


def destination_matches(destination: str, keywords: list[str]) -> bool:
    dest = re.sub(r"[^A-Z0-9]", "", (destination or "").upper())
    if not dest:
        return False
    for kw in keywords:
        k = re.sub(r"[^A-Z0-9]", "", kw.upper())
        if k and k in dest:
            return True
    return False


def classify(ship: Ship, port: dict) -> PortVessel:
    """Classify a ship relative to a port (dict using const PORT_* keys)."""
    plat, plon = port["latitude"], port["longitude"]
    dist = haversine_km(ship.lat, ship.lon, plat, plon)
    keywords = port.get("destination_keywords") or []
    dest_match = destination_matches(ship.destination, keywords)
    eta = None

    if dist <= port["port_radius_km"]:
        zone = ZONE_IN_PORT
    elif dist > port["approach_radius_km"]:
        zone = ZONE_OUTSIDE
    elif ship.sog is None or ship.sog < MOVING_KNOTS or ship.nav_status in (1, 5, 6):
        zone = ZONE_WAITING
    elif ship.cog is None:
        # No course: fall back on destination, else on previous zone memory.
        prev = ship.zones.get(port["id"])
        if prev in (ZONE_IN_PORT, ZONE_OUTBOUND):
            zone = ZONE_OUTBOUND
        else:
            zone = ZONE_INBOUND if dest_match else ZONE_PASSING
    else:
        off = angle_diff(ship.cog, bearing_deg(ship.lat, ship.lon, plat, plon))
        prev = ship.zones.get(port["id"])
        if off <= INBOUND_MAX_ANGLE:
            zone = ZONE_INBOUND
        elif off >= OUTBOUND_MIN_ANGLE or prev in (ZONE_IN_PORT, ZONE_OUTBOUND):
            zone = ZONE_OUTBOUND
        else:
            zone = ZONE_INBOUND if dest_match else ZONE_PASSING

    if zone == ZONE_INBOUND and ship.sog:
        remaining = max(dist - port["port_radius_km"], 0)
        eta = round(remaining / (ship.sog * 1.852) * 60)

    return PortVessel(ship, zone, dist, eta, dest_match)
