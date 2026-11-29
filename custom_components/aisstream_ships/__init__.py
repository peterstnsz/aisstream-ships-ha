"""Aisstream Ships integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store

from .ais import parse_bbox
from .const import (
    CONF_AREA_BBOX,
    CONF_AREA_ENABLED,
    CONF_BOUNDING_BOX,
    CONF_PORTS,
    CONF_VESSELS,
    DEFAULT_BBOX,
    DOMAIN,
    PORT_ID,
)
from .coordinator import STORAGE_VERSION, AisstreamShipsCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.DEVICE_TRACKER]

type AisstreamConfigEntry = ConfigEntry[AisstreamShipsCoordinator]


def build_conf(entry: ConfigEntry) -> dict:
    """Merge entry data + options (options win) and resolve the area boxes."""
    conf = {**entry.data, **entry.options}
    boxes = DEFAULT_BBOX
    if conf.get(CONF_AREA_BBOX):
        try:
            boxes = parse_bbox(conf[CONF_AREA_BBOX])
        except ValueError:
            _LOGGER.error("Invalid area bounding box %r, using default", conf[CONF_AREA_BBOX])
    elif conf.get(CONF_BOUNDING_BOX):
        boxes = conf[CONF_BOUNDING_BOX]  # legacy list form
    conf["_area_boxes"] = boxes
    conf.setdefault(CONF_AREA_ENABLED, True)
    return conf


def expected_ids(entry: ConfigEntry, conf: dict) -> tuple[set[str], set[str]]:
    """Unique IDs / device identifiers this entry should currently have."""
    eid = entry.entry_id
    uids = {f"{eid}_status"}
    devices: set[str] = set()
    if conf.get(CONF_AREA_ENABLED, True):
        uids |= {f"{eid}_count", f"{eid}_header"}
        for i in range(1, conf.get("max_ships", 10) + 1):
            uids |= {f"{eid}_ship_{i}", f"{eid}_line_{i}"}
    for mmsi in conf.get(CONF_VESSELS, []):
        uids |= {f"{eid}_vessel_{mmsi}", f"{eid}_vessel_{mmsi}_status"}
        devices.add(f"{eid}_vessel_{mmsi}")
    for port in conf.get(CONF_PORTS, []):
        pid = port[PORT_ID]
        uids |= {f"{eid}_port_{pid}_{z}" for z in ("in_port", "inbound", "outbound", "waiting")}
        devices.add(f"{eid}_port_{pid}")
    return uids, devices


def _cleanup_registry(hass: HomeAssistant, entry: ConfigEntry, conf: dict) -> None:
    """Remove entities/devices for vessels, ports or slots that were removed."""
    uids, devices = expected_ids(entry, conf)
    ent_reg = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if ent.unique_id not in uids:
            ent_reg.async_remove(ent.entity_id)
    dev_reg = dr.async_get(hass)
    for dev in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if not any(i[0] == DOMAIN and i[1] in devices for i in dev.identifiers):
            dev_reg.async_update_device(dev.id, remove_config_entry_id=entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: AisstreamConfigEntry) -> bool:
    conf = build_conf(entry)
    _cleanup_registry(hass, entry, conf)
    coordinator = AisstreamShipsCoordinator(hass, entry, conf)
    await coordinator.async_start()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    # Options changed: reconnect with the new subscription. Reconnecting (rather
    # than re-subscribing on the open socket) keeps us well inside the
    # 1-update-per-second limit.
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AisstreamConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
