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
import logging
import re
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import push
from .cloud import AwsCloud, email_key
from .engine import train1_so_far
from .feed import ReplayFeed, trip_from_dict
from .messages import HEADLINE, STATE_LABEL, trip_lines
from .setup import SetupError, boarding_options, change_options, later_trains, plan_trip
from .store import TripRecord

HERE = Path(__file__).parent
log = logging.getLogger(__name__)
DEMO = HERE / "recordings" / "recorded-delhi-kanpur-darbhanga-2026-12-18.json"
DEMO_FROM = "2026-12-18T01:00:00+05:30"  # the first alert lands minutes after confirming
DEMO_SPEED = 20  # one check a minute
SAMPLE_LABEL = "Sample trip"  # the demo's title on the page and in email subjects
FIRST_CHECK = timedelta(minutes=1)
MAX_AHEAD = timedelta(days=2)  # set up a live trip at most this long before boarding
TRIPS_PER_EMAIL_PER_DAY = 3  # live and replay together
DEMOS_PER_HOUR = 20
TRAIN = re.compile(r"^[0-9]{5}$")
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

        try:
            body = base64.b64decode(body).decode()
        except ValueError:
            return _error(400, "Send JSON.")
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
        if method == "GET" and path == "/api/push-key":
            return _ok({"key": push.public_key(cloud.vapid_key())})
        if method == "POST" and path.startswith("/api/trips/") and path.endswith("/push"):
            return _ok(add_device(cloud, path.split("/")[3], _json(body)))
        if method == "GET" and path in STATIC:
            name, kind = STATIC[path]
            text = (HERE / "web" / name).read_text()
            return {"statusCode": 200, "headers": {"content-type": kind}, "body": text}
        return _error(404, "Not found.")
    except (BadRequest, SetupError) as err:
        return _error(400, str(err))
    except (TypeError, ValueError, KeyError) as err:  # odd input we did not foresee
        return _error(400, f"That request doesn't look right ({type(err).__name__}).")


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
    email = _email(req.get("email"))
    pace = _text(req, "pace") or "light"
    if pace not in PACES:
        raise BadRequest("Pick how fast you can change platforms.")
    try:
        ticket_date = date.fromisoformat(_text(req, "date"))
    except ValueError as err:
        raise BadRequest("Pick the date on your first ticket.") from err
    tt1 = cloud.timetable(_train(req.get("train1")))
    tt2 = cloud.timetable(_train(req.get("train2")))
    plan = plan_trip(tt1, tt2, _text(req, "board"), ticket_date, _text(req, "change"), pace)
    if plan.trip.dep2 < now:
        raise BadRequest("That connection has already left.")
    if plan.trip.dep1 and plan.trip.dep1 - now > MAX_AHEAD:
        raise BadRequest(
            "Fog Mode watches trips that start within 2 days. Set it up closer to your journey."
        )

    rec = TripRecord(
        trip_id=_new_id(),
        trip=plan.trip,
        summary=plan.summary,
        label=_text(req, "label")[:40],
    )
    _count_email(cloud, email)
    if not cloud.reserve_slot(rec.trip_id):
        raise BadRequest(
            "Fog Mode is watching as many live trips as its free data plan allows. "
            "Try the replay demo, or come back later."
        )
    try:
        rec.next_trains = _later_trains(cloud, tt2, plan.trip)
        return _start(cloud, rec, email, now)
    except Exception:
        cloud.release_slot(rec.trip_id)
        raise


def _later_trains(cloud, tt2: dict, trip) -> list[dict]:
    """Backup trains for the alert email. A bonus: setup never fails over them."""
    destination = tt2.get("data", tt2)["train"]["destination"]["code"]
    try:
        return later_trains(cloud.between(trip.junction, destination), trip)
    except SetupError:
        return []


def create_demo(cloud, req: dict, now: datetime) -> dict:
    """A real recorded night, replayed 20x faster: emails arrive in minutes."""
    email = _email(req.get("email"))
    if not cloud.allow("demo", DEMOS_PER_HOUR, timedelta(hours=1)):
        raise BadRequest("The demo is busy right now. Try again in an hour.")
    _count_email(cloud, email)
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
            "12556 Gorakhdham SF Express from New Delhi, "
            "change at Kanpur Central to 19725 for Darbhanga."
        ),
        label=SAMPLE_LABEL,
    )
    return _start(cloud, rec, email, now)


def _count_email(cloud, email: str) -> None:
    if not cloud.allow(f"email#{email_key(email)}", TRIPS_PER_EMAIL_PER_DAY, timedelta(days=1)):
        raise BadRequest("This email address has started 3 trips today. Try again tomorrow.")


def _start(cloud, rec: TripRecord, email: str, now: datetime) -> dict:
    rec.created = now
    rec.subscription = cloud.subscribe(rec.trip_id, email)
    rec.due = now + FIRST_CHECK
    cloud.save(rec)
    cloud.schedule(rec.trip_id, rec.due, 0)
    return {
        "trip_id": rec.trip_id,
        "summary": rec.summary,
        "confirm": (
            "Check your inbox (and spam) for an email from Fog Mode "
            "(no-reply@sns.amazonaws.com) and tap 'Confirm subscription'. "
            "We start watching once you do."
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
        "email_confirmed": rec.confirmed
        or (not rec.done and cloud.email_confirmed(rec.subscription)),
        "emails_sent": len(rec.trip.emails_sent),
        "done": rec.done,
        "checks": rec.checks,
        "last_checked_min": _minutes(now - rec.last_checked) if rec.last_checked else None,
        "state": None,
        "journey": _journey(rec.trip),
        "sent": list(rec.trip.emails_sent),
        "history": [],
    }
    if rec.last:
        so_far, _ = train1_so_far(rec.trip, rec.reports)
        latest = so_far[-1] if so_far else None
        no_data = rec.last.data_age_min is None
        view |= {
            "state": "NO_DATA" if no_data else rec.last.state,
            "state_label": "Waiting for data" if no_data else STATE_LABEL[rec.last.state],
            "headline": (
                f"No live report from {rec.trip.train1} yet. We keep checking and will "
                "email you if your change looks at risk."
                if no_data
                else HEADLINE[rec.last.state]
            ),
            "lines": [] if no_data else trip_lines(rec.trip, rec.last),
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
            "history": [
                {"at": r.at.isoformat(), "delay_min": r.delay_min, "station": r.station}
                for r in so_far[-HISTORY:]
            ],
        }
    return view


HISTORY = 24  # train-1 reports drawn on the status page's delay chart


# --- push notifications -------------------------------------------------------

STATIC = {
    "/sw.js": ("sw.js", "text/javascript"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}


def add_device(cloud, trip_id: str, req: dict) -> dict:
    """Let this browser ring for the trip's alerts, and ring it once now as a test."""
    rec = cloud.load(trip_id) if re.fullmatch(r"[0-9a-f]{12}", trip_id) else None
    if rec is None:
        raise BadRequest("No trip with that link.")
    if rec.done:
        raise BadRequest("This trip is finished.")
    try:
        sub = push.check_subscription(req.get("subscription"))
    except ValueError as err:
        raise BadRequest(str(err)) from err
    subs = cloud.pushes(trip_id)
    if any(s["endpoint"] == sub["endpoint"] for s in subs):
        return {"devices": len(subs), "new": False}
    if len(subs) >= push.MAX_DEVICES:
        raise BadRequest(f"Up to {push.MAX_DEVICES} devices can get notifications for a trip.")
    test = {
        "title": "Fog Mode will ring this phone",
        "body": "Only if your change is at risk. Quiet otherwise.",
        "url": cloud.status_url(trip_id),
        "tag": f"{trip_id}-test",
        "urgent": False,
    }
    try:
        cloud.notify(sub, test, urgent=False)
    except Exception as err:
        log.warning("test push failed for trip %s: %s", trip_id, err)
        raise BadRequest("We couldn't reach this device. Try again.") from err
    cloud.save_pushes(trip_id, [*subs, sub])
    return {"devices": len(subs) + 1, "new": True}


def _journey(trip) -> dict:
    """The fixed facts of the trip, for the status page's timeline."""
    return {
        "train1": trip.train1,
        "train2": trip.train2,
        "junction": trip.junction_name or trip.junction,
        "destination": trip.destination,
        "dep1": trip.dep1.isoformat() if trip.dep1 else None,
        "arr1": trip.arr1.isoformat(),
        "dep2": trip.dep2.isoformat(),
        "transfer_min": trip.transfer_min,
    }


# --- helpers ----------------------------------------------------------------


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _text(req: dict, key: str) -> str:
    value = req.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BadRequest(f"'{key}' should be text.")
    return value.strip()


def _train(number) -> str:
    number = number.strip() if isinstance(number, str) else ""
    if not TRAIN.match(number):
        raise BadRequest("A train number has 5 digits, like 12556.")
    return number


def _email(email) -> str:
    email = email.strip() if isinstance(email, str) else ""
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
