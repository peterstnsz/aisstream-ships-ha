"""Constants for the Aisstream Ships integration."""

DOMAIN = "aisstream_ships"
AISSTREAM_WS = "wss://stream.aisstream.io/v0/stream"

# ---------------------------------------------------------------------------
# AISstream.io API limits (https://aisstream.io/documentation)
# ---------------------------------------------------------------------------
# A complete subscription must be sent within 3 s of connecting.
SUBSCRIBE_TIMEOUT = 3
# At most 200 MMSIs (9-character strings) per subscription.
MAX_MMSI_FILTERS = 200
# At most 3 subscribed connections per account (and 3 open per IP). This
# integration opens at most 2 per config entry (one for tracked vessels, one
# for area/ports) and allows only one config entry per API key.
MAX_CONNECTIONS_PER_ENTRY = 2
# Reconnect with exponential backoff + jitter, as the docs recommend.
RECONNECT_MIN_DELAY = 5
RECONNECT_MAX_DELAY = 600

# Message types we subscribe to. Class A ships send PositionReport +
# ShipStaticData; Class B ships send StandardClassB/ExtendedClassB position
# reports + StaticDataReport; LongRangeAisBroadcastMessage (msg 27) is used by
# ships far from shore.
SUBSCRIBED_MESSAGE_TYPES = [
    "PositionReport",
    "ShipStaticData",
    "StandardClassBPositionReport",
    "ExtendedClassBPositionReport",
    "StaticDataReport",
    "LongRangeAisBroadcastMessage",
]

WORLD_BBOX = [[[-90.0, -180.0], [90.0, 180.0]]]

# ---------------------------------------------------------------------------
# Config entry keys
# ---------------------------------------------------------------------------
CONF_API_KEY = "api_key"
CONF_MAX_SHIPS = "max_ships"
CONF_MIN_LENGTH = "min_length_m"
CONF_BOUNDING_BOX = "bounding_box"  # legacy: list form in entry.data
CONF_AREA_ENABLED = "area_enabled"
CONF_AREA_BBOX = "area_bbox"  # "lat1, lon1, lat2, lon2"
CONF_SHIP_CATEGORIES = "ship_categories"
CONF_STALE_MINUTES = "stale_minutes"
CONF_VESSELS = "vessels"  # list of 9-digit MMSI strings
CONF_PORTS = "ports"  # list of port dicts

# Port dict keys
PORT_ID = "id"
PORT_NAME = "name"
PORT_LAT = "latitude"
PORT_LON = "longitude"
PORT_RADIUS = "port_radius_km"
PORT_APPROACH = "approach_radius_km"
PORT_KEYWORDS = "destination_keywords"
PORT_CATEGORIES = "ship_categories"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
DEFAULT_MAX_SHIPS = 10
DEFAULT_MIN_LENGTH = 0
DEFAULT_BBOX = [[[53.25, -3.20], [53.50, -2.85]]]  # Liverpool / River Mersey
DEFAULT_SHIP_CATEGORIES = ["passenger"]
DEFAULT_STALE_MINUTES = 30
DEFAULT_PORT_RADIUS = 2.0
DEFAULT_APPROACH_RADIUS = 15.0
MAX_PORTS = 20

# How often (seconds) entity state is pushed to HA. Messages are processed as
# they arrive, but entity writes are batched so a busy stream does not flood
# the HA state machine (and so we keep reading fast enough not to be dropped
# by AISstream as a slow consumer).
UPDATE_INTERVAL = 5

SIGNAL_UPDATE = f"{DOMAIN}_update"
EVENT_PORT = f"{DOMAIN}_port_event"
