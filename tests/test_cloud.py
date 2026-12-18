"""The Lambda check, run against an in-memory stand-in for AWS."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fogmode.cloud import MAX_CHECKS, check_trip
from fogmode.feed import ReplayFeed, trip_from_dict
from fogmode.models import AT_RISK, ON_TRACK
from fogmode.store import TripRecord, dump, load
from fogmode.tracker import replay

REAL_NIGHT = (
    Path(__file__).parents[1] / "recordings/recorded-delhi-kanpur-darbhanga-2026-12-18.json"
)
T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


class FakeCloud:
    """Keeps trips as saved JSON text, so every check also tests save/load."""

    def __init__(self):
        self.saved, self.emails, self.schedules = {}, [], []

    def load(self, trip_id):
        return load(self.saved[trip_id]) if trip_id in self.saved else None

    def save(self, rec):
        self.saved[rec.trip_id] = dump(rec)

    def send(self, trip_id, subject, body):
        self.emails.append((trip_id, subject, body))

    def schedule(self, trip_id, when, check_no):
        self.schedules.append(when)

    def api_key(self):
        raise AssertionError("replay must not call the live API")


def _replay_trip(cloud, speed=10):
    recording = json.loads(REAL_NIGHT.read_text())
    rec = TripRecord(
        trip_id="t1",
        trip=trip_from_dict(recording["trip"]),
        next_trains=recording["next_trains"],
        replay=recording,
        speed=speed,
        started=T0,
    )
    cloud.save(rec)


def _run_until_done(cloud):
    states, when = [], T0
    while True:
        result = check_trip("t1", cloud, when)
        if result is None:
            return states
        states.append(result.state)
        if result.done:
            return states
        when = cloud.schedules[-1]


def test_cloud_replay_matches_local_replay_exactly():
    cloud = FakeCloud()
    _replay_trip(cloud)
    states = _run_until_done(cloud)

    local = [result.state for _, result, _ in replay(ReplayFeed.load(REAL_NIGHT))]
    assert states == local
    subjects = [subject for _, subject, _ in cloud.emails]
    assert len(subjects) == 2
    assert "At risk: you may miss 19725 at Kanpur Central" in subjects[0]
    assert subjects[1].startswith("[RECORDED 17-18 Dec 2026] Back on track")
    assert load(cloud.saved["t1"]).trip.emails_sent == [AT_RISK, ON_TRACK]


def test_finished_trip_is_not_checked_again():
    cloud = FakeCloud()
    _replay_trip(cloud)
    _run_until_done(cloud)
    booked = len(cloud.schedules)
    assert load(cloud.saved["t1"]).done
    assert check_trip("t1", cloud, T0 + timedelta(days=1)) is None
    assert len(cloud.schedules) == booked


def test_checks_never_closer_than_a_minute():
    cloud = FakeCloud()
    _replay_trip(cloud, speed=100)  # faster than Scheduler can go
    _run_until_done(cloud)
    times = [T0, *cloud.schedules]
    assert all(b - a >= timedelta(minutes=1) for a, b in zip(times, times[1:], strict=False))


def test_a_stuck_trip_stops_after_the_check_cap():
    cloud = FakeCloud()
    _replay_trip(cloud)
    rec = load(cloud.saved["t1"])
    rec.checks = MAX_CHECKS - 1
    cloud.save(rec)
    check_trip("t1", cloud, T0)
    assert load(cloud.saved["t1"]).done
    assert cloud.schedules == []


def test_unknown_trip_does_nothing():
    assert check_trip("nope", FakeCloud(), T0) is None
