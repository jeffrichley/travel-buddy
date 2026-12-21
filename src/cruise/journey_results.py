"""A Journey as stored text: the snapshot a look keeps and the report reads back.

JSON of every field of each leg, so the report needs no join and a later `reparse`
cannot change what a past look showed.
"""

import json
from dataclasses import asdict
from datetime import date
from typing import Any

from cruise.detail import Package
from cruise.journey import Departure, Journey


def _leg(leg: Departure) -> dict[str, Any]:
    data = asdict(leg)
    del data["calls"]  # only what met a must-visit entry is kept: `met`
    data["depart"] = leg.depart.isoformat()
    package = leg.package
    data["package"] = (
        None
        if package is None
        else [package.land_nights, package.sea_nights, package.kind]
    )
    return data


def encode_journey(journey: Journey) -> str:
    """The Journey as JSON text."""
    return json.dumps(
        {
            "legs": [_leg(leg) for leg in journey.legs],
            "end_transfer_km": journey.end_transfer_km,
            "end_name": journey.end_name,
            "ashore_rate": journey.ashore_rate,
        }
    )


def decode_journey(text: str) -> Journey:
    """The Journey `encode_journey` wrote."""
    data = json.loads(text)
    legs = []
    for raw in data["legs"]:
        package = raw.pop("package")
        legs.append(
            Departure(
                **{
                    **raw,
                    "depart": date.fromisoformat(raw["depart"]),
                    "met": tuple(raw.get("met", ())),
                },
                package=None if package is None else Package(*package),
            )
        )
    return Journey(
        tuple(legs),
        data["end_transfer_km"],
        data["end_name"],
        data.get("ashore_rate", 0),
    )
