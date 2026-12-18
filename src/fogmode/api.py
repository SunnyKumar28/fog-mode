"""The web API and page, as one Lambda behind an HTTP API.

  GET  /                          the page
  GET  /api/train/{number}        train name and where you can board it
  GET  /api/changes?train1=&train2=&board=   where you can change
  POST /api/trips                 start watching a trip
  POST /api/demo                  start a replay of a real recorded night
  GET  /api/trips/{id}            the trip's status, for the status page

`route` takes a `cloud` object (see cloud.AwsCloud), so tests run it in memory.
"""

import json
import re
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .cloud import AwsCloud
from .feed import ReplayFeed, trip_from_dict
from .messages import HEADLINE, STATE_LABEL, trip_lines
from .setup import SetupError, boarding_options, change_options, plan_trip
from .store import TripRecord

HERE = Path(__file__).parent
DEMO = HERE / "recordings" / "recorded-delhi-kanpur-darbhanga-2026-12-18.json"
DEMO_FROM = "2026-12-18T00:20:00+05:30"  # skip the calm evening: the story starts here
DEMO_SPEED = 20  # one check a minute
MAX_LIVE_TRIPS = 3  # the free RailRadar plan allows 500 requests a month
FIRST_CHECK = timedelta(minutes=1)
TRAIN = re.compile(r"^\d{5}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PACES = ("light", "luggage", "elderly_or_child")


class BadRequest(Exception):
    pass


def handler(event, _context):
    """HTTP API (payload 2.0) entry point."""
    method = event["requestContext"]["http"]["method"]
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        import base64

        body = base64.b64decode(body).decode()
    return route(
        method,
        event.get("rawPath", "/"),
        event.get("queryStringParameters") or {},
        body,
        AwsCloud(),
        datetime.now(UTC),
    )


def route(method: str, path: str, query: dict, body: str, cloud, now: datetime) -> dict:
    try:
        if method == "GET" and path == "/":
            html = (HERE / "web" / "index.html").read_text()
            return {"statusCode": 200, "headers": {"content-type": "text/html"}, "body": html}
        if method == "GET" and path.startswith("/api/train/"):
            return _ok(train_info(cloud, path.rsplit("/", 1)[1]))
        if method == "GET" and path == "/api/changes":
            return _ok(changes(cloud, query))
        if method == "POST" and path == "/api/trips":
            return _ok(create_trip(cloud, _json(body), now))
        if method == "POST" and path == "/api/demo":
            return _ok(create_demo(cloud, _json(body), now))
        if method == "GET" and path.startswith("/api/trips/"):
            return _ok(status(cloud, path.rsplit("/", 1)[1], now))
        return _error(404, "Not found.")
    except (BadRequest, SetupError) as err:
        return _error(400, str(err))


# --- setup ------------------------------------------------------------------


def train_info(cloud, number: str) -> dict:
    tt = cloud.timetable(_train(number))
    train = tt.get("data", tt)["train"]
    return {
        "number": train["number"],
        "name": train["name"],
        "boarding": [
            {"code": s.code, "name": s.name, "departs": s.departure} for s in boarding_options(tt)
        ],
    }


def changes(cloud, query: dict) -> list[dict]:
    tt1 = cloud.timetable(_train(query.get("train1", "")))
    tt2 = cloud.timetable(_train(query.get("train2", "")))
    options = change_options(tt1, tt2, query.get("board", ""))
    if not options:
        raise BadRequest("These two trains don't share a station after where you board.")
    return [{"code": s.code, "name": s.name} for s in options]


def create_trip(cloud, req: dict, now: datetime) -> dict:
    email = _email(req.get("email", ""))
    pace = req.get("pace", "light")
    if pace not in PACES:
        raise BadRequest("Pick how fast you can change platforms.")
    try:
        ticket_date = date.fromisoformat(req.get("date", ""))
    except ValueError as err:
        raise BadRequest("Pick the date on your first ticket.") from err
    if cloud.active_live_trips() >= MAX_LIVE_TRIPS:
        raise BadRequest(
            "Fog Mode is watching as many live trips as its free data plan allows. "
            "Try the replay demo, or come back later."
        )
    tt1 = cloud.timetable(_train(req.get("train1", "")))
    tt2 = cloud.timetable(_train(req.get("train2", "")))
    plan = plan_trip(tt1, tt2, req.get("board", ""), ticket_date, req.get("change", ""), pace)
    if plan.trip.dep2 < now:
        raise BadRequest("That connection has already left.")

    rec = TripRecord(
        trip_id=_new_id(),
        trip=plan.trip,
        started=now,
        summary=plan.summary,
        label=str(req.get("label", ""))[:40],
    )
    return _start(cloud, rec, email, now)


def create_demo(cloud, req: dict, now: datetime) -> dict:
    """A real recorded night, replayed 20x faster: emails arrive in minutes."""
    email = _email(req.get("email", ""))
    recording = json.loads(DEMO.read_text())
    recording["start"] = DEMO_FROM
    feed = ReplayFeed(recording)
    rec = TripRecord(
        trip_id=_new_id(),
        trip=trip_from_dict(recording["trip"]),
        next_trains=feed.next_trains,
        replay=recording,
        speed=DEMO_SPEED,
        started=now,
        summary=(
            "Replay of a real night, 17-18 Dec 2026: 12556 Gorakhdham SF Express from "
            "New Delhi, change at Kanpur Central to 19725 for Darbhanga. "
            f"Playing {DEMO_SPEED}x faster from {feed.start:%H:%M}."
        ),
        label=feed.label,
    )
    return _start(cloud, rec, email, now)


def _start(cloud, rec: TripRecord, email: str, now: datetime) -> dict:
    rec.subscription = cloud.subscribe(rec.trip_id, email)
    cloud.save(rec)
    cloud.schedule(rec.trip_id, now + FIRST_CHECK, 0)
    return {
        "trip_id": rec.trip_id,
        "summary": rec.summary,
        "confirm": (
            "Check your inbox (and spam) for an email from AWS Notifications and tap "
            "'Confirm subscription'. Until you do, we can't email you."
        ),
    }


# --- status -----------------------------------------------------------------


def status(cloud, trip_id: str, now: datetime) -> dict:
    rec = cloud.load(trip_id) if re.fullmatch(r"[0-9a-f]{12}", trip_id) else None
    if rec is None:
        raise BadRequest("No trip with that link.")
    view = {
        "trip_id": rec.trip_id,
        "mode": "REPLAY" if rec.replay else "LIVE",
        "label": rec.label,
        "summary": rec.summary,
        "email_confirmed": cloud.email_confirmed(rec.subscription),
        "emails_sent": len(rec.trip.emails_sent),
        "done": rec.done,
        "checks": rec.checks,
        "last_checked_min": _minutes(now - rec.last_checked) if rec.last_checked else None,
        "state": None,
    }
    if rec.last:
        latest = next((r for r in reversed(rec.reports) if r.leg == 1), None)
        view |= {
            "state": rec.last.state,
            "state_label": STATE_LABEL[rec.last.state],
            "headline": HEADLINE[rec.last.state],
            "lines": trip_lines(rec.trip, rec.last),
            "stale": rec.last.stale,
            "last_report": (
                {
                    "station": latest.station,
                    "delay_min": latest.delay_min,
                    "at": latest.at.isoformat(),
                }
                if latest
                else None
            ),
            "assessment": asdict(rec.last),
        }
    return view


# --- helpers ----------------------------------------------------------------


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _train(number: str) -> str:
    number = str(number).strip()
    if not TRAIN.match(number):
        raise BadRequest("A train number has 5 digits, like 12556.")
    return number


def _email(email: str) -> str:
    email = str(email).strip()
    if not EMAIL.match(email) or len(email) > 254:
        raise BadRequest("That email address doesn't look right.")
    return email


def _json(body: str) -> dict:
    try:
        data = json.loads(body or "{}")
    except ValueError as err:
        raise BadRequest("Send JSON.") from err
    if not isinstance(data, dict):
        raise BadRequest("Send a JSON object.")
    return data


def _minutes(delta: timedelta) -> int:
    return int(delta.total_seconds() // 60)


def _ok(data) -> dict:
    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(data),
    }


def _error(code: int, message: str) -> dict:
    return {
        "statusCode": code,
        "headers": {"content-type": "application/json"},
        "body": json.dumps({"error": message}),
    }
