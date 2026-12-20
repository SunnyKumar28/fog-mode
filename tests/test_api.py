"""The web API, end to end in memory: set up a trip, check it, read its status."""

import json
from datetime import UTC, datetime, timedelta

from fakes import FakeCloud

from fogmode.api import route
from fogmode.cloud import LIVE_SLOTS, check_trip
from fogmode.engine import assess
from fogmode.store import load

NOW = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)  # 15:30 IST, before the real trip
TRIP = {
    "train1": "12556",
    "train2": "19725",
    "board": "NDLS",
    "date": "2026-12-17",
    "change": "CNB",
    "pace": "luggage",
    "email": "traveller@example.com",
    "label": "Home for the holidays",
}


def call(cloud, method, path, body=None, query=None, now=NOW):
    response = route(method, path, query or {}, json.dumps(body or {}), cloud, now)
    return response["statusCode"], json.loads(response["body"])


def test_train_lookup_names_the_train_and_where_to_board():
    code, info = call(FakeCloud(), "GET", "/api/train/12556")
    assert code == 200
    assert info["name"] == "Gorakhdham SF Express"
    assert {"code": "NDLS", "name": "New Delhi", "departs": "21:25"} in info["boarding"]


def test_change_stations_for_the_two_trains():
    query = {"train1": "12556", "train2": "19725", "board": "NDLS"}
    code, options = call(FakeCloud(), "GET", "/api/changes", query=query)
    assert code == 200
    assert [o["code"] for o in options] == ["CNB", "ON", "BBK", "GD", "GKP"]


def test_new_trip_is_echoed_subscribed_scheduled_and_saved():
    cloud = FakeCloud()
    code, made = call(cloud, "POST", "/api/trips", TRIP)
    assert code == 200
    assert "due at Kanpur Central 03:00 Fri" in made["summary"]
    assert "Confirm subscription" in made["confirm"]
    assert list(cloud.trip_of.values()) == [made["trip_id"]]  # its own topic
    assert cloud.schedules == [NOW + timedelta(minutes=1)]
    # The email address itself is not saved with the trip.
    assert "traveller@example.com" not in cloud.saved[made["trip_id"]]


def test_status_before_and_after_email_confirmation():
    cloud = FakeCloud()
    _, made = call(cloud, "POST", "/api/trips", TRIP)
    _, view = call(cloud, "GET", f"/api/trips/{made['trip_id']}")
    assert view["mode"] == "LIVE"
    assert view["email_confirmed"] is False
    assert view["state"] is None  # not checked yet
    cloud.confirm_all()
    _, view = call(cloud, "GET", f"/api/trips/{made['trip_id']}")
    assert view["email_confirmed"] is True


def test_demo_replays_the_real_night_and_the_status_page_follows_it():
    cloud = FakeCloud()
    code, made = call(cloud, "POST", "/api/demo", {"email": "judge@example.com"})
    assert code == 200
    trip_id = made["trip_id"]
    cloud.confirm_all()
    when = NOW + timedelta(minutes=1)
    while (result := check_trip(trip_id, cloud, when)) and not result.done:
        when = cloud.schedules[-1]
    subjects = [subject for _, subject, _ in cloud.emails]
    assert [s.split("]")[1].split(":")[0].strip() for s in subjects] == ["At risk", "Back on track"]
    assert when - NOW < timedelta(minutes=45)  # the whole demo plays in minutes

    _, view = call(cloud, "GET", f"/api/trips/{trip_id}", now=when)
    assert view["mode"] == "REPLAY"
    assert view["done"] is True
    assert view["headline"] == "Your change looks safe."
    assert view["lines"][0].startswith("12556 is expected at Kanpur Central around")
    assert view["last_checked_min"] == 0
    # What the page draws: the timeline, the delay chart and the emails already sent.
    assert view["journey"]["train1"] == "12556"
    assert view["journey"]["junction"] == "Kanpur Central"
    assert view["journey"]["arr1"] < view["journey"]["dep2"]  # same zone, so ISO text sorts
    assert len(view["history"]) >= 2
    assert all(h["delay_min"] >= 0 for h in view["history"])
    assert view["sent"] == ["AT_RISK", "ON_TRACK"]


def test_demo_still_alerts_when_the_scheduler_fires_late():
    # EventBridge Scheduler fires within the minute after the booked time. At 20x that
    # used to add up to 20 minutes of train time per check, so no two reports were ever
    # fresh together and the demo never alerted.
    cloud = FakeCloud()
    _, made = call(cloud, "POST", "/api/demo", {"email": "judge@example.com"})
    cloud.confirm_all()
    when = NOW + timedelta(minutes=1, seconds=50)
    while (result := check_trip(made["trip_id"], cloud, when)) and not result.done:
        when = cloud.schedules[-1] + timedelta(seconds=50)
    subjects = [subject for _, subject, _ in cloud.emails]
    assert [s.split("]")[1].split(":")[0].strip() for s in subjects] == ["At risk", "Back on track"]


def test_live_trips_are_capped_to_protect_the_data_plan():
    cloud = FakeCloud()
    for i in range(LIVE_SLOTS):
        assert call(cloud, "POST", "/api/trips", TRIP | {"email": f"t{i}@example.com"})[0] == 200
    code, err = call(cloud, "POST", "/api/trips", TRIP | {"email": "late@example.com"})
    assert code == 400
    assert "Try the replay demo" in err["error"]
    assert call(cloud, "POST", "/api/demo", {"email": "a@b.co"})[0] == 200  # demo still works


def test_bad_input_gets_a_plain_answer_not_a_crash():
    cloud = FakeCloud()
    assert call(cloud, "GET", "/api/train/12")[1] == {
        "error": "A train number has 5 digits, like 12556."
    }
    assert "email" in call(cloud, "POST", "/api/trips", TRIP | {"email": "nope"})[1]["error"]
    assert "can't change" in call(cloud, "POST", "/api/trips", TRIP | {"change": "LKO"})[1]["error"]
    assert (
        "already left"
        in call(cloud, "POST", "/api/trips", TRIP, now=NOW + timedelta(days=2))[1]["error"]
    )
    assert call(cloud, "GET", "/api/trips/../../etc")[0] == 400
    assert call(cloud, "GET", "/nowhere")[0] == 404
    response = route("POST", "/api/trips", {}, "not json", cloud, NOW)
    assert response["statusCode"] == 400
    assert call(cloud, "GET", "/api/train/١٢٥٥٦")[0] == 400  # Arabic-Indic digits


def test_odd_json_types_get_a_400_not_a_crash():
    cloud = FakeCloud()
    for bad in ({"date": 20261217}, {"date": None}, {"change": ["CNB"]}, {"email": 5}):
        code, err = call(cloud, "POST", "/api/trips", TRIP | bad)
        assert code == 400, bad
        assert err["error"]


def test_trips_more_than_two_days_ahead_are_refused():
    code, err = call(FakeCloud(), "POST", "/api/trips", TRIP | {"date": "2026-12-24"})
    assert code == 400
    assert "within 2 days" in err["error"]


def test_one_email_can_start_three_trips_a_day():
    cloud = FakeCloud()
    for _ in range(3):
        assert call(cloud, "POST", "/api/demo", {"email": "judge@example.com"})[0] == 200
    code, err = call(cloud, "POST", "/api/demo", {"email": " Judge@Example.com"})
    assert code == 400
    assert "3 trips today" in err["error"]


def test_status_says_waiting_when_train_1_has_not_reported():
    cloud = FakeCloud()
    _, made = call(cloud, "POST", "/api/trips", TRIP)
    rec = load(cloud.saved[made["trip_id"]])
    rec.last = assess(rec.trip, [], rec.trip.dep1)
    cloud.save(rec)
    _, view = call(cloud, "GET", f"/api/trips/{made['trip_id']}")
    assert view["state"] == "NO_DATA"
    assert view["lines"] == []
    assert "No live report from 12556 yet" in view["headline"]


def test_live_trip_gets_backup_trains_for_its_alert_email():
    cloud = FakeCloud()
    _, made = call(cloud, "POST", "/api/trips", TRIP)
    later = load(cloud.saved[made["trip_id"]]).next_trains
    assert len(later) == 5
    assert all(set(t) == {"departs", "name"} for t in later)
