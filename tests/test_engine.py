"""Hand-made scenarios for the risk engine.

Base trip: train 1 reaches the junction at 20:00, train 2 leaves at 21:00,
20 min to change platforms. So on time there are 40 spare minutes.
"""

from datetime import datetime, timedelta, timezone

import pytest

from fogmode.engine import assess, transfer_minutes
from fogmode.models import AT_RISK, LIKELY_MISSED, LOST_TRACK, ON_TRACK, WATCHING, Report, Trip

IST = timezone(timedelta(hours=5, minutes=30))


def at(hhmm: str, day: int = 17) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def trip(**changes) -> Trip:
    base = dict(train1="12004", train2="15004", junction="CNB", arr1=at("20:00"), dep2=at("21:00"))
    return Trip(**(base | changes))


def train1(*readings) -> list[Report]:
    return [Report(leg=1, at=at(t), delay_min=d) for t, d in readings]


# --- the numbers ------------------------------------------------------------


def test_transfer_time_is_station_base_times_pace():
    assert transfer_minutes("big", "luggage") == 26.0
    assert transfer_minutes("very_large", "elderly_or_child") == 48.0
    assert transfer_minutes("normal", "light") == 15.0


def test_on_time_train_is_on_track_and_quiet():
    result = assess(trip(), train1(("15:55", 0)), at("16:00"))
    assert result.state == ON_TRACK
    assert result.margin_min == 40
    assert result.range_min == 31.5  # 10 + 0.3 x 5 min old + 5 x 4 h left
    assert result.email is None
    assert result.next_check_min == 20
    assert result.check_train2 is False  # train 2 leaves in 5 h


def test_delay_growth_is_projected_and_capped_at_60():
    # Lost 20 min in the last hour with 5 h to go: +100, capped at +60.
    result = assess(trip(), train1(("14:55", 40), ("15:55", 60)), at("16:00"))
    assert result.delay1_min == 120
    assert result.margin_min == -80


def test_trip_across_midnight():
    t = trip(arr1=at("23:30"), dep2=at("00:40", day=18))
    result = assess(t, train1(("22:55", 10)), at("23:00"))
    assert result.margin_min == 40  # 70 min gap - 10 late - 20 transfer


# --- evidence rules ---------------------------------------------------------


def test_one_jump_in_the_feed_is_not_enough_to_alert():
    result = assess(trip(), train1(("15:20", 0), ("15:55", 95)), at("16:00"))
    assert result.state == WATCHING  # shown on the card, no email
    assert result.email is None


def test_upward_glitch_is_held_and_the_real_reports_after_it_are_kept():
    # From the real night, train 2: 13, then 417 fifteen minutes later, then 17.
    glitch = train1(("15:30", 5), ("15:45", 400), ("15:55", 6))
    result = assess(trip(), glitch, at("16:00"))
    assert result.delay1_min == 6
    # A rise that the next report confirms is believed.
    real = train1(("15:30", 0), ("15:45", 40), ("15:55", 45))
    assert assess(trip(), real, at("16:00")).delay1_min >= 45


def test_an_unconfirmed_jump_is_not_used_yet():
    result = assess(trip(), train1(("15:40", 0), ("15:55", 95)), at("16:00"))
    assert result.delay1_min == 0
    assert result.email is None


def test_gps_glitch_is_ignored_but_a_real_recovery_is_kept():
    # From the real night: 247, then 133 fifteen minutes later, then 238.
    glitch = train1(("06:06", 247), ("06:21", 133), ("06:36", 238))
    assert assess(trip(), glitch, at("06:25")).delay1_min >= 247
    # A drop confirmed half an hour later is believed.
    real = train1(("06:06", 247), ("06:21", 200), ("06:36", 200))
    assert assess(trip(), real, at("06:40")).delay1_min == 200


def test_two_fresh_reports_that_agree_send_one_alert():
    result = assess(trip(), train1(("15:40", 45), ("15:55", 50)), at("16:00"))
    assert result.state == AT_RISK
    assert result.email == AT_RISK
    assert result.next_check_min == 10


def test_at_risk_moves_to_likely_missed_on_agreeing_reports():
    t = trip(state=AT_RISK, emails_sent=[AT_RISK])
    result = assess(t, train1(("15:40", 90), ("15:55", 95)), at("16:00"))
    assert result.state == LIKELY_MISSED
    assert result.email == LIKELY_MISSED


def test_stale_data_freezes_the_state():
    result = assess(trip(), train1(("15:20", 120)), at("16:00"))  # 40 min old
    assert result.stale is True
    assert result.state == ON_TRACK
    assert result.email is None


def test_no_reports_yet_is_stale_not_an_alarm():
    result = assess(trip(), [], at("16:00"))
    assert result.stale is True
    assert result.data_age_min is None
    assert result.state == ON_TRACK


def test_reports_after_now_are_ignored():
    # Replay safety: the engine must not see the future.
    result = assess(trip(), train1(("16:30", 200)), at("16:00"))
    assert result.data_age_min is None


def test_in_the_last_hour_one_fresh_report_is_enough():
    result = assess(trip(), train1(("20:05", 50)), at("20:10"))
    assert result.state == AT_RISK
    assert result.email == AT_RISK
    assert result.check_train2 is True


# --- calling off an alert ---------------------------------------------------


def test_late_second_train_brings_the_trip_back_on_track():
    t = trip(state=AT_RISK, emails_sent=[AT_RISK])
    reports = train1(("15:40", 15), ("15:55", 15)) + [Report(leg=2, at=at("15:50"), delay_min=40)]
    result = assess(t, reports, at("16:00"))
    assert result.state == ON_TRACK
    assert result.email == ON_TRACK  # one calm "back on track"


def test_train_2_reports_count_as_fresh_evidence():
    # Train 1 reports only every 30 min, so its previous report is stale.
    # Two fresh train 2 reports showing a long delay still call off the alert.
    t = trip(state=AT_RISK, emails_sent=[AT_RISK])
    reports = train1(("15:25", 35), ("15:55", 35)) + [
        Report(leg=2, at=at("15:45"), delay_min=30),
        Report(leg=2, at=at("15:58"), delay_min=30),
    ]
    result = assess(t, reports, at("16:00"))
    assert result.margin_min == 35
    assert result.state == ON_TRACK
    assert result.email == ON_TRACK


def test_small_recovery_does_not_call_off_the_alert():
    t = trip(state=AT_RISK, emails_sent=[AT_RISK])
    result = assess(t, train1(("15:40", 35), ("15:55", 35)), at("16:00"))
    assert result.margin_min == 5  # below the +10 needed
    assert result.state == AT_RISK
    assert result.email is None


def test_a_new_fall_after_back_on_track_is_emailed():
    # The last email said "safe again", so falling back to At risk must be said.
    t = trip(state=ON_TRACK, emails_sent=[AT_RISK, ON_TRACK])
    result = assess(t, train1(("15:40", 45), ("15:55", 50)), at("16:00"))
    assert result.state == AT_RISK
    assert result.email == AT_RISK


def test_never_send_the_same_email_twice_or_more_than_three():
    t = trip(state=WATCHING, emails_sent=[AT_RISK])
    assert assess(t, train1(("15:40", 45), ("15:55", 50)), at("16:00")).email is None
    t = trip(state=ON_TRACK, emails_sent=[AT_RISK, ON_TRACK, AT_RISK])
    assert assess(t, train1(("15:40", 90), ("15:55", 95)), at("16:00")).email is None


def test_one_train_1_report_plus_train_2_reports_does_not_raise_an_alert():
    # Train 2 reporting twice says nothing new about train 1's delay.
    reports = train1(("18:00", 10), ("18:50", 10), ("19:30", 75)) + [
        Report(leg=2, at=at("19:35"), delay_min=0),
        Report(leg=2, at=at("19:40"), delay_min=0),
    ]
    result = assess(trip(dep2=at("21:30")), reports, at("19:41"))
    assert result.email is None
    assert result.state == WATCHING


def test_train_1_reports_after_the_junction_are_not_used():
    t = trip(dep2=at("20:45"), junction_name="Kanpur Central", after1=["Unnao Jn", "Ajgain"])
    reports = [
        Report(leg=1, at=at("19:45"), delay_min=10, station="Bhaupur"),
        Report(leg=1, at=at("20:05"), delay_min=10, station="Kanpur Central"),
        Report(leg=1, at=at("20:20"), delay_min=22, station="Unnao Jn"),
        Report(leg=1, at=at("20:30"), delay_min=32, station="Ajgain"),
    ]
    result = assess(t, reports, at("20:35"))
    assert result.delay1_min == 10
    assert result.arrived1 is True
    assert result.stale is False  # arrived: nothing to lose track of
    assert result.email is None


def test_first_report_past_the_junction_marks_arrival_with_the_one_before():
    t = trip(junction_name="Kanpur Central", after1=["Unnao Jn"])
    reports = [
        Report(leg=1, at=at("19:55"), delay_min=5, station="Govindpuri"),
        Report(leg=1, at=at("20:15"), delay_min=12, station="Unnao Jn"),
    ]
    result = assess(t, reports, at("20:20"))
    assert result.arrived1 is True
    assert result.delay1_min == 5


def test_stops_once_train_2_has_left():
    result = assess(trip(), train1(("21:00", 0)), at("21:30"))
    assert result.done is True


@pytest.mark.parametrize("delay", [0, 30, 60, 120, 300])
def test_state_matches_margin_and_range(delay):
    # Whatever the delay, the state must agree with the numbers it reports.
    t = trip(state=WATCHING)
    result = assess(t, train1(("20:05", delay)), at("20:10"))
    m, r = result.margin_min, result.range_min
    expected = (
        ON_TRACK if m - r >= 0 else WATCHING if m >= 0 else AT_RISK if m + r >= 0 else LIKELY_MISSED
    )
    assert result.state == expected


# --- data going quiet near departure ------------------------------------------


def test_silence_near_departure_sends_one_lost_track_email():
    t = trip(state=AT_RISK, emails_sent=[AT_RISK])
    result = assess(t, train1(("19:00", 50), ("19:10", 55)), at("19:50"))  # 40 min of silence
    assert result.stale
    assert result.email == LOST_TRACK
    t.emails_sent.append(LOST_TRACK)
    assert assess(t, train1(("19:00", 50), ("19:10", 55)), at("20:00")).email is None


def test_silence_while_safe_or_far_from_departure_stays_quiet():
    quiet = train1(("15:00", 0), ("15:10", 0))
    assert assess(trip(state=ON_TRACK), quiet, at("19:50")).email is None  # was safe
    assert assess(trip(state=AT_RISK), quiet, at("16:00")).email is None  # 5 h to go
