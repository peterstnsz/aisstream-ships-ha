# Aisstream Ships — Custom Home Assistant Integration

A custom HACS integration for Home Assistant that tracks ships in real time via the [AISstream.io](https://aisstream.io) WebSocket API. It can:

- **Track specific vessels worldwide** by MMSI. Each vessel gets a map tracker and a status sensor.
- **Watch ports**: count vessels in port, inbound, outbound, and waiting at anchor, and fire arrival/departure events.
- **Show ships in an area**, as in v1 (by default passenger ships on the River Mersey).

---

## Features

- Live data over the AISstream.io WebSocket (`cloud_push`, no polling), with permessage-deflate compression
- Status decoded to text (`Moored`, `At anchor`, `Under way using engine`, …), with the raw code kept in `status_code`
- Per vessel: position, speed, course, **true heading**, destination, ETA, draught, length/beam, ship type, call sign, IMO, AIS class
- Supports Class A and Class B transponders, plus long-range (msg 27) position reports
- Ship-type filters (passenger, cargo, tanker, tug, …) for the area and for each port
- Last known positions of tracked vessels persist across restarts
- Built-in limits: the integration never exceeds AISstream's connection, MMSI, or subscription rules (see [API limits](#aisstream-api-limits))
- A diagnostics download and a stream status sensor for debugging

---

## Installation via HACS

1. In Home Assistant, go to **HACS → Integrations → ⋮ → Custom repositories**
2. Add `https://github.com/peterstnsz/aisstream-ships-ha` as an **Integration**
3. Search for **Aisstream Ships** and install
4. Restart Home Assistant
5. Go to **Settings → Devices & Services → Add Integration** and search for **Aisstream Ships**

Requires Home Assistant **2024.11** or later and a free API key from [aisstream.io](https://aisstream.io).

---

## Configuration

Setup asks for your API key (it is checked against AISstream), an optional list of vessels to track, and whether to track all ships in an area.

Everything else is under **Settings → Devices & Services → Aisstream Ships → Configure**:

| Menu                           | What it does                                                                                  |
| ------------------------------ | --------------------------------------------------------------------------------------------- |
| **Area and general settings**  | Area on/off, bounding box(es), number of slots, minimum length, ship types, stale timeout     |
| **Tracked vessels**            | Up to 200 MMSI numbers (9 digits each)                                                        |
| **Add a port** / **Remove ports** | Up to 20 ports, each with a centre, a port radius, an approach radius, destination keywords, and ship types |

Saving options reconnects the stream with the new subscription.

### Tracking specific vessels

Enter the vessels' MMSI numbers (find them on any AIS website). For each vessel you get:

| Entity                                 | State                         |
| -------------------------------------- | ----------------------------- |
| `device_tracker.vessel_<mmsi>`         | Position on the HA map        |
| `sensor.vessel_<mmsi>_status`          | Navigational status as text   |

The device is renamed to the ship's name once AIS reports it. Both entities carry all ship attributes (speed, course, heading, destination, ETA, …). `live: false` means no position has arrived within the stale timeout. The last known position is kept.

> **Coverage note:** AISstream relies on volunteer **shore-based** receivers (roughly 50 km range, more near high antennas). Ships on the open ocean, or in areas without a receiver, only update when they come within range of one. If some of your vessels never appear, they are most likely out of coverage, not filtered out. Check the stream status sensor and the diagnostics to confirm that messages are arriving.

### Ports: inbound and outbound vessels

Each port has two circles around its centre:

- **Port radius** (default 2 km): vessels inside count as **in port**.
- **Approach radius** (default 15 km): moving vessels (≥ 1 kn) between the two circles are classified by course over ground:
  - **inbound**: heading within 60° of the port. ETA is estimated from distance and speed.
  - **outbound**: heading more than 120° away from the port, or crossing after leaving port.
  - vessels crossing the approach area are ignored. If their AIS destination matches one of the port's keywords (e.g. `ROTTERDAM, NLRTM`), they count as inbound.
- Stationary, anchored, or moored vessels in the approach area count as **waiting** (e.g. at anchorage).

Sensors per port: `sensor.<port>_in_port`, `_inbound`, `_outbound`, `_waiting`. The state is a count, and the `vessels` attribute lists name, MMSI, type, distance, ETA, destination, and more.

When a vessel crosses the port radius, the integration fires the event `aisstream_ships_port_event` with `event: arrival` or `event: departure`:

```yaml
automation:
  - alias: Ship arrived in port
    trigger:
      - platform: event
        event_type: aisstream_ships_port_event
        event_data:
          event: arrival
    action:
      - service: notify.mobile_app_phone
        data:
          message: "{{ trigger.event.data.name }} arrived at {{ trigger.event.data.port }}"
```

### Area ships (v1 behaviour)

The area sensors are unchanged from v1. The default area covers Liverpool / River Mersey (`53.25, -3.20, 53.50, -2.85`), and you can change it under **Area and general settings**. To use several boxes, separate them with `;`.

| Entity ID                             | Description                                             |
| ------------------------------------- | ------------------------------------------------------- |
| `sensor.aisstream_ship_count`         | Number of matching ships (capped at the slot count)     |
| `sensor.aisstream_ships_header`       | Summary string, e.g. `Ships in area: 3`                 |
| `sensor.aisstream_ship_1` … `_N`      | Ship name for each slot, with full attributes           |
| `sensor.aisstream_ship_line_1` … `_N` | One-liner: `SHIP NAME (Underway > LIVERPOOL)`           |

Slot attributes:

```yaml
mmsi: 235123456
name: ROYAL IRIS
ship_type: Passenger
status: Under way using engine   # was an integer in v1 (issue #1)
status_code: 0
speed_knots: 12.4
course: 271.3
heading: 270
destination: LIVERPOOL
eta: 11-30 14:30 UTC
length_m: 152
draught_m: 5.8
latitude: 53.401
longitude: -3.012
last_seen: '2026-11-29T09:15:00+00:00'
```

---

## AISstream API limits

The integration follows the [AISstream documentation](https://aisstream.io/documentation):

| AISstream rule                                        | How the integration handles it                                                                                         |
| ----------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Max **3 subscribed connections per account** (and 3 per IP) | At most **2** connections: one for tracked vessels, one for area + ports. Only one config entry per API key is allowed. |
| Subscription must be sent within **3 s**              | Sent immediately after connecting, with a 3 s timeout                                                            |
| `FiltersShipMMSI`: max **200**, 9-character strings   | Validated in the UI and sent as zero-padded strings                                                              |
| An MMSI filter applies to the whole subscription      | Tracked vessels (worldwide box + MMSI filter) and area/ports (boxes, no filter) use separate subscriptions       |
| Subscription updates max **1 per second**             | Never re-subscribes on an open socket. Option changes reconnect instead.                                          |
| Bandwidth limits on uncompressed connections          | Negotiates permessage-deflate and warns if the server did not enable it                                           |
| Slow consumers get messages dropped                   | Messages are parsed as they arrive. Entity updates are batched every 5 s.                                         |
| Reconnect with backoff                                | Exponential backoff with jitter (5 s → 10 min). A rejected subscription waits at least 60 s.                        |

Other apps using the same API key share the 3-connection limit.

---

## Debugging

- **`sensor.aisstream_stream_status`** shows `connected`, `degraded`, or `disconnected`, with per-connection message counts, the last message time, compression status, and the last error.
- **Diagnostics**: **Settings → Devices & Services → Aisstream Ships → ⋮ → Download diagnostics** saves every ship in memory, the connection state, and the port classification (API key redacted).
- **Raw messages**: turn on debug logging to log every message received:

```yaml
logger:
  logs:
    custom_components.aisstream_ships: debug
```

---

## Example Lovelace cards

```yaml
type: map
entities:
  - device_tracker.vessel_235000001
  - device_tracker.vessel_244660000
hours_to_show: 48
```

```yaml
type: entities
title: Port of Liverpool
entities:
  - sensor.liverpool_in_port
  - sensor.liverpool_inbound
  - sensor.liverpool_outbound
  - sensor.liverpool_waiting
```

---

## Development

```
custom_components/aisstream_ships/
├── __init__.py        # Setup, options merge, registry cleanup
├── ais.py             # Pure AIS parsing, code tables, geometry, port logic
├── config_flow.py     # Config flow + options menu
├── const.py           # Constants and API limits
├── coordinator.py     # WebSocket connections, ship store, port events
├── device_tracker.py  # Map trackers for tracked vessels
├── diagnostics.py     # Diagnostics download
├── entity.py          # Shared entity base classes
├── sensor.py          # Area, vessel, port and status sensors
└── translations/en.json
tests/                 # pytest + a fake AISstream websocket server
```

Run the tests:

```bash
pip install pytest-homeassistant-custom-component
pytest
```

---

## Licence

MIT — see [LICENSE](LICENSE) if present, otherwise feel free to use and adapt.
