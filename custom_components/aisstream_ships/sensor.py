"""Sensors: area ship slots, tracked vessel status, port traffic, stream status."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .ais import (
    ZONE_IN_PORT,
    ZONE_INBOUND,
    ZONE_OUTBOUND,
    ZONE_WAITING,
    Ship,
    nav_status_short,
    nav_status_text,
)
from .const import DOMAIN, PORT_APPROACH, PORT_ID, PORT_LAT, PORT_LON, PORT_NAME, PORT_RADIUS
from .coordinator import AisstreamShipsCoordinator
from .entity import AisstreamEntity, VesselEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: AisstreamShipsCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [StreamStatusSensor(coordinator, entry)]

    if coordinator.area_boxes:
        entities += [
            AreaShipCountSensor(coordinator, entry),
            AreaShipsHeaderSensor(coordinator, entry),
        ]
        for i in range(1, coordinator.max_ships + 1):
            entities += [
                AreaShipSlotSensor(coordinator, entry, i),
                AreaShipLineSensor(coordinator, entry, i),
            ]

    for mmsi in coordinator.tracked:
        entities.append(VesselStatusSensor(coordinator, entry, mmsi))

    for port in coordinator.ports:
        for zone in PORT_SENSOR_ZONES:
            entities.append(PortTrafficSensor(coordinator, entry, port, zone))

    async_add_entities(entities)


def format_ship_line(ship: Ship) -> str:
    name = ship.display_name[:18]
    dest = (ship.destination or "Unknown")[:12]
    return f"{name} ({nav_status_short(ship.nav_status)} > {dest})"


# ---------------------------------------------------------------------------
# Stream status
# ---------------------------------------------------------------------------


class StreamStatusSensor(AisstreamEntity, SensorEntity):
    _attr_icon = "mdi:access-point-network"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Aisstream Stream Status"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_status"

    @property
    def native_value(self) -> str:
        return self.coordinator.status

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "ships_in_memory": len(self.coordinator.ships),
            "connections": {c.name: c.as_dict() for c in self.coordinator.connections},
        }


# ---------------------------------------------------------------------------
# Area sensors (unique IDs / names kept from v1.x so existing setups keep working)
# ---------------------------------------------------------------------------


class AreaShipCountSensor(AisstreamEntity, SensorEntity):
    _attr_icon = "mdi:ferry"
    _attr_native_unit_of_measurement = "vessels"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_name = "Aisstream Ship Count"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_count"

    @property
    def native_value(self) -> int:
        return min(len(self.coordinator.area_ships), self.coordinator.max_ships)

    @property
    def extra_state_attributes(self) -> dict:
        return {"total_in_area": len(self.coordinator.area_ships)}


class AreaShipsHeaderSensor(AisstreamEntity, SensorEntity):
    _attr_icon = "mdi:ferry"
    _attr_name = "Aisstream Ships Header"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_header"

    @property
    def native_value(self) -> str:
        n = len(self.coordinator.area_ships)
        return f"Ships in area: {n}" if n else "No ships in area"


class _AreaSlot(AisstreamEntity, SensorEntity):
    def __init__(self, coordinator, entry, slot: int) -> None:
        super().__init__(coordinator, entry)
        self._slot = slot

    def _ship(self) -> Ship | None:
        ships = self.coordinator.area_ships[: self.coordinator.max_ships]
        return ships[self._slot - 1] if self._slot <= len(ships) else None


class AreaShipSlotSensor(_AreaSlot):
    _attr_icon = "mdi:ship-wheel"

    def __init__(self, coordinator, entry, slot: int) -> None:
        super().__init__(coordinator, entry, slot)
        self._attr_unique_id = f"{entry.entry_id}_ship_{slot}"
        self._attr_name = f"Aisstream Ship {slot}"

    @property
    def native_value(self) -> str:
        ship = self._ship()
        return ship.display_name if ship else ""

    @property
    def extra_state_attributes(self) -> dict:
        ship = self._ship()
        if not ship:
            return {}
        return {
            "destination": ship.get("destination") or "Unknown",
            "status": ship.get("status", -1),
            "speed_knots": ship.get("speed", 0),
            "length_m": ship.get("length_m", 0),
            "mmsi": ship.get("mmsi"),
            "latitude": ship.get("lat"),
            "longitude": ship.get("lon"),
            "last_seen": ship.get("last_seen"),
        }


class AreaShipLineSensor(_AreaSlot):
    _attr_icon = "mdi:text-short"

    def __init__(self, coordinator, entry, slot: int) -> None:
        super().__init__(coordinator, entry, slot)
        self._attr_unique_id = f"{entry.entry_id}_line_{slot}"
        self._attr_name = f"Aisstream Ship Line {slot}"

    @property
    def native_value(self) -> str:
        ship = self._ship()
        return format_ship_line(ship) if ship else "—"


# ---------------------------------------------------------------------------
# Tracked vessels
# ---------------------------------------------------------------------------


class VesselStatusSensor(VesselEntity, SensorEntity):
    _attr_icon = "mdi:ship-wheel"
    _attr_translation_key = "vessel_status"

    def __init__(self, coordinator, entry, mmsi: int) -> None:
        super().__init__(coordinator, entry, mmsi)
        self._attr_unique_id = f"{entry.entry_id}_vessel_{mmsi:09d}_status"

    @property
    def native_value(self) -> str | None:
        ship = self.ship
        if ship is None:
            return None
        return nav_status_text(ship.nav_status)

    @property
    def extra_state_attributes(self) -> dict:
        ship = self.ship
        if ship is None:
            return {"mmsi": self.mmsi}
        attrs = ship.as_dict()
        attrs["live"] = self.coordinator.is_fresh(ship)
        return attrs


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------

PORT_SENSOR_ZONES = {
    ZONE_IN_PORT: "mdi:anchor",
    ZONE_INBOUND: "mdi:arrow-collapse-right",
    ZONE_OUTBOUND: "mdi:arrow-expand-right",
    ZONE_WAITING: "mdi:timer-sand",
}


class PortTrafficSensor(AisstreamEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "vessels"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry, port: dict, zone: str) -> None:
        super().__init__(coordinator, entry)
        self._port = port
        self._zone = zone
        self._attr_unique_id = f"{entry.entry_id}_port_{port[PORT_ID]}_{zone}"
        self._attr_translation_key = f"port_{zone}"
        self._attr_icon = PORT_SENSOR_ZONES[zone]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_port_{port[PORT_ID]}")},
            name=port[PORT_NAME],
            manufacturer="AISstream.io",
            model="Port",
            entry_type=DeviceEntryType.SERVICE,
        )

    def _vessels(self):
        return self.coordinator.port_vessels.get(self._port[PORT_ID], {}).get(self._zone, [])

    @property
    def native_value(self) -> int:
        return len(self._vessels())

    @property
    def extra_state_attributes(self) -> dict:
        vessels = self._vessels()
        attrs = {
            "port": self._port[PORT_NAME],
            "latitude": self._port[PORT_LAT],
            "longitude": self._port[PORT_LON],
            "port_radius_km": self._port[PORT_RADIUS],
            "approach_radius_km": self._port[PORT_APPROACH],
            # Cap list size so state attributes stay small for busy ports.
            "vessels": [v.as_dict() for v in vessels[:25]],
        }
        if len(vessels) > 25:
            attrs["vessels_truncated"] = len(vessels) - 25
        return attrs
