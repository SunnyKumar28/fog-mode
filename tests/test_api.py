"""The web API, end to end in memory: set up a trip, check it, read its status."""

import json
from datetime import UTC, datetime, timedelta

from fakes import FakeCloud

from fogmode.api import MAX_LIVE_TRIPS, route
from fogmode.cloud import check_trip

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
    assert cloud.subscriptions == {"arn:sub:1": [made["trip_id"]]}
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
    cloud.confirmed.add("arn:sub:1")
    _, view = call(cloud, "GET", f"/api/trips/{made['trip_id']}")
    assert view["email_confirmed"] is True


def test_demo_replays_the_real_night_and_the_status_page_follows_it():
    cloud = FakeCloud()
    code, made = call(cloud, "POST", "/api/demo", {"email": "judge@example.com"})
    assert code == 200
    trip_id = made["trip_id"]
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


def test_live_trips_are_capped_to_protect_the_data_plan():
    cloud = FakeCloud()
    for _ in range(MAX_LIVE_TRIPS):
        assert call(cloud, "POST", "/api/trips", TRIP)[0] == 200
    code, err = call(cloud, "POST", "/api/trips", TRIP)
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
