"""Config and options flow for Aisstream Ships."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)
from homeassistant.util import slugify

from .ais import SHIP_CATEGORIES, format_bbox, parse_bbox, parse_mmsi_list
from .const import (
    AISSTREAM_WS,
    CONF_API_KEY,
    CONF_AREA_BBOX,
    CONF_AREA_ENABLED,
    CONF_BOUNDING_BOX,
    CONF_MAX_SHIPS,
    CONF_MIN_LENGTH,
    CONF_PORTS,
    CONF_SHIP_CATEGORIES,
    CONF_STALE_MINUTES,
    CONF_VESSELS,
    DEFAULT_APPROACH_RADIUS,
    DEFAULT_BBOX,
    DEFAULT_MAX_SHIPS,
    DEFAULT_MIN_LENGTH,
    DEFAULT_PORT_RADIUS,
    DEFAULT_SHIP_CATEGORIES,
    DEFAULT_STALE_MINUTES,
    DOMAIN,
    MAX_MMSI_FILTERS,
    MAX_PORTS,
    PORT_APPROACH,
    PORT_CATEGORIES,
    PORT_ID,
    PORT_KEYWORDS,
    PORT_LAT,
    PORT_LON,
    PORT_NAME,
    PORT_RADIUS,
    SUBSCRIBED_MESSAGE_TYPES,
)

CATEGORY_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[SelectOptionDict(value=k, label=v) for k, v in SHIP_CATEGORIES.items()],
        multiple=True,
    )
)
MULTILINE = TextSelector(TextSelectorConfig(multiline=True))


def _num(min_v: float, max_v: float, step: float | str = 1, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(min=min_v, max=max_v, step=step, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _key_id(api_key: str) -> str:
    return hashlib.sha256(api_key.strip().encode()).hexdigest()[:16]


async def validate_api_key(session: aiohttp.ClientSession, api_key: str) -> str | None:
    """Open a short-lived subscription. Returns an error key or None.

    AISstream answers a valid subscription with SubscriptionConfirmation and
    closes the socket (or sends {"error": ...}) for an invalid key.
    """
    try:
        async with session.ws_connect(AISSTREAM_WS, compress=15, timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
            await ws.send_json({
                "APIKey": api_key,
                "BoundingBoxes": [[[0.0, 0.0], [0.01, 0.01]]],
                "FilterMessageTypes": SUBSCRIBED_MESSAGE_TYPES[:1],
            })
            try:
                async with asyncio.timeout(10):
                    async for msg in ws:
                        if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                            break
                        data = json.loads(msg.data)
                        if data.get("MessageType") == "SubscriptionConfirmation":
                            return None
                        if "error" in data:
                            return "invalid_auth"
            except TimeoutError:
                # Still open after 10 s without complaint: assume OK.
                return None
            # Closed without confirmation
            return "invalid_auth"
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "cannot_connect"


class AisstreamShipsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            # One entry per API key: AISstream allows only 3 connections per
            # account and each entry can use 2.
            await self.async_set_unique_id(_key_id(api_key))
            self._abort_if_unique_id_configured()
            vessels, invalid = parse_mmsi_list(user_input.get(CONF_VESSELS, ""))
            if invalid:
                errors[CONF_VESSELS] = "invalid_mmsi"
            elif len(vessels) > MAX_MMSI_FILTERS:
                errors[CONF_VESSELS] = "too_many_mmsi"
            else:
                err = await validate_api_key(async_get_clientsession(self.hass), api_key)
                if err:
                    errors["base"] = err
            if not errors:
                return self.async_create_entry(
                    title="Aisstream Ships",
                    data={CONF_API_KEY: api_key},
                    options={
                        CONF_AREA_ENABLED: user_input[CONF_AREA_ENABLED],
                        CONF_AREA_BBOX: format_bbox(DEFAULT_BBOX),
                        CONF_MAX_SHIPS: int(user_input[CONF_MAX_SHIPS]),
                        CONF_MIN_LENGTH: int(user_input[CONF_MIN_LENGTH]),
                        CONF_SHIP_CATEGORIES: DEFAULT_SHIP_CATEGORIES,
                        CONF_STALE_MINUTES: DEFAULT_STALE_MINUTES,
                        CONF_VESSELS: vessels,
                        CONF_PORTS: [],
                    },
                )

        user_input = user_input or {}
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_API_KEY, default=user_input.get(CONF_API_KEY, "")): str,
                vol.Optional(CONF_VESSELS, default=user_input.get(CONF_VESSELS, "")): MULTILINE,
                vol.Required(CONF_AREA_ENABLED, default=user_input.get(CONF_AREA_ENABLED, True)): BooleanSelector(),
                vol.Required(CONF_MAX_SHIPS, default=DEFAULT_MAX_SHIPS): _num(1, 20),
                vol.Required(CONF_MIN_LENGTH, default=DEFAULT_MIN_LENGTH): _num(0, 500, unit="m"),
            }),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AisstreamShipsOptionsFlow()


class AisstreamShipsOptionsFlow(OptionsFlow):
    """Menu: general settings, tracked vessels, add/remove ports."""

    @property
    def _opts(self) -> dict[str, Any]:
        # Older entries stored settings in data and options were ignored;
        # merge both so nothing is lost.
        return {**self.config_entry.data, **self.config_entry.options}

    def _save(self, **changes: Any) -> ConfigFlowResult:
        opts = {k: v for k, v in self._opts.items() if k not in (CONF_API_KEY, CONF_BOUNDING_BOX)}
        opts.update(changes)
        return self.async_create_entry(title="", data=opts)

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        menu = ["settings", "vessels", "add_port"]
        if self._opts.get(CONF_PORTS):
            menu.append("remove_port")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_settings(self, user_input=None) -> ConfigFlowResult:
        opts = self._opts
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                parse_bbox(user_input[CONF_AREA_BBOX])
            except ValueError:
                errors[CONF_AREA_BBOX] = "invalid_bbox"
            if not errors:
                return self._save(
                    **{
                        CONF_AREA_ENABLED: user_input[CONF_AREA_ENABLED],
                        CONF_AREA_BBOX: user_input[CONF_AREA_BBOX],
                        CONF_MAX_SHIPS: int(user_input[CONF_MAX_SHIPS]),
                        CONF_MIN_LENGTH: int(user_input[CONF_MIN_LENGTH]),
                        CONF_SHIP_CATEGORIES: user_input.get(CONF_SHIP_CATEGORIES, []),
                        CONF_STALE_MINUTES: int(user_input[CONF_STALE_MINUTES]),
                    }
                )
        bbox = opts.get(CONF_AREA_BBOX) or format_bbox(opts.get(CONF_BOUNDING_BOX) or DEFAULT_BBOX)
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema({
                vol.Required(CONF_AREA_ENABLED, default=opts.get(CONF_AREA_ENABLED, True)): BooleanSelector(),
                vol.Required(CONF_AREA_BBOX, default=bbox): str,
                vol.Required(CONF_MAX_SHIPS, default=opts.get(CONF_MAX_SHIPS, DEFAULT_MAX_SHIPS)): _num(1, 20),
                vol.Required(CONF_MIN_LENGTH, default=opts.get(CONF_MIN_LENGTH, DEFAULT_MIN_LENGTH)): _num(0, 500, unit="m"),
                vol.Optional(
                    CONF_SHIP_CATEGORIES,
                    default=opts.get(CONF_SHIP_CATEGORIES, DEFAULT_SHIP_CATEGORIES),
                ): CATEGORY_SELECTOR,
                vol.Required(
                    CONF_STALE_MINUTES, default=opts.get(CONF_STALE_MINUTES, DEFAULT_STALE_MINUTES)
                ): _num(5, 1440, unit="min"),
            }),
            errors=errors,
        )

    async def async_step_vessels(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            vessels, invalid = parse_mmsi_list(user_input.get(CONF_VESSELS, ""))
            if invalid:
                errors[CONF_VESSELS] = "invalid_mmsi"
            elif len(vessels) > MAX_MMSI_FILTERS:
                errors[CONF_VESSELS] = "too_many_mmsi"
            else:
                return self._save(**{CONF_VESSELS: vessels})
        current = "\n".join(self._opts.get(CONF_VESSELS, []))
        return self.async_show_form(
            step_id="vessels",
            data_schema=vol.Schema({
                vol.Optional(CONF_VESSELS, default=current): MULTILINE,
            }),
            errors=errors,
            description_placeholders={"max": str(MAX_MMSI_FILTERS)},
        )

    async def async_step_add_port(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        ports = list(self._opts.get(CONF_PORTS, []))
        if len(ports) >= MAX_PORTS:
            return self.async_abort(reason="too_many_ports")
        if user_input is not None:
            pid = slugify(user_input[PORT_NAME])
            if not pid:
                errors[PORT_NAME] = "invalid_name"
            elif any(p[PORT_ID] == pid for p in ports):
                errors[PORT_NAME] = "duplicate_port"
            elif user_input[PORT_RADIUS] >= user_input[PORT_APPROACH]:
                errors[PORT_APPROACH] = "approach_too_small"
            if not errors:
                keywords = [
                    k.strip() for k in user_input.get(PORT_KEYWORDS, "").split(",") if k.strip()
                ]
                ports.append({
                    PORT_ID: pid,
                    PORT_NAME: user_input[PORT_NAME].strip(),
                    PORT_LAT: float(user_input[PORT_LAT]),
                    PORT_LON: float(user_input[PORT_LON]),
                    PORT_RADIUS: float(user_input[PORT_RADIUS]),
                    PORT_APPROACH: float(user_input[PORT_APPROACH]),
                    PORT_KEYWORDS: keywords,
                    PORT_CATEGORIES: user_input.get(PORT_CATEGORIES, []),
                })
                return self._save(**{CONF_PORTS: ports})

        user_input = user_input or {}
        return self.async_show_form(
            step_id="add_port",
            data_schema=vol.Schema({
                vol.Required(PORT_NAME, default=user_input.get(PORT_NAME, "")): str,
                vol.Required(PORT_LAT, default=user_input.get(PORT_LAT, self.hass.config.latitude)): _num(-90, 90, "any"),
                vol.Required(PORT_LON, default=user_input.get(PORT_LON, self.hass.config.longitude)): _num(-180, 180, "any"),
                vol.Required(PORT_RADIUS, default=user_input.get(PORT_RADIUS, DEFAULT_PORT_RADIUS)): _num(0.2, 50, 0.1, "km"),
                vol.Required(PORT_APPROACH, default=user_input.get(PORT_APPROACH, DEFAULT_APPROACH_RADIUS)): _num(1, 200, 0.5, "km"),
                vol.Optional(PORT_KEYWORDS, default=user_input.get(PORT_KEYWORDS, "")): str,
                vol.Optional(PORT_CATEGORIES, default=user_input.get(PORT_CATEGORIES, [])): CATEGORY_SELECTOR,
            }),
            errors=errors,
        )

    async def async_step_remove_port(self, user_input=None) -> ConfigFlowResult:
        ports = list(self._opts.get(CONF_PORTS, []))
        if user_input is not None:
            remove = set(user_input.get("ports", []))
            return self._save(**{CONF_PORTS: [p for p in ports if p[PORT_ID] not in remove]})
        return self.async_show_form(
            step_id="remove_port",
            data_schema=vol.Schema({
                vol.Optional("ports", default=[]): SelectSelector(
                    SelectSelectorConfig(
                        options=[SelectOptionDict(value=p[PORT_ID], label=p[PORT_NAME]) for p in ports],
                        multiple=True,
                    )
                ),
            }),
        )
