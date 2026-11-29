"""Map trackers for tracked vessels."""

from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import VesselEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(VesselTracker(coordinator, entry, m) for m in coordinator.tracked)


class VesselTracker(VesselEntity, TrackerEntity):
    _attr_name = None  # use the device (ship) name
    _attr_icon = "mdi:ferry"

    def __init__(self, coordinator, entry, mmsi: int) -> None:
        super().__init__(coordinator, entry, mmsi)
        self._attr_unique_id = f"{entry.entry_id}_vessel_{mmsi:09d}"

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        return self.ship.lat if self.ship else None

    @property
    def longitude(self) -> float | None:
        return self.ship.lon if self.ship else None

    @property
    def location_accuracy(self) -> int:
        return 10

    @property
    def extra_state_attributes(self) -> dict:
        ship = self.ship
        if ship is None:
            return {
                "mmsi": self.mmsi,
                "note": "No AIS data received yet. The vessel may be outside "
                "terrestrial AIS receiver coverage (e.g. open ocean).",
            }
        attrs = ship.as_dict()
        attrs.pop("latitude", None)
        attrs.pop("longitude", None)
        if ship.last_position:
            age = datetime.now(timezone.utc) - ship.last_position
            attrs["position_age_minutes"] = round(age.total_seconds() / 60)
        attrs["live"] = self.coordinator.is_fresh(ship)
        return attrs
