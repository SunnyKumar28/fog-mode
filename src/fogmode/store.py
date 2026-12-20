"""A trip as it is saved between checks: one JSON document per trip.

Saving the whole trip as one JSON string keeps DynamoDB simple (no Decimal
conversions, no schema to migrate) and the same document works in tests.
The traveller's email address is not stored here: SNS holds the subscription,
and we keep only its ID.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime

from .feed import trip_from_dict
from .models import Assessment, Report, Trip


@dataclass
class TripRecord:
    trip_id: str
    trip: Trip
    reports: list[Report] = field(default_factory=list)
    next_trains: list[dict] = field(default_factory=list)
    checks: int = 0  # checks run so far (a cap keeps a stuck trip from running forever)
    done: bool = False
    wakes: int = 0  # scheduled invocations so far; names the next schedule
    confirmed: bool = False  # the traveller confirmed the email subscription
    # Replay mode: a recording plays instead of live data, `speed` times faster.
    replay: dict | None = None
    speed: float = 1.0
    started: datetime | None = None  # real time the replay clock started
    due: datetime | None = None  # real time the next check was booked for
    created: datetime | None = None  # real time the trip was set up
    summary: str = ""  # the sentence echoed back at setup
    label: str = ""  # the traveller's own name for the trip, e.g. "Maa's trip"
    subscription: str = ""  # SNS subscription ARN for this trip's emails
    last_checked: datetime | None = None  # real time of the latest check
    last: Assessment | None = None  # the latest check's result, for the status page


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
                "dep1": _iso(trip.dep1),
                "after1": trip.after1,
            },
            "reports": [
                {"leg": r.leg, "at": r.at.isoformat(), "delay": r.delay_min, "station": r.station}
                for r in rec.reports
            ],
            "next_trains": rec.next_trains,
            "checks": rec.checks,
            "done": rec.done,
            "wakes": rec.wakes,
            "confirmed": rec.confirmed,
            "replay": rec.replay,
            "speed": rec.speed,
            "started": _iso(rec.started),
            "due": _iso(rec.due),
            "created": _iso(rec.created),
            "summary": rec.summary,
            "label": rec.label,
            "subscription": rec.subscription,
            "last_checked": _iso(rec.last_checked),
            "last": asdict(rec.last) if rec.last else None,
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
        wakes=d.get("wakes", 0),
        confirmed=d.get("confirmed", False),
        replay=d["replay"],
        speed=d["speed"],
        started=_dt(d["started"]),
        due=_dt(d.get("due")),
        created=_dt(d.get("created")),
        summary=d.get("summary", ""),
        label=d.get("label", ""),
        subscription=d.get("subscription", ""),
        last_checked=_dt(d.get("last_checked")),
        last=Assessment(**d["last"]) if d.get("last") else None,
    )


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _dt(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None
