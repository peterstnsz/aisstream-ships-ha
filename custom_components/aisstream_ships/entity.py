"""Shared entity base classes."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .ais import Ship
from .const import DOMAIN, SIGNAL_UPDATE
from .coordinator import AisstreamShipsCoordinator


class AisstreamEntity(Entity):
    """Push-updated entity: refreshed when the coordinator flushes."""

    _attr_should_poll = False

    def __init__(self, coordinator: AisstreamShipsCoordinator, entry) -> None:
        self.coordinator = coordinator
        self._entry = entry

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{SIGNAL_UPDATE}_{self._entry.entry_id}", self._handle_update
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class VesselEntity(AisstreamEntity):
    """Entity belonging to one tracked vessel (device per MMSI)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, mmsi: int) -> None:
        super().__init__(coordinator, entry)
        self.mmsi = mmsi
        ship = coordinator.ships.get(mmsi)
        self._device_id_str = f"{entry.entry_id}_vessel_{mmsi:09d}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device_id_str)},
            name=(ship.name if ship and ship.name else f"Vessel {mmsi:09d}"),
            manufacturer="AISstream.io",
            model="AIS vessel",
            serial_number=f"MMSI {mmsi:09d}",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"https://www.marinetraffic.com/en/ais/details/ships/mmsi:{mmsi}",
        )

    @property
    def ship(self) -> Ship | None:
        return self.coordinator.ships.get(self.mmsi)

    @callback
    def _handle_update(self) -> None:
        # Rename the device once AIS tells us the ship's name (only while the
        # user has not renamed it themselves).
        ship = self.ship
        if ship and ship.name and self.device_entry:
            # Look the device up by its registry id. Home Assistant deprecated
            # lookups by identifier (async_get_device) in 2026.x, and they stop
            # working in 2027.8. A lookup by id works on every supported version.
            dev_reg = dr.async_get(self.hass)
            device = dev_reg.async_get(self.device_entry.id)
            if device and device.name != ship.name and not device.name_by_user:
                dev_reg.async_update_device(device.id, name=ship.name)
        super()._handle_update()
