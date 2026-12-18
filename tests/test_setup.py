"""Setting up a trip from train numbers, on the real 12556 and 19725 timetables."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from fogmode.setup import (
    IST,
    SetupError,
    boarding_options,
    change_options,
    later_trains,
    plan_trip,
)

TT = json.loads((Path(__file__).parent / "fixtures/timetables_12556_19725.json").read_text())
T1, T2 = TT["12556"], TT["19725"]


def test_change_stations_are_the_shared_stops_after_boarding():
    assert [s.code for s in change_options(T1, T2, "NDLS")] == ["CNB", "ON", "BBK", "GD", "GKP"]
    assert "NDLS" in [s.code for s in boarding_options(T1)]


def test_real_trip_gets_every_time_from_the_timetables():
    plan = plan_trip(T1, T2, "NDLS", date(2026, 12, 17), "CNB", pace="luggage")
    trip = plan.trip
    assert trip.arr1 == datetime(2026, 12, 18, 3, 0, tzinfo=IST)  # next day
    assert trip.dep2 == datetime(2026, 12, 18, 7, 30, tzinfo=IST)
    assert (trip.run1, trip.run2) == ("2026-12-17", "2026-12-17")  # the runs we recorded
    assert trip.junction_name == "Kanpur Central"
    assert trip.destination == "Darbhanga Jn"
    assert trip.transfer_min == 26  # big station x luggage
    assert plan.summary == (
        "12556 Gorakhdham SF Express: board at New Delhi 21:25 Thu 17 Dec, "
        "due at Kanpur Central 03:00 Fri. Then 19725 Khatipura - Darbhanga Amrit Bharat "
        "Express leaves Kanpur Central 07:30 Fri for Darbhanga Jn: 4 h 30 min to change."
    )


def test_boarding_midway_uses_the_run_that_started_earlier():
    # 12556 starts at Bathinda; boarding at Kanpur after midnight is day 2 of its run.
    plan = plan_trip(T1, T2, "CNB", date(2026, 12, 18), "GKP")
    assert plan.trip.run1 == "2026-12-17"


def test_train_2_skips_days_it_does_not_run():
    # 19725 does not start on Fridays, so a Saturday-morning change waits for Sunday.
    plan = plan_trip(T1, T2, "NDLS", date(2026, 12, 18), "CNB")
    assert plan.trip.run2 == "2026-12-19"
    assert plan.trip.dep2 == datetime(2026, 12, 20, 7, 30, tzinfo=IST)


def test_impossible_change_is_refused_in_plain_words():
    with pytest.raises(SetupError, match="can't change"):
        plan_trip(T1, T2, "NDLS", date(2026, 12, 17), "LKO")
    with pytest.raises(SetupError, match="does not stop"):
        change_options(T1, T2, "XYZ")


def test_a_date_train_1_does_not_run_on_is_refused():
    t1 = json.loads(json.dumps(T1))
    t1.get("data", t1)["train"]["runDays"] = ["mon"]
    with pytest.raises(SetupError, match="doesn't leave New Delhi on Thu 17 Dec"):
        plan_trip(t1, T2, "NDLS", date(2026, 12, 17), "CNB")


def test_trip_knows_when_you_board_and_where_train_1_goes_after_the_change():
    trip = plan_trip(T1, T2, "NDLS", date(2026, 12, 17), "CNB").trip
    assert trip.dep1 == datetime(2026, 12, 17, 21, 25, tzinfo=IST)
    assert "Gorakhpur" in " ".join(trip.after1)
    assert "Kanpur Central" not in trip.after1


def test_later_trains_run_on_the_day_and_leave_after_train_2():
    between = json.loads((Path(__file__).parent / "fixtures/between_CNB_GKP.json").read_text())
    trip = plan_trip(T1, T2, "NDLS", date(2026, 12, 17), "CNB").trip
    later = later_trains(between, trip)
    assert len(later) == 5
    assert all(t["name"].split()[0] != "19725" for t in later)
    times = [t["departs"] for t in later]
    assert times[0] > "07:30"  # after train 2 on 18 Dec
    assert times == sorted(times) or times[-1] < times[0]  # may wrap past midnight
