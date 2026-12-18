"""The risk engine: one pure function that decides the connection state.

No AWS, no network, no clock. Everything comes in as arguments, so the same
code runs in Lambda, in tests and in replay (where `now` is just moved forward).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import (
    ALERT_STATES,
    AT_RISK,
    LIKELY_MISSED,
    LOST_TRACK,
    ON_TRACK,
    SEVERITY,
    WATCHING,
    Assessment,
    Report,
    Trip,
)

FRESH_MIN = 30  # a report younger than this counts as evidence
GROWTH_CAP_MIN = 60  # never project more than this much extra delay
BACK_ON_TRACK_MIN = 10  # margin needed to call off an alert
LAST_HOUR_MIN = 60  # this close to train 2 leaving, one fresh report is enough
MAX_EMAILS = 3
CHECK_CALM_MIN = 20
CHECK_CLOSE_MIN = 10
CLOSE_TO_CHANGE_MIN = 90
TRAIN2_WINDOW_MIN = 120
LOST_TRACK_WINDOW_MIN = 90  # data silence this close to departure gets one email
GLITCH_JUMP_MIN = 20  # a delay moving more than this...
GLITCH_WINDOW_MIN = 30  # ...within this many minutes needs a second report to believe

# Transfer time = station base minutes x the traveller's pace.
STATION_BASE_MIN = {"normal": 15, "big": 20, "very_large": 30}
PACE = {"light": 1.0, "luggage": 1.3, "elderly_or_child": 1.6}


def transfer_minutes(station_size: str = "big", pace: str = "light") -> float:
    return STATION_BASE_MIN[station_size] * PACE[pace]


def assess(trip: Trip, reports: list[Report], now: datetime) -> Assessment:
    """Decide the trip's state from the reports seen so far."""
    train1, arrived = _until_junction(trip, _sorted(reports, leg=1, now=now))
    train2 = _sorted(reports, leg=2, now=now)
    latest = _reading(trip, train1, train2, now)

    to_departure = _minutes(trip.dep2 - now) + latest.delay2
    # Once train 1 is at the junction its delay is known, not stale.
    stale = not arrived and (latest.age is None or latest.age >= FRESH_MIN)
    needed = 1 if to_departure <= LAST_HOUR_MIN else 2

    if to_departure < 0 or stale or arrived:
        # Train 2 has left, the data is too old to act on, or the traveller is
        # already at the junction and can see the departure board themselves.
        state = trip.state
    else:
        state = _next_state(trip, train1, train2, now, latest.state, needed)

    email = None
    room = len(trip.emails_sent) < MAX_EMAILS
    if state != trip.state and _worth_an_email(trip.state, state):
        if not _said_already(trip.emails_sent, state) and room:
            email = state
    elif stale and _lost_track(trip, to_departure, latest.age) and room:
        email = LOST_TRACK  # silence would look like "all fine": say we can't tell

    to_change = _minutes(trip.arr1 - now) + latest.delay1
    close = SEVERITY[state] >= SEVERITY[WATCHING] or to_change <= CLOSE_TO_CHANGE_MIN

    return Assessment(
        state=state,
        margin_min=round(latest.margin, 1),
        range_min=round(latest.range, 1),
        delay1_min=round(latest.delay1, 1),
        delay2_min=round(latest.delay2, 1),
        data_age_min=None if latest.age is None else round(latest.age, 1),
        stale=stale,
        email=email,
        next_check_min=CHECK_CLOSE_MIN if close else CHECK_CALM_MIN,
        check_train2=to_departure <= TRAIN2_WINDOW_MIN,
        done=to_departure < 0,
        arrived1=arrived,
    )


def train1_so_far(trip: Trip, reports: list[Report], now: datetime | None = None):
    """Train 1's usable reports (glitches dropped, none past the junction) and
    whether it has reached the junction. `now=None` means every report given."""
    if now is None:
        now = max((r.at for r in reports), default=datetime.min.replace(tzinfo=trip.arr1.tzinfo))
    return _until_junction(trip, _sorted(reports, leg=1, now=now))


# --- one reading: margin and range from the reports up to a point ----------


@dataclass
class _Reading:
    margin: float
    range: float
    delay1: float
    delay2: float
    age: float | None
    state: str


def _reading(trip: Trip, train1: list[Report], train2: list[Report], now: datetime) -> _Reading:
    delay1, minutes_left = _projected_delay(trip, train1, now)
    delay2 = train2[-1].delay_min if train2 else 0.0
    age = _minutes(now - train1[-1].at) if train1 else None

    #  margin = (dep2 + d2) - (arr1 + d1) - transfer
    margin = _minutes(trip.dep2 - trip.arr1) + delay2 - delay1 - trip.transfer_min
    #  range = 10 + 0.3 per minute of data age + 5 per hour train 1 still has to run
    range_ = 10 + 0.3 * (age or 0) + 5 * (minutes_left / 60)

    if margin - range_ >= 0:
        state = ON_TRACK
    elif margin >= 0:
        state = WATCHING
    elif margin + range_ >= 0:
        state = AT_RISK
    else:
        state = LIKELY_MISSED
    return _Reading(margin, range_, delay1, delay2, age, state)


def _projected_delay(trip: Trip, train1: list[Report], now: datetime) -> tuple[float, float]:
    """Train 1's delay at the junction: latest delay plus the last hour's growth.

    Returns (projected delay, minutes train 1 still has to run). In fog delays
    tend to grow along the route, so we extend the recent trend, capped at
    +60 min. We never assume a train will make up time.
    """
    if not train1:
        return 0.0, max(0.0, _minutes(trip.arr1 - now))

    latest = train1[-1]
    minutes_left = max(0.0, _minutes(trip.arr1 + timedelta(minutes=latest.delay_min) - now))

    # The report closest to an hour before the latest one (30-90 min back).
    earlier = [r for r in train1 if 30 <= _minutes(latest.at - r.at) <= 90]
    if not earlier:
        return latest.delay_min, minutes_left
    base = min(earlier, key=lambda r: abs(_minutes(latest.at - r.at) - 60))
    rate = (latest.delay_min - base.delay_min) / _minutes(latest.at - base.at)
    growth = min(max(rate * minutes_left, 0.0), GROWTH_CAP_MIN)
    return latest.delay_min + growth, minutes_left


# --- evidence rules ---------------------------------------------------------


def _next_state(trip, train1, train2, now, current: str, needed: int) -> str:
    previous = trip.state

    # Moving up to an alert needs `needed` fresh reports that agree.
    if current in ALERT_STATES and SEVERITY[current] > SEVERITY[previous]:
        readings = _fresh_readings(trip, train1, train2, now, needed, escalating=True)
        if readings:
            agreed = min((r.state for r in readings), key=SEVERITY.get)
            if agreed in ALERT_STATES and SEVERITY[agreed] > SEVERITY[previous]:
                return agreed
        # Not confirmed yet: show Watching on the card, stay quiet.
        return previous if SEVERITY[previous] >= SEVERITY[WATCHING] else WATCHING

    # Once alerted, only a clear recovery on fresh reports calls it off.
    if previous in ALERT_STATES:
        readings = _fresh_readings(trip, train1, train2, now, needed, escalating=False)
        if readings and all(r.margin >= BACK_ON_TRACK_MIN for r in readings):
            return ON_TRACK
        return previous

    # On track and Watching are silent, so they simply follow the data.
    return current


def _fresh_readings(trip, train1, train2, now, needed, escalating) -> list[_Reading] | None:
    """Readings as of the last `needed` reports.

    Raising an alert needs that many reports from train 1 itself: train 2
    reporting again says nothing new about train 1's delay. Calling an alert
    off may also use train 2's reports, since in fog a late second train is
    often what saves the connection. Returns None if any of those reports is
    stale or train 1 had not reported yet.
    """
    source = train1 if escalating else train1 + train2
    times = sorted({r.at for r in source}, reverse=True)[:needed]
    if len(times) < needed or any(_minutes(now - t) >= FRESH_MIN for t in times):
        return None
    readings = []
    for t in times:
        upto1 = [r for r in train1 if r.at <= t]
        upto2 = [r for r in train2 if r.at <= t]
        if not upto1:
            return None
        readings.append(_reading(trip, upto1, upto2, now))
    return readings


def _lost_track(trip: Trip, to_departure: float, age: float | None) -> bool:
    """Data went quiet close to departure while the trip was not clearly safe."""
    return (
        age is not None  # we did have reports; this is not "train not started"
        and 0 <= to_departure <= LOST_TRACK_WINDOW_MIN
        and trip.state != ON_TRACK
        and LOST_TRACK not in trip.emails_sent
    )


def _said_already(sent: list[str], state: str) -> bool:
    """True if this state was emailed and nothing has changed since.

    An alert can be sent again after a "back on track" email, because the
    traveller now believes they are safe. Never the same email twice in a row.
    """
    if state == ON_TRACK:
        return bool(sent) and sent[-1] == ON_TRACK
    last_all_clear = max((i for i, s in enumerate(sent) if s == ON_TRACK), default=-1)
    return state in sent[last_all_clear + 1 :]


def _worth_an_email(old: str, new: str) -> bool:
    if new in ALERT_STATES:
        return True
    return new == ON_TRACK and old in ALERT_STATES  # one calm "back on track"


# --- helpers ----------------------------------------------------------------


def _sorted(reports: list[Report], leg: int, now: datetime) -> list[Report]:
    """One train's reports up to `now`, oldest first, with GPS glitches dropped.

    Crowdsourced GPS sometimes reports a delay hours off, up or down. A jump of
    20+ minutes within half an hour of the last good report is held back until
    the next report agrees with it; a jump that is never confirmed is dropped.
    After half an hour a new level is believed on its own.
    """
    kept: list[Report] = []
    held: Report | None = None  # a jump waiting for a second report
    for r in sorted((r for r in reports if r.leg == leg and r.at <= now), key=lambda r: r.at):
        if kept and _jump(kept[-1], r):
            if held is not None and abs(held.delay_min - r.delay_min) <= GLITCH_JUMP_MIN:
                kept += [held, r]  # two reports agree on the new level: it is real
                held = None
            else:
                held = r
            continue
        held = None
        kept.append(r)
    return kept


def _jump(good: Report, r: Report) -> bool:
    return (
        abs(r.delay_min - good.delay_min) > GLITCH_JUMP_MIN
        and _minutes(r.at - good.at) < GLITCH_WINDOW_MIN
    )


def _until_junction(trip: Trip, train1: list[Report]) -> tuple[list[Report], bool]:
    """Train 1's reports up to the junction, and whether it has got there.

    Train 1 runs on after the change, and the delay it picks up later has
    nothing to do with the traveller, who is already on the platform. A report
    from the junction itself is its arrival; one from further on is not used.
    """
    for i, r in enumerate(train1):
        if r.station and r.station == trip.junction_name:
            return train1[: i + 1], True
        if r.station and r.station in trip.after1:
            return train1[: max(i, 1)], True
    return train1, False


def _minutes(delta: timedelta) -> float:
    return delta.total_seconds() / 60
