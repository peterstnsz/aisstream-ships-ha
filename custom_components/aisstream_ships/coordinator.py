"""AISstream.io connection management and ship state."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .ais import (
    ZONE_IN_PORT,
    ZONE_INBOUND,
    ZONE_OUTBOUND,
    ZONE_OUTSIDE,
    ZONE_PASSING,
    ZONE_WAITING,
    PortVessel,
    Ship,
    apply_message,
    bbox_around,
    classify,
    in_bbox,
)
from .const import (
    AISSTREAM_WS,
    CONF_API_KEY,
    CONF_AREA_ENABLED,
    CONF_MAX_SHIPS,
    CONF_MIN_LENGTH,
    CONF_PORTS,
    CONF_SHIP_CATEGORIES,
    CONF_STALE_MINUTES,
    CONF_VESSELS,
    DEFAULT_MAX_SHIPS,
    DEFAULT_MIN_LENGTH,
    DEFAULT_SHIP_CATEGORIES,
    DEFAULT_STALE_MINUTES,
    DOMAIN,
    EVENT_PORT,
    MAX_MMSI_FILTERS,
    PORT_APPROACH,
    PORT_CATEGORIES,
    PORT_ID,
    PORT_LAT,
    PORT_LON,
    PORT_NAME,
    RECONNECT_MAX_DELAY,
    RECONNECT_MIN_DELAY,
    SIGNAL_UPDATE,
    SUBSCRIBE_TIMEOUT,
    SUBSCRIBED_MESSAGE_TYPES,
    UPDATE_INTERVAL,
    WORLD_BBOX,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
PORT_ZONES = (ZONE_IN_PORT, ZONE_INBOUND, ZONE_OUTBOUND, ZONE_WAITING, ZONE_PASSING)


def area_boxes(conf: dict) -> list:
    """Bounding boxes for the general "area" sensors (resolved by __init__)."""
    return conf.get("_area_boxes") or []


def port_box(port: dict) -> list:
    # 10 % margin so ships just outside the approach radius are still received
    return bbox_around(port[PORT_LAT], port[PORT_LON], port[PORT_APPROACH] * 1.1)


@dataclass
class StreamConnection:
    """One AISstream websocket subscription."""

    name: str
    boxes: list
    mmsis: list[str] = field(default_factory=list)
    state: str = "starting"
    connected_since: datetime | None = None
    last_message: datetime | None = None
    messages: int = 0
    reconnects: int = 0
    compression: bool | None = None
    last_error: str | None = None

    def subscription(self, api_key: str) -> dict[str, Any]:
        sub: dict[str, Any] = {
            "APIKey": api_key,
            "BoundingBoxes": self.boxes,
            "FilterMessageTypes": SUBSCRIBED_MESSAGE_TYPES,
        }
        if self.mmsis:
            # Must be 9-character *strings*, max 200.
            sub["FiltersShipMMSI"] = self.mmsis[:MAX_MMSI_FILTERS]
        return sub

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "bounding_boxes": len(self.boxes),
            "mmsi_filters": len(self.mmsis),
            "messages": self.messages,
            "reconnects": self.reconnects,
            "compression": self.compression,
            "connected_since": (
                self.connected_since.isoformat() if self.connected_since else None
            ),
            "last_message": self.last_message.isoformat() if self.last_message else None,
            "last_error": self.last_error,
        }


class AisstreamShipsCoordinator:
    """Owns the websocket connections and all derived ship/port state."""

    def __init__(self, hass: HomeAssistant, entry, conf: dict) -> None:
        self.hass = hass
        self._entry = entry
        self.conf = conf
        self._api_key: str = conf[CONF_API_KEY]
        self.ships: dict[int, Ship] = {}
        self.tracked: list[int] = [int(m) for m in conf.get(CONF_VESSELS, [])]
        self.ports: list[dict] = list(conf.get(CONF_PORTS, []))
        self.max_ships: int = conf.get(CONF_MAX_SHIPS, DEFAULT_MAX_SHIPS)
        self.min_length: int = conf.get(CONF_MIN_LENGTH, DEFAULT_MIN_LENGTH)
        self.categories: list[str] = conf.get(CONF_SHIP_CATEGORIES, DEFAULT_SHIP_CATEGORIES)
        self.stale = timedelta(minutes=conf.get(CONF_STALE_MINUTES, DEFAULT_STALE_MINUTES))
        self.area_boxes = area_boxes(conf) if conf.get(CONF_AREA_ENABLED, True) else []

        self.connections: list[StreamConnection] = []
        if self.tracked:
            # Tracked vessels: worldwide box filtered to just those MMSIs.
            self.connections.append(
                StreamConnection(
                    "vessels",
                    WORLD_BBOX,
                    [f"{m:09d}" for m in self.tracked[:MAX_MMSI_FILTERS]],
                )
            )
        boxes = list(self.area_boxes) + [port_box(p) for p in self.ports]
        if boxes:
            # Area + ports: every ship inside the boxes. Kept separate from the
            # vessels connection because an MMSI filter applies to the whole
            # subscription.
            self.connections.append(StreamConnection("area", boxes))

        # Derived state, recomputed on each flush
        self.area_ships: list[Ship] = []
        self.port_vessels: dict[str, dict[str, list[PortVessel]]] = {
            p[PORT_ID]: {z: [] for z in PORT_ZONES} for p in self.ports
        }

        self._tasks: list[asyncio.Task] = []
        self._unsub_timer = None
        self._dirty = True
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def async_start(self) -> None:
        await self._async_restore()
        for conn in self.connections:
            self._tasks.append(
                self._entry.async_create_background_task(
                    self.hass, self._run(conn), f"{DOMAIN} {conn.name} stream"
                )
            )
        self._unsub_timer = async_track_time_interval(
            self.hass, self._flush, timedelta(seconds=UPDATE_INTERVAL)
        )
        self._recompute()

    async def async_stop(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        await self._store.async_save(self._store_data())

    # ------------------------------------------------------------------
    # persistence: remember last known data of tracked vessels across
    # restarts, since a ship outside AIS coverage may not report for days.
    # ------------------------------------------------------------------

    def _store_data(self) -> dict:
        out = {}
        for mmsi in self.tracked:
            ship = self.ships.get(mmsi)
            if ship is None:
                continue
            d = {}
            for f in fields(Ship):
                if f.name == "zones":
                    continue
                v = getattr(ship, f.name)
                d[f.name] = v.isoformat() if isinstance(v, datetime) else v
            out[str(mmsi)] = d
        return {"ships": out}

    async def _async_restore(self) -> None:
        data = await self._store.async_load() or {}
        names = {f.name for f in fields(Ship)} - {"zones"}
        for mmsi_s, d in (data.get("ships") or {}).items():
            mmsi = int(mmsi_s)
            if mmsi not in self.tracked:
                continue
            kwargs = {k: v for k, v in d.items() if k in names}
            for k in ("last_seen", "last_position", "last_static"):
                if kwargs.get(k):
                    kwargs[k] = datetime.fromisoformat(kwargs[k])
            kwargs["mmsi"] = mmsi
            try:
                self.ships[mmsi] = Ship(**kwargs)
            except TypeError:
                continue

    # ------------------------------------------------------------------
    # websocket
    # ------------------------------------------------------------------

    async def _run(self, conn: StreamConnection) -> None:
        session = async_get_clientsession(self.hass)
        delay = RECONNECT_MIN_DELAY
        while True:
            confirmed = False
            try:
                conn.state = "connecting"
                async with session.ws_connect(
                    AISSTREAM_WS,
                    # permessage-deflate: AISstream applies bandwidth limits
                    # to uncompressed connections.
                    compress=15,
                    heartbeat=60,
                ) as ws:
                    await asyncio.wait_for(
                        ws.send_json(conn.subscription(self._api_key)),
                        SUBSCRIBE_TIMEOUT,
                    )
                    conn.state = "subscribed"
                    conn.connected_since = datetime.now(timezone.utc)
                    _LOGGER.debug(
                        "%s stream: subscribed (%d boxes, %d MMSI filters)",
                        conn.name, len(conn.boxes), len(conn.mmsis),
                    )
                    async for wsmsg in ws:
                        if wsmsg.type not in (aiohttp.WSMsgType.BINARY, aiohttp.WSMsgType.TEXT):
                            if wsmsg.type == aiohttp.WSMsgType.ERROR:
                                raise wsmsg.data or ConnectionError("websocket error")
                            break
                        try:
                            msg = json.loads(wsmsg.data)
                        except ValueError:
                            _LOGGER.debug("%s stream: non-JSON frame ignored", conn.name)
                            continue
                        if not isinstance(msg, dict):
                            continue
                        if msg.get("MessageType") == "SubscriptionConfirmation":
                            confirmed = True
                            conn.state = "connected"
                            conn.last_error = None
                            conn.compression = (msg.get("Message") or {}).get(
                                "CompressionEnabled"
                            )
                            if conn.compression is False:
                                _LOGGER.warning(
                                    "%s stream: compression not negotiated; "
                                    "AISstream may drop messages over the "
                                    "bandwidth limit", conn.name,
                                )
                            _LOGGER.info("AISstream %s stream connected", conn.name)
                            delay = RECONNECT_MIN_DELAY
                            continue
                        if "error" in msg and "MessageType" not in msg:
                            conn.last_error = str(msg["error"])
                            _LOGGER.error("AISstream %s stream error: %s", conn.name, msg["error"])
                            continue
                        confirmed = True
                        self._handle(conn, msg)
                    close_code = ws.close_code
                if not confirmed:
                    conn.last_error = (
                        f"closed before subscription was confirmed (code {close_code}): "
                        "invalid API key, malformed subscription, or the account's "
                        "3-connection limit is in use"
                    )
                    _LOGGER.error("AISstream %s stream %s", conn.name, conn.last_error)
                    delay = max(delay, 60)
                else:
                    conn.last_error = f"connection closed by server (code {close_code})"
                    _LOGGER.warning("AISstream %s stream: %s", conn.name, conn.last_error)
            except asyncio.CancelledError:
                conn.state = "stopped"
                raise
            except Exception as exc:  # noqa: BLE001 - keep the stream alive
                conn.last_error = f"{type(exc).__name__}: {exc}"
                _LOGGER.warning("AISstream %s stream error: %s", conn.name, conn.last_error)

            conn.state = "reconnecting"
            conn.reconnects += 1
            conn.connected_since = None
            sleep = delay + random.uniform(0, delay / 2)
            _LOGGER.debug("%s stream: reconnecting in %.0fs", conn.name, sleep)
            await asyncio.sleep(sleep)
            delay = min(delay * 2, RECONNECT_MAX_DELAY)

    @callback
    def _handle(self, conn: StreamConnection, msg: dict) -> None:
        now = datetime.now(timezone.utc)
        conn.messages += 1
        conn.last_message = now
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("%s stream: %s", conn.name, json.dumps(msg)[:2000])
        if apply_message(self.ships, msg, now) is not None:
            self._dirty = True

    # ------------------------------------------------------------------
    # derived state
    # ------------------------------------------------------------------

    @callback
    def _flush(self, _now=None) -> None:
        self._prune()
        if not self._dirty:
            return
        self._dirty = False
        self._recompute()
        self._store.async_delay_save(self._store_data, 300)
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self._entry.entry_id}")

    def _fresh(self, ship: Ship, now: datetime) -> bool:
        return ship.last_position is not None and now - ship.last_position <= self.stale

    def _prune(self) -> None:
        now = datetime.now(timezone.utc)
        tracked = set(self.tracked)
        stale = [
            m for m, s in self.ships.items()
            if m not in tracked and (s.last_seen is None or now - s.last_seen > self.stale)
        ]
        for m in stale:
            del self.ships[m]
        if stale:
            self._dirty = True

    def _recompute(self) -> None:
        now = datetime.now(timezone.utc)
        cats = set(self.categories)

        area = [
            s for s in self.ships.values()
            if s.has_position
            and self._fresh(s, now)
            and s.name
            and (not cats or s.category in cats)
            and s.length_m >= self.min_length
            and any(in_bbox(s.lat, s.lon, b) for b in self.area_boxes)
        ]
        area.sort(key=lambda s: s.last_seen or now, reverse=True)
        self.area_ships = area

        for port in self.ports:
            pid = port[PORT_ID]
            pcats = set(port.get(PORT_CATEGORIES) or [])
            buckets: dict[str, list[PortVessel]] = {z: [] for z in PORT_ZONES}
            for ship in self.ships.values():
                prev = ship.zones.get(pid)
                if not ship.has_position or not self._fresh(ship, now):
                    ship.zones.pop(pid, None)
                    continue
                if pcats and ship.category not in pcats:
                    continue
                pv = classify(ship, port)
                if pv.zone == ZONE_OUTSIDE:
                    ship.zones.pop(pid, None)
                else:
                    ship.zones[pid] = pv.zone
                    buckets[pv.zone].append(pv)
                # Arrival / departure events. A ship first seen already inside
                # the port (e.g. at startup) does not fire an arrival.
                if prev is not None and prev != ZONE_IN_PORT and pv.zone == ZONE_IN_PORT:
                    self._fire(port, "arrival", pv)
                elif prev == ZONE_IN_PORT and pv.zone != ZONE_IN_PORT:
                    self._fire(port, "departure", pv)
            buckets[ZONE_INBOUND].sort(key=lambda p: p.distance_km)
            buckets[ZONE_OUTBOUND].sort(key=lambda p: p.distance_km)
            for z in (ZONE_IN_PORT, ZONE_WAITING, ZONE_PASSING):
                buckets[z].sort(key=lambda p: p.ship.display_name)
            self.port_vessels[pid] = buckets

    def _fire(self, port: dict, event: str, pv: PortVessel) -> None:
        data = {"port": port[PORT_NAME], "port_id": port[PORT_ID], "event": event}
        data.update(pv.as_dict())
        _LOGGER.debug("Port event: %s", data)
        self.hass.bus.async_fire(EVENT_PORT, data)

    # ------------------------------------------------------------------
    # helpers for entities
    # ------------------------------------------------------------------

    def is_fresh(self, ship: Ship) -> bool:
        return self._fresh(ship, datetime.now(timezone.utc))

    @property
    def status(self) -> str:
        if not self.connections:
            return "idle"
        states = {c.state for c in self.connections}
        if states == {"connected"}:
            return "connected"
        if "connected" in states:
            return "degraded"
        return "disconnected"

    def diagnostics(self) -> dict[str, Any]:
        return {
            "connections": {c.name: c.as_dict() for c in self.connections},
            "ships_in_memory": len(self.ships),
            "tracked": [
                (self.ships[m].as_dict() if m in self.ships else {"mmsi": m, "no_data": True})
                for m in self.tracked
            ],
            "area_ships": [s.as_dict() for s in self.area_ships],
            "ports": {
                pid: {z: [p.as_dict() for p in v] for z, v in zones.items()}
                for pid, zones in self.port_vessels.items()
            },
        }
