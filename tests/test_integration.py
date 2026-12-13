"""End-to-end tests against a local fake AISstream websocket server."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from aiohttp import WSMsgType, web
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.aisstream_ships.config_flow import validate_api_key
from custom_components.aisstream_ships.const import DOMAIN, EVENT_PORT, WORLD_BBOX

from .messages import position, static

API_KEY = "test-key-123"
TRACKED = 235000001
FERRY = 235000002
CARGO = 235000003

PORT = {
    "id": "liverpool", "name": "Liverpool", "latitude": 53.45, "longitude": -3.02,
    "port_radius_km": 2.0, "approach_radius_km": 15.0,
    "destination_keywords": ["LIVERPOOL"], "ship_categories": [],
}


class FakeAisstream:
    """Minimal stand-in for wss://stream.aisstream.io/v0/stream."""

    def __init__(self) -> None:
        self.subscriptions: list[dict] = []
        self.sockets: list[web.WebSocketResponse] = []
        self.reject = False
        self.runner: web.AppRunner | None = None
        self.url = ""

    async def handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(compress=True)
        await ws.prepare(request)
        try:
            msg = await asyncio.wait_for(ws.receive(), 3)  # 3 s subscribe rule
        except TimeoutError:
            await ws.close()
            return ws
        sub = json.loads(msg.data)
        self.subscriptions.append(sub)
        if self.reject or sub.get("APIKey") != API_KEY:
            await ws.close()
            return ws
        await ws.send_bytes(json.dumps({
            "MessageType": "SubscriptionConfirmation",
            "Message": {"CompressionEnabled": bool(ws.compress)},
        }).encode())
        self.sockets.append(ws)
        async for m in ws:
            if m.type == WSMsgType.CLOSE:
                break
        return ws

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/v0/stream", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/v0/stream"

    async def stop(self) -> None:
        for ws in self.sockets:
            await ws.close()
        await self.runner.cleanup()

    def socket_for(self, predicate):
        for sub, ws in zip(
            [s for s in self.subscriptions if s.get("APIKey") == API_KEY], self.sockets
        ):
            if predicate(sub):
                return ws
        raise AssertionError("no matching socket")

    async def push(self, ws, *msgs) -> None:
        for m in msgs:
            await ws.send_bytes(json.dumps(m).encode())


@pytest.fixture
async def server(socket_enabled):
    srv = FakeAisstream()
    await srv.start()
    with (
        patch("custom_components.aisstream_ships.coordinator.AISSTREAM_WS", srv.url),
        patch("custom_components.aisstream_ships.config_flow.AISSTREAM_WS", srv.url),
    ):
        yield srv
    await srv.stop()


async def wait_for(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met")


def entity_id(hass, unique_suffix: str, domain="sensor") -> str:
    reg = er.async_get(hass)
    for ent in reg.entities.values():
        if ent.domain == domain and ent.unique_id.endswith(unique_suffix):
            return ent.entity_id
    raise AssertionError(f"no entity {unique_suffix}")


def make_entry(**options) -> MockConfigEntry:
    opts = {
        "area_enabled": True,
        "area_bbox": "53.25, -3.20, 53.50, -2.85",
        "max_ships": 3,
        "min_length_m": 0,
        "ship_categories": ["passenger"],
        "stale_minutes": 30,
        "vessels": [str(TRACKED)],
        "ports": [PORT],
    }
    opts.update(options)
    return MockConfigEntry(domain=DOMAIN, data={"api_key": API_KEY}, options=opts, unique_id="x")


async def test_full_flow(
    hass: HomeAssistant, server: FakeAisstream, caplog: pytest.LogCaptureFixture
) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data

    # Two subscriptions: tracked vessels (worldwide + MMSI filter) and area+ports
    await wait_for(lambda: len(server.sockets) == 2)
    vessel_sub = next(s for s in server.subscriptions if "FiltersShipMMSI" in s)
    area_sub = next(s for s in server.subscriptions if "FiltersShipMMSI" not in s)
    assert vessel_sub["FiltersShipMMSI"] == ["235000001"]  # strings, 9 chars
    assert vessel_sub["BoundingBoxes"] == WORLD_BBOX
    assert len(area_sub["BoundingBoxes"]) == 2  # area + port approach box
    assert "PositionReport" in area_sub["FilterMessageTypes"]
    assert "StandardClassBPositionReport" in area_sub["FilterMessageTypes"]
    await wait_for(lambda: coord.status == "connected")
    assert all(c.compression for c in coord.connections)

    events = []
    hass.bus.async_listen(EVENT_PORT, lambda e: events.append(e.data))

    vessel_ws = server.socket_for(lambda s: "FiltersShipMMSI" in s)
    area_ws = server.socket_for(lambda s: "FiltersShipMMSI" not in s)
    # Tracked vessel in the Persian Gulf
    await server.push(
        vessel_ws,
        position(TRACKED, 26.2, 56.3, sog=11.2, cog=135, status=0, heading=133, name="FLEET ONE"),
        static(TRACKED, "FLEET ONE", ship_type=70, dest="RAS TANURA"),
    )
    # Ferry moored in the area; cargo ship approaching the port from the north
    await server.push(
        area_ws,
        static(FERRY, "ROYAL IRIS", ship_type=60),
        position(FERRY, 53.40, -3.00, sog=0, cog=0, status=5),
        static(CARGO, "BIG BOX", ship_type=71, dest="LIVERPOOL"),
        position(CARGO, 53.54, -3.02, sog=10, cog=180, status=0),
    )
    await wait_for(lambda: len(coord.ships) == 3)
    coord._flush()
    await hass.async_block_till_done()

    # Tracked vessel: map tracker + decoded status
    tracker = hass.states.get(entity_id(hass, f"_vessel_{TRACKED}", "device_tracker"))
    assert tracker.entity_id == "device_tracker.vessel_235000001"
    assert tracker.state == "not_home"
    assert tracker.attributes["latitude"] == 26.2
    assert tracker.attributes["heading"] == 133
    assert tracker.attributes["status"] == "Under way using engine"
    assert tracker.attributes["destination"] == "RAS TANURA"
    status = hass.states.get(entity_id(hass, f"_vessel_{TRACKED}_status"))
    assert status.state == "Under way using engine"
    # Device is renamed from the AIS name without deprecated registry calls
    vessel_device = dr.async_get(hass).async_get(
        er.async_get(hass).async_get(tracker.entity_id).device_id
    )
    assert vessel_device.name == "FLEET ONE"
    assert "deprecated" not in caplog.text

    # Area slots (passenger filter): only the ferry, status decoded (issue #1)
    ship1 = hass.states.get(entity_id(hass, f"{entry.entry_id}_ship_1"))
    assert ship1.state == "ROYAL IRIS"
    assert ship1.attributes["status"] == "Moored"
    assert ship1.attributes["status_code"] == 5
    assert ship1.attributes["latitude"] == 53.40  # map-card friendly names
    assert ship1.attributes["longitude"] == -3.00
    assert hass.states.get(entity_id(hass, f"{entry.entry_id}_line_1")).state == "ROYAL IRIS (Moored > LIVERPOOL)"
    assert hass.states.get(entity_id(hass, f"{entry.entry_id}_count")).state == "1"

    # Port: ferry is ~5.6 km away, stationary -> waiting; cargo inbound
    inbound = hass.states.get(entity_id(hass, "_port_liverpool_inbound"))
    assert inbound.state == "1"
    assert inbound.attributes["vessels"][0]["name"] == "BIG BOX"
    assert inbound.attributes["vessels"][0]["eta_minutes"] > 0
    assert hass.states.get("sensor.liverpool_waiting").state == "1"
    assert hass.states.get("sensor.aisstream_stream_status").state == "connected"

    # Cargo arrives -> arrival event, then departs -> departure event + outbound
    await server.push(area_ws, position(CARGO, 53.451, -3.021, sog=0, cog=0, status=5))
    await wait_for(lambda: coord.ships[CARGO].sog == 0)
    coord._flush()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id(hass, "_port_liverpool_in_port")).state == "1"
    assert [e["event"] for e in events] == ["arrival"]
    assert events[0]["name"] == "BIG BOX" and events[0]["port"] == "Liverpool"

    await server.push(area_ws, position(CARGO, 53.50, -3.02, sog=12, cog=0, status=0))
    await wait_for(lambda: coord.ships[CARGO].sog == 12)
    coord._flush()
    await hass.async_block_till_done()
    assert [e["event"] for e in events] == ["arrival", "departure"]
    assert hass.states.get(entity_id(hass, "_port_liverpool_outbound")).state == "1"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_tracked_vessel_restored_after_restart(hass: HomeAssistant, server) -> None:
    entry = make_entry(ports=[], area_enabled=False)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await wait_for(lambda: len(server.sockets) == 1)
    await server.push(server.sockets[0], position(TRACKED, 26.2, 56.3, sog=5, name="FLEET ONE"))
    await wait_for(lambda: TRACKED in entry.runtime_data.ships)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ship = entry.runtime_data.ships[TRACKED]
    assert (ship.lat, ship.lon, ship.name) == (26.2, 56.3, "FLEET ONE")
    tracker = hass.states.get(entity_id(hass, f"_vessel_{TRACKED}", "device_tracker"))
    assert tracker.attributes["latitude"] == 26.2
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_rejected_subscription_reported(hass: HomeAssistant, server) -> None:
    server.reject = True
    entry = make_entry(ports=[], area_enabled=False)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    await wait_for(lambda: coord.connections[0].last_error is not None)
    assert "confirmed" in coord.connections[0].last_error
    status = hass.states.get(entity_id(hass, f"{entry.entry_id}_status"))
    assert status.state == "disconnected"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_no_connections_when_nothing_configured(hass: HomeAssistant, server) -> None:
    entry = make_entry(ports=[], area_enabled=False, vessels=[])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.connections == []
    assert server.subscriptions == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_legacy_entry_uses_options(hass: HomeAssistant, server) -> None:
    """v1 entries kept settings in data; options were saved but ignored."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"api_key": API_KEY, "max_ships": 4, "min_length_m": 0},
        options={"max_ships": 2},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    assert coord.max_ships == 2
    assert coord.area_boxes == [[[53.25, -3.20], [53.50, -2.85]]]
    # legacy unique IDs preserved
    entity_id(hass, f"{entry.entry_id}_ship_2")
    with pytest.raises(AssertionError):
        entity_id(hass, f"{entry.entry_id}_ship_3")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_validate_api_key(hass: HomeAssistant, server) -> None:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    assert await validate_api_key(session, API_KEY) is None
    assert await validate_api_key(session, "wrong") == "invalid_auth"


async def test_config_flow(hass: HomeAssistant) -> None:
    with (
        patch("custom_components.aisstream_ships.config_flow.validate_api_key", return_value=None),
        patch("custom_components.aisstream_ships.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_key": API_KEY, "vessels": "235000001 1234", "area_enabled": True,
             "max_ships": 5, "min_length_m": 0},
        )
        assert result["errors"] == {"vessels": "invalid_mmsi"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_key": API_KEY, "vessels": "235000001, 244660000", "area_enabled": True,
             "max_ships": 5, "min_length_m": 0},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["options"]["vessels"] == ["235000001", "244660000"]
        await hass.async_block_till_done()

        # Same key again -> aborted (protects the 3-connection account limit)
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_key": API_KEY, "vessels": "", "area_enabled": True, "max_ships": 5, "min_length_m": 0},
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = make_entry(ports=[], vessels=[])
    entry.add_to_hass(hass)
    with patch("custom_components.aisstream_ships.async_setup_entry", return_value=True):
        # add a port
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.MENU
        assert "remove_port" not in result["menu_options"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_port"})
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"name": "Rotterdam", "latitude": 51.95, "longitude": 4.05,
             "port_radius_km": 3, "approach_radius_km": 2,
             "destination_keywords": "ROTTERDAM, NLRTM", "ship_categories": ["cargo"]},
        )
        assert result["errors"] == {"approach_radius_km": "approach_too_small"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"name": "Rotterdam", "latitude": 51.95, "longitude": 4.05,
             "port_radius_km": 3, "approach_radius_km": 20,
             "destination_keywords": "ROTTERDAM, NLRTM", "ship_categories": ["cargo"]},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        port = entry.options["ports"][0]
        assert port["id"] == "rotterdam"
        assert port["destination_keywords"] == ["ROTTERDAM", "NLRTM"]
        assert entry.options["max_ships"] == 3  # other options kept

        # vessels: too many
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "vessels"})
        many = "\n".join(str(235000000 + i) for i in range(201))
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"vessels": many})
        assert result["errors"] == {"vessels": "too_many_mmsi"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"vessels": "235000001"})
        assert entry.options["vessels"] == ["235000001"]
        assert entry.options["ports"][0]["id"] == "rotterdam"

        # remove port
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert "remove_port" in result["menu_options"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "remove_port"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"ports": ["rotterdam"]})
        assert entry.options["ports"] == []
