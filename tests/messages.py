"""Sample AISstream envelopes (shape as sent by stream.aisstream.io)."""


def position(mmsi, lat, lon, sog=0.0, cog=0.0, status=0, name="", heading=511):
    return {
        "MessageType": "PositionReport",
        "MetaData": {
            "MMSI": mmsi, "MMSI_String": mmsi, "ShipName": name,
            "latitude": lat, "longitude": lon,
            "time_utc": "2026-11-29 10:00:00.123456789 +0000 UTC",
        },
        "Message": {
            "PositionReport": {
                "Cog": cog, "CommunicationState": 0, "Latitude": lat, "Longitude": lon,
                "MessageID": 1, "NavigationalStatus": status, "PositionAccuracy": True,
                "Raim": False, "RateOfTurn": 0, "RepeatIndicator": 0, "Sog": sog,
                "Spare": 0, "SpecialManoeuvreIndicator": 0, "Timestamp": 0,
                "TrueHeading": heading, "UserID": mmsi, "Valid": True,
            }
        },
    }


def static(mmsi, name, ship_type=60, a=100, b=50, c=10, d=10, dest="LIVERPOOL"):
    return {
        "MessageType": "ShipStaticData",
        "MetaData": {"MMSI": mmsi, "ShipName": name, "latitude": 0, "longitude": 0,
                     "time_utc": "2026-11-29 10:00:00 +0000 UTC"},
        "Message": {
            "ShipStaticData": {
                "AisVersion": 2, "CallSign": "ABCD@@@", "Destination": dest + "@@@@",
                "Dimension": {"A": a, "B": b, "C": c, "D": d}, "Dte": False,
                "Eta": {"Day": 30, "Hour": 14, "Minute": 30, "Month": 11},
                "FixType": 1, "ImoNumber": 9123456, "MaximumStaticDraught": 7.4,
                "MessageID": 5, "Name": name + "@@@@", "RepeatIndicator": 0,
                "Spare": False, "Type": ship_type, "UserID": mmsi, "Valid": True,
            }
        },
    }


def class_b_position(mmsi, lat, lon, sog=5.0, cog=90.0):
    return {
        "MessageType": "StandardClassBPositionReport",
        "MetaData": {"MMSI": mmsi, "ShipName": "", "latitude": lat, "longitude": lon},
        "Message": {
            "StandardClassBPositionReport": {
                "Cog": cog, "Latitude": lat, "Longitude": lon, "Sog": sog,
                "TrueHeading": 511, "UserID": mmsi, "Valid": True, "MessageID": 18,
            }
        },
    }


def static_report(mmsi, name=None, ship_type=None, call_sign=None):
    report_a = {"Name": name, "Valid": name is not None}
    report_b = {"ShipType": ship_type or 0, "CallSign": call_sign or "",
                "Dimension": {"A": 8, "B": 4, "C": 2, "D": 2},
                "Valid": ship_type is not None}
    return {
        "MessageType": "StaticDataReport",
        "MetaData": {"MMSI": mmsi, "ShipName": "", "latitude": 0, "longitude": 0},
        "Message": {
            "StaticDataReport": {
                "MessageID": 24, "PartNumber": ship_type is not None,
                "ReportA": report_a, "ReportB": report_b, "UserID": mmsi, "Valid": True,
            }
        },
    }
