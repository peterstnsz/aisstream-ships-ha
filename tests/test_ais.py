"""Unit tests for the pure AIS helpers."""

from datetime import datetime, timezone

import pytest

from custom_components.aisstream_ships.ais import (
    ZONE_IN_PORT,
    ZONE_INBOUND,
    ZONE_OUTBOUND,
    ZONE_OUTSIDE,
    ZONE_PASSING,
    ZONE_WAITING,
    apply_message,
    bbox_around,
    classify,
    in_bbox,
    nav_status_short,
    nav_status_text,
    parse_bbox,
    parse_mmsi_list,
    ship_category,
    ship_type_name,
)

from .messages import class_b_position, position, static, static_report

NOW = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)

PORT = {
    "id": "liverpool", "name": "Liverpool", "latitude": 53.45, "longitude": -3.02,
    "port_radius_km": 2.0, "approach_radius_km": 15.0,
    "destination_keywords": ["LIVERPOOL", "GBLIV"],
}


def test_nav_status_decoded():
    # Issue #1: status must be human readable, not an integer
    assert nav_status_text(0) == "Under way using engine"
    assert nav_status_text(5) == "Moored"
    assert nav_status_text(15) == "Undefined"
    assert nav_status_text(None) == "Unknown"
    assert nav_status_short(1) == "Anchored"
    assert nav_status_short(7) == "Fishing"  # previously fell through to Unknown
    assert nav_status_short(15) == "Unknown"


def test_ship_types():
    assert ship_category(69) == "passenger"
    assert ship_category(79) == "cargo"
    assert ship_category(84) == "tanker"
    assert ship_category(52) == "tug"
    assert ship_category(0) == "other"
    assert ship_type_name(71) == "Cargo (hazard A)"
    assert ship_type_name(52) == "Tug"


def test_parse_mmsi_list():
    valid, invalid = parse_mmsi_list("235123456, 244660000\n235123456;12345")
    assert valid == ["235123456", "244660000"]
    assert invalid == ["12345"]


def test_parse_bbox():
    assert parse_bbox("53.25, -3.2, 53.5, -2.85") == [[[53.25, -3.2], [53.5, -2.85]]]
    assert len(parse_bbox("1,2,3,4; 5 6 7 8")) == 2
    for bad in ("", "1,2,3", "91,0,0,0", "0,181,0,0", "a,b,c,d"):
        with pytest.raises(ValueError):
            parse_bbox(bad)


def test_bbox_around_contains_circle():
    box = bbox_around(53.45, -3.02, 15)
    assert in_bbox(53.45 + 0.13, -3.02, box)
    assert in_bbox(53.45, -3.02 - 0.22, box)
    assert not in_bbox(53.45 + 0.2, -3.02, box)


def test_class_a_messages():
    ships = {}
    ship = apply_message(ships, position(235000001, 53.4, -3.0, sog=12.4, cog=90, status=0, heading=88, name="METANAME"), NOW)
    assert ship.name == "METANAME"  # name from MetaData before static report
    assert (ship.lat, ship.lon, ship.sog, ship.cog, ship.heading) == (53.4, -3.0, 12.4, 90.0, 88)
    assert ship.ais_class == "A"
    apply_message(ships, static(235000001, "MERSEY FERRY", 60, dest="GB LIV"), NOW)
    assert ship.name == "MERSEY FERRY"
    assert ship.destination == "GB LIV"
    assert ship.call_sign == "ABCD"
    assert ship.length_m == 150 and ship.beam_m == 20
    assert ship.draught_m == 7.4
    assert ship.imo == 9123456
    assert ship.eta == "11-30 14:30 UTC"
    attrs = ship.as_dict()
    assert attrs["status"] == "Under way using engine"
    assert attrs["status_code"] == 0
    assert attrs["heading"] == 88


def test_unavailable_values():
    ships = {}
    ship = apply_message(ships, position(235000002, 91, 181, sog=102.3, cog=360), NOW)
    assert ship.lat is None and ship.last_position is None
    apply_message(ships, position(235000002, 53, -3, sog=102.3, cog=360, heading=511), NOW)
    assert ship.sog is None and ship.cog is None and ship.heading is None


def test_class_b_messages():
    ships = {}
    ship = apply_message(ships, class_b_position(235000003, 53.4, -3.0), NOW)
    assert ship.ais_class == "B" and ship.has_position
    apply_message(ships, static_report(235000003, name="LITTLE BOAT"), NOW)
    apply_message(ships, static_report(235000003, ship_type=37, call_sign="XYZ"), NOW)
    assert ship.name == "LITTLE BOAT"
    assert ship.ship_type == 37 and ship.call_sign == "XYZ"
    assert ship.length_m == 12


def test_invalid_envelope_ignored():
    ships = {}
    assert apply_message(ships, {"MessageType": "PositionReport"}, NOW) is None
    assert apply_message(ships, {"MetaData": {"MMSI": "x"}}, NOW) is None
    assert ships == {}


def _ship(lat, lon, sog, cog, status=0, dest=""):
    ships = {}
    s = apply_message(ships, position(235000010, lat, lon, sog=sog, cog=cog, status=status), NOW)
    s.destination = dest
    return s


def test_port_in_port():
    assert classify(_ship(53.45, -3.02, 0, 0, status=5), PORT).zone == ZONE_IN_PORT


def test_port_inbound_with_eta():
    # ~10 km north of port, heading south at 10 kn
    pv = classify(_ship(53.54, -3.02, 10, 180), PORT)
    assert pv.zone == ZONE_INBOUND
    assert 9 < pv.distance_km < 11
    # (10 - 2) km at 18.52 km/h ~ 26 min
    assert 24 <= pv.eta_minutes <= 29


def test_port_outbound():
    assert classify(_ship(53.54, -3.02, 10, 0), PORT).zone == ZONE_OUTBOUND


def test_port_waiting_and_outside():
    assert classify(_ship(53.54, -3.02, 0.1, 0, status=1), PORT).zone == ZONE_WAITING
    assert classify(_ship(54.0, -3.02, 10, 180), PORT).zone == ZONE_OUTSIDE


def test_port_passing_vs_destination():
    # heading east, port due south: passing...
    assert classify(_ship(53.54, -3.02, 10, 90), PORT).zone == ZONE_PASSING
    # ...unless its destination says it is bound here
    pv = classify(_ship(53.54, -3.02, 10, 90, dest="LIVERPOOL"), PORT)
    assert pv.zone == ZONE_INBOUND and pv.destination_match


def test_port_leaving_crosswise_counts_as_outbound():
    s = _ship(53.54, -3.02, 10, 90)
    s.zones["liverpool"] = ZONE_IN_PORT
    assert classify(s, PORT).zone == ZONE_OUTBOUND
