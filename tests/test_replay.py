"""Whole-trip checks: play a recording through run_check and judge the result."""

from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path

from fogmode.engine import MAX_EMAILS
from fogmode.feed import ReplayFeed
from fogmode.messages import alert_email, card_line
from fogmode.models import AT_RISK, LIKELY_MISSED, LOST_TRACK, ON_TRACK, Assessment, Report, Trip
from fogmode.tracker import replay

RECORDINGS = Path(__file__).parents[1] / "src/fogmode/recordings"
SIMULATED = RECORDINGS / "simulated-delhi-kanpur-gorakhpur.json"


def test_every_recording_stays_calm():
    # The targets from the plan: at most 3 emails, never the same one twice,
    # and never an email while the data is stale.
    for path in RECORDINGS.glob("*.json"):
        emails = []
        for _, result, _ in replay(ReplayFeed.load(path)):
            if result.email:
                assert not result.stale, f"{path.name}: emailed on stale data"
                emails.append(result.email)
        assert len(emails) <= MAX_EMAILS, path.name
        assert len(emails) == len(set(emails)), path.name


def test_simulated_trip_tells_the_whole_story():
    steps = list(replay(ReplayFeed.load(SIMULATED)))
    emails = [result.email for _, result, _ in steps if result.email]
    assert emails == [AT_RISK, LIKELY_MISSED, ON_TRACK]
    assert any(result.stale for _, result, _ in steps)  # the quiet gap near Aligarh
    assert steps[-1][1].done


def test_replay_checks_every_10_or_20_minutes():
    steps = list(replay(ReplayFeed.load(SIMULATED)))
    gaps = {b[0] - a[0] for a, b in pairwise(steps)}
    assert gaps <= {timedelta(minutes=10), timedelta(minutes=20)}


# --- messages ---------------------------------------------------------------

TRIP = Trip(
    train1="12004",
    train2="15004",
    junction="CNB",
    junction_name="Kanpur Central",
    destination="Gorakhpur",
    arr1=datetime.fromisoformat("2026-12-18T22:00:00+05:30"),
    dep2=datetime.fromisoformat("2026-12-18T23:40:00+05:30"),
)
NOW = datetime.fromisoformat("2026-12-18T20:12:00+05:30")
LATEST = Report(
    leg=1, at=datetime.fromisoformat("2026-12-18T20:00:00+05:30"), delay_min=95, station="Aligarh"
)


def _result(**changes) -> Assessment:
    base = dict(
        state=AT_RISK,
        margin_min=-15,
        range_min=25,
        delay1_min=115,
        delay2_min=0,
        data_age_min=12,
        stale=False,
        email=AT_RISK,
        next_check_min=10,
        check_train2=True,
        done=False,
    )
    return Assessment(**(base | changes))


def test_alert_email_says_why_and_what_to_do():
    next_trains = [
        {"departs": "23:45", "name": "early"},  # gone before train 1 can arrive: dropped
        {"departs": "00:55", "delay": 30},
        {"departs": "02:10", "delay": 0},
    ]
    subject, body = alert_email(TRIP, _result(), LATEST, NOW, next_trains)
    assert subject == "At risk: you may miss 15004 at Kanpur Central (leaves 23:40 Fri)"
    assert "Don't cancel anything yet." in body
    # Clock times, not minute counts.
    assert (
        "12004 is expected at Kanpur Central around 23:55 (due 22:00, about 1 h 55 min late)"
        in body
    )
    assert "15004 is due to leave Kanpur Central at 23:40 Fri and is on time so far" in body
    # The margin and its range, in words.
    assert "you'd be about 15 min short, but this can move about 25 min either way" in body
    assert "Last report from 12004: 12 min ago, near Aligarh, 1 h 35 min late." in body
    assert "- 00:55, running 30 min late: works if 12004 is in by 00:35" in body
    assert "- 02:10: works if 12004 is in by 01:50" in body
    assert "early" not in body
    assert "Margin" not in body
    assert "not affiliated with Indian Railways" in body


def test_email_does_not_guess_about_trains_it_has_not_checked():
    next_trains = [{"departs": "08:05", "name": "19623"}]
    _, body = alert_email(TRIP, _result(check_train2=False), LATEST, NOW, next_trains)
    assert "on time" not in body
    assert "due to leave Kanpur Central at 23:40 Fri. We start checking it at 21:40." in body
    assert "- 08:05 19623: works if 12004 is in by 07:45" in body


def test_late_second_train_shows_its_new_time():
    _, body = alert_email(TRIP, _result(delay2_min=75), LATEST, NOW, [])
    assert "15004 is running about 1 h 15 min late, so it should leave" in body
    assert "around 00:55 instead of 23:40" in body


def test_lost_track_email_says_we_cannot_tell():
    result = _result(email=LOST_TRACK, stale=True, data_age_min=50)
    subject, body = alert_email(TRIP, result, LATEST, NOW, [], status_url="https://x/t/1")
    assert subject == "We've lost track of 12004: check your change at Kanpur Central"
    assert "for 50 min, so we can't tell if you'll make 15004" in body
    assert "Please check NTES or call 139 now." in body
    assert "Live status: https://x/t/1" in body


def test_real_night_ends_safe():
    # 12556 reached Kanpur ~4 h late, but 19725 left ~1 h late too: connection made.
    steps = list(
        replay(ReplayFeed.load(RECORDINGS / "recorded-delhi-kanpur-darbhanga-2026-12-18.json"))
    )
    emails = [result.email for _, result, _ in steps if result.email]
    assert emails == [AT_RISK, ON_TRACK]
    assert steps[-1][1].done


def test_back_on_track_email_has_no_next_trains():
    subject, body = alert_email(
        TRIP,
        _result(state=ON_TRACK, email=ON_TRACK, margin_min=25),
        LATEST,
        NOW,
        [{"departs": "00:55"}],
    )
    assert subject.startswith("Back on track")
    assert "later trains" not in body


def test_replay_label_goes_in_the_subject():
    subject, _ = alert_email(TRIP, _result(email=LIKELY_MISSED), LATEST, NOW, [], label="SIMULATED")
    assert subject == "[SIMULATED] Likely missed: 15004 at Kanpur Central (leaves 23:40 Fri)"


def test_card_line_shows_data_age_and_place():
    line = card_line(TRIP, _result(), LATEST)
    assert line == "At risk · margin -15 min (±25) · last report 12 min ago, near Aligarh"


def test_card_line_says_plainly_when_data_is_stale():
    line = card_line(TRIP, _result(stale=True, data_age_min=40), LATEST)
    assert "we haven't heard from train 12004 for 40 min" in line
