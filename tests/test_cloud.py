"""The Lambda check, run against an in-memory stand-in for AWS."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fakes import FakeCloud

from fogmode.cloud import MAX_CHECKS, check_trip
from fogmode.feed import ReplayFeed, trip_from_dict
from fogmode.models import AT_RISK, ON_TRACK
from fogmode.store import TripRecord, load
from fogmode.tracker import replay

REAL_NIGHT = (
    Path(__file__).parents[1]
    / "src/fogmode/recordings/recorded-delhi-kanpur-darbhanga-2026-12-18.json"
)
T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _replay_trip(cloud, speed=10, confirmed=True):
    recording = json.loads(REAL_NIGHT.read_text())
    rec = TripRecord(
        trip_id="t1",
        trip=trip_from_dict(recording["trip"]),
        next_trains=recording["next_trains"],
        replay=recording,
        speed=speed,
        started=T0,
        created=T0,
        subscription="arn:aws:sns:ap-south-1:1:fog-mode-t1:1",
        confirmed=confirmed,
    )
    cloud.trip_of[rec.subscription] = "t1"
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
    assert all("Live status: https://fog.test/#t=t1" in body for _, _, body in cloud.emails)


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
    assert cloud.finished == ["t1"]  # topic removed, slot freed


def test_unknown_trip_does_nothing():
    assert check_trip("nope", FakeCloud(), T0) is None


def test_nothing_happens_until_the_email_is_confirmed():
    cloud = FakeCloud()
    _replay_trip(cloud, confirmed=False)
    for minute in range(1, 4):
        assert check_trip("t1", cloud, T0 + timedelta(minutes=minute)) is None
    rec = load(cloud.saved["t1"])
    assert rec.checks == 0 and rec.reports == []
    assert rec.started == T0 + timedelta(minutes=3)  # the replay clock waits too
    assert len(set(cloud.schedule_names)) == 3  # each wait books a new schedule

    cloud.confirm_all()
    assert check_trip("t1", cloud, T0 + timedelta(minutes=4)) is not None


def test_an_email_never_confirmed_ends_the_trip_after_an_hour():
    cloud = FakeCloud()
    _replay_trip(cloud, confirmed=False)
    check_trip("t1", cloud, T0 + timedelta(minutes=61))
    assert load(cloud.saved["t1"]).done
    assert cloud.finished == ["t1"]


def _live_trip(cloud):
    recording = json.loads(REAL_NIGHT.read_text())
    trip = trip_from_dict(recording["trip"])
    trip.dep1 = datetime(2026, 12, 17, 21, 25, tzinfo=trip.arr1.tzinfo)
    rec = TripRecord(trip_id="t1", trip=trip, subscription="arn:x:fog-t1:1", created=T0)
    cloud.trip_of[rec.subscription] = "t1"
    cloud.confirmed.add(rec.subscription)
    cloud.save(rec)
    return trip


def test_live_trip_sleeps_until_half_an_hour_before_boarding():
    cloud = FakeCloud()
    trip = _live_trip(cloud)
    early = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)  # 11:30 IST, boarding 21:25 IST
    assert check_trip("t1", cloud, early) is None
    assert cloud.schedules == [trip.dep1 - timedelta(minutes=30)]
    assert load(cloud.saved["t1"]).checks == 0  # no train data spent


def test_a_failing_check_keeps_the_trip_alive():
    cloud = FakeCloud()  # its live_feed raises, as a RailRadar outage would
    trip = _live_trip(cloud)
    when = trip.dep1 + timedelta(minutes=5)
    assert check_trip("t1", cloud, when) is None
    rec = load(cloud.saved["t1"])
    assert not rec.done and rec.checks == 1
    assert cloud.schedules == [when + timedelta(minutes=5)]


def test_an_email_that_fails_to_send_is_tried_again():
    cloud = FakeCloud()
    _replay_trip(cloud)
    send, failures = cloud.send, [True]

    def flaky(subscription, subject, body):
        if failures:
            failures.pop()
            raise ConnectionError("SNS down")
        send(subscription, subject, body)

    cloud.send = flaky
    when = T0
    while not load(cloud.saved["t1"]).done:
        check_trip("t1", cloud, when)
        when = cloud.schedules[-1]
    kinds = [s.split("]")[1].split(":")[0].strip() for _, s, _ in cloud.emails]
    assert kinds == ["At risk", "Back on track"]
