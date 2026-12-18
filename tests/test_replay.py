"""Whole-trip checks: play a recording through run_check and judge the result."""

from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path

from fogmode.engine import MAX_EMAILS
from fogmode.feed import ReplayFeed
from fogmode.messages import alert_email, card_line
from fogmode.models import AT_RISK, LIKELY_MISSED, ON_TRACK, Assessment, Report, Trip
from fogmode.tracker import replay

RECORDINGS = Path(__file__).parents[1] / "recordings"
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
    next_trains = [{"departs": "00:55", "delay": 30}, {"departs": "02:10", "delay": 0}]
    subject, body = alert_email(TRIP, _result(), LATEST, NOW, next_trains)
    assert subject == "Your Kanpur Central connection is at risk"
    assert "95 min late at Aligarh 12 min ago" in body
    assert "leaves Kanpur Central at 23:40 and is on time so far" in body
    assert "Margin: -15 min (±25)" in body
    assert "Next trains to Gorakhpur: 00:55 (running 30 min late), 02:10 (on time)" in body
    assert "not affiliated with Indian Railways" in body


def test_email_does_not_guess_about_trains_it_has_not_checked():
    next_trains = [{"departs": "08:05", "name": "19623"}]
    _, body = alert_email(TRIP, _result(check_train2=False), LATEST, NOW, next_trains)
    assert "on time" not in body
    assert "leaves Kanpur Central at 23:40. We start checking it 2 hours before" in body
    assert "Next trains to Gorakhpur: 08:05 19623." in body


def test_real_night_ends_safe():
    # 12556 reached Kanpur ~4 h late, but 19725 left ~1 h late too: connection made.
    steps = list(
        replay(ReplayFeed.load(RECORDINGS / "recorded-delhi-kanpur-gorakhpur-2026-12-18.json"))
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
    assert "Next trains" not in body


def test_replay_label_goes_in_the_subject():
    subject, _ = alert_email(TRIP, _result(email=LIKELY_MISSED), LATEST, NOW, [], label="SIMULATED")
    assert subject == "[SIMULATED] You will likely miss train 15004 at Kanpur Central"


def test_card_line_shows_data_age_and_place():
    line = card_line(TRIP, _result(), LATEST)
    assert line == "At risk · margin -15 min (±25) · last report 12 min ago, near Aligarh"


def test_card_line_says_plainly_when_data_is_stale():
    line = card_line(TRIP, _result(stale=True, data_age_min=40), LATEST)
    assert "we haven't heard from train 12004 for 40 min" in line
