"""A trip as it is saved between checks: one JSON document per trip.

Saving the whole trip as one JSON string keeps DynamoDB simple (no Decimal
conversions, no schema to migrate) and the same document works in tests.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime

from .feed import trip_from_dict
from .models import Report, Trip


@dataclass
class TripRecord:
    trip_id: str
    trip: Trip
    reports: list[Report] = field(default_factory=list)
    next_trains: list[dict] = field(default_factory=list)
    checks: int = 0  # checks run so far (a cap keeps a stuck trip from running forever)
    done: bool = False
    # Replay mode: a recording plays instead of live data, `speed` times faster.
    replay: dict | None = None
    speed: float = 1.0
    started: datetime | None = None  # real time the trip was created


def dump(rec: TripRecord) -> str:
    trip = rec.trip
    return json.dumps(
        {
            "trip_id": rec.trip_id,
            "trip": {
                "train1": trip.train1,
                "train2": trip.train2,
                "junction": trip.junction,
                "junction_name": trip.junction_name,
                "destination": trip.destination,
                "arr1": trip.arr1.isoformat(),
                "dep2": trip.dep2.isoformat(),
                "transfer_min": trip.transfer_min,
                "state": trip.state,
                "emails_sent": trip.emails_sent,
                "run1": trip.run1,
                "run2": trip.run2,
            },
            "reports": [
                {"leg": r.leg, "at": r.at.isoformat(), "delay": r.delay_min, "station": r.station}
                for r in rec.reports
            ],
            "next_trains": rec.next_trains,
            "checks": rec.checks,
            "done": rec.done,
            "replay": rec.replay,
            "speed": rec.speed,
            "started": rec.started.isoformat() if rec.started else None,
        }
    )


def load(text: str) -> TripRecord:
    d = json.loads(text)
    trip = trip_from_dict(d["trip"])
    trip.state = d["trip"]["state"]
    trip.emails_sent = d["trip"]["emails_sent"]
    return TripRecord(
        trip_id=d["trip_id"],
        trip=trip,
        reports=[
            Report(
                leg=r["leg"],
                at=datetime.fromisoformat(r["at"]),
                delay_min=r["delay"],
                station=r["station"],
            )
            for r in d["reports"]
        ],
        next_trains=d["next_trains"],
        checks=d["checks"],
        done=d["done"],
        replay=d["replay"],
        speed=d["speed"],
        started=datetime.fromisoformat(d["started"]) if d["started"] else None,
    )
