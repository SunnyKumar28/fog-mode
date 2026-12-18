"""Words the user sees: the trip card line and the alert emails.

Emails are written for someone half-asleep on a train, or for a relative at
home: clock times instead of minute counts, how sure we are in words, and
what to do now. No AI: fixed sentences filled with the check's numbers, so the
same situation always gives the same email.
"""

from datetime import datetime, timedelta

from .models import (
    AT_RISK,
    LIKELY_MISSED,
    LOST_TRACK,
    ON_TRACK,
    WATCHING,
    Assessment,
    Report,
    Trip,
)

STATE_LABEL = {
    ON_TRACK: "On track",
    WATCHING: "Watching",
    AT_RISK: "At risk",
    LIKELY_MISSED: "Likely missed",
}

FOOTER = (
    "Fog Mode is not affiliated with Indian Railways and never books or cancels for you.\n"
    "Train data: RailRadar, GPS from passengers' phones on board. It can be late or missing."
)


def card_line(trip: Trip, result: Assessment, latest: Report | None) -> str:
    """One line for the trip card.

    e.g. 'At risk · margin -15 min (±25) · last report 12 min ago, near Aligarh'
    """
    status = STATE_LABEL[result.state]
    if result.data_age_min is None:
        return f"{status} · no report from train {trip.train1} yet"
    margin = f"margin {result.margin_min:+.0f} min (±{result.range_min:.0f})"
    age = f"last report {_ago(result.data_age_min)}"
    if latest and latest.station:
        age += f", near {latest.station}"
    if result.stale:
        silence = f"we haven't heard from train {trip.train1} for {result.data_age_min:.0f} min"
        return f"{status} · {silence} · {margin}"
    return f"{status} · {margin} · {age}"


def alert_email(
    trip: Trip,
    result: Assessment,
    latest: Report | None,
    now: datetime,
    next_trains: list[dict],
    label: str = "",
    status_url: str = "",
) -> tuple[str, str]:
    """Subject and body for an email about `result.email`."""
    j = trip.junction_name or trip.junction
    t1, t2 = trip.train1, trip.train2
    leaves = f"{trip.dep2:%H:%M %a}"
    prefix = f"[{label}] " if label else ""

    if result.email == LOST_TRACK:
        return _lost_track(trip, result, latest, now, prefix, status_url)

    if result.email == ON_TRACK:
        subject = f"Back on track: your change at {j} looks safe again"
        lead = f"Good news: your change at {j} looks safe again."
    elif result.email == LIKELY_MISSED:
        subject = f"Likely missed: {t2} at {j} (leaves {leaves})"
        lead = f"You will most likely miss {t2} at {j}. Plan a later train, but confirm first."
    else:
        subject = f"At risk: you may miss {t2} at {j} (leaves {leaves})"
        lead = f"Your change at {j} is at risk. Don't cancel anything yet."

    lines = [lead, ""] + [f"- {line}" for line in trip_lines(trip, result)]
    if latest:
        where = f", near {latest.station}" if latest.station else ""
        ago = (now - latest.at).total_seconds() / 60
        lines.append(f"- Last report from {t1}: {_ago(ago)}{where}, {_late(latest.delay_min)}.")

    if result.email != ON_TRACK:
        lines += _backups(trip, result, next_trains)

    if status_url:
        lines += ["", f"Live status: {status_url}"]
    lines += ["", "We'll email again only if this changes (at most 3 emails per trip).", "", FOOTER]
    return prefix + subject, "\n".join(lines)


HEADLINE = {
    ON_TRACK: "Your change looks safe.",
    WATCHING: "Running late, but your change still looks possible. We're watching.",
    AT_RISK: "Your change is at risk. Don't cancel anything yet.",
    LIKELY_MISSED: "You will most likely miss your connection. Confirm, then plan a later train.",
}


def trip_lines(trip: Trip, result: Assessment) -> list[str]:
    """The three facts behind every verdict, shared by emails and the status page."""
    j = trip.junction_name or trip.junction
    expected = trip.arr1 + timedelta(minutes=result.delay1_min)
    late = f"about {_dur(result.delay1_min)} late" if result.delay1_min >= 1 else "on time"
    return [
        f"{trip.train1} is expected at {j} around {expected:%H:%M} "
        f"(due {trip.arr1:%H:%M}, {late}).",
        _train2_line(trip, result, j),
        _how_sure(trip, result),
    ]


def _train2_line(trip: Trip, result: Assessment, j: str) -> str:
    t2 = trip.train2
    if round(result.delay2_min):
        actual = trip.dep2 + timedelta(minutes=result.delay2_min)
        return (
            f"{t2} is running about {_late(result.delay2_min)}, so it should leave {j} "
            f"around {actual:%H:%M} instead of {trip.dep2:%H:%M}."
        )
    if result.check_train2:
        return f"{t2} is due to leave {j} at {trip.dep2:%H:%M %a} and is on time so far."
    follow = trip.dep2 - timedelta(hours=2)
    return (
        f"{t2} is due to leave {j} at {trip.dep2:%H:%M %a}. We start checking it at {follow:%H:%M}."
    )


def _how_sure(trip: Trip, result: Assessment) -> str:
    """The margin and its range, in words."""
    change = f"With about {trip.transfer_min:.0f} min to change platforms"
    spread = f"this can move about {result.range_min:.0f} min either way"
    m = result.margin_min
    if m >= 0:
        if m - result.range_min >= 0:
            return f"{change}, you should have about {_dur(m)} to spare, even if it slips."
        return f"{change}, you'd have about {_dur(m)} to spare, but {spread}."
    short = f"{change}, you'd be about {_dur(-m)} short"
    if m + result.range_min >= 0:
        return f"{short}, but {spread}, so you may still make it."
    return f"{short}. Even if things go well, you would still miss it."


def _backups(trip: Trip, result: Assessment, next_trains: list[dict]) -> list[str]:
    """Later trains you could still catch, each with the time train 1 must be in by."""
    arrival = trip.arr1 + timedelta(minutes=result.delay1_min)
    change = timedelta(minutes=trip.transfer_min)
    options = []
    for t in next_trains:
        departs = _next_time(t["departs"], after=trip.dep2)
        if departs - change < arrival - timedelta(minutes=result.range_min):
            continue  # gone before train 1 can possibly arrive
        name = f" {t['name']}" if t.get("name") else ""
        late = f", running {t['delay']} min late" if t.get("delay") else ""
        options.append(
            f"- {departs:%H:%M}{name}{late}: works if {trip.train1} is in by "
            f"{departs - change:%H:%M}"
        )
    if not options:
        return []
    home = f" to {trip.destination}" if trip.destination else ""
    return [
        "",
        f"If you miss it, later trains{home} (seats not checked):",
        *options[:3],
        f"Your {trip.train2} ticket is for that train only. "
        "Confirm on NTES or call 139 before you change plans.",
    ]


def _lost_track(trip, result, latest, now, prefix, status_url) -> tuple[str, str]:
    j = trip.junction_name or trip.junction
    subject = f"{prefix}We've lost track of {trip.train1}: check your change at {j}"
    lines = [
        f"We haven't had a location for {trip.train1} for {_dur(result.data_age_min or 0)}, "
        f"so we can't tell if you'll make {trip.train2} at {j} ({trip.dep2:%H:%M %a}).",
        "",
    ]
    if latest:
        where = f" near {latest.station}" if latest.station else ""
        ago = (now - latest.at).total_seconds() / 60
        lines.append(f"Last report: {_ago(ago)},{where} {_late(latest.delay_min)}.")
    lines += [
        "Please check NTES or call 139 now.",
        "We'll email again if the data comes back and things change.",
    ]
    if status_url:
        lines += ["", f"Live status: {status_url}"]
    lines += ["", FOOTER]
    return subject, "\n".join(lines)


# --- formatting helpers -----------------------------------------------------


def _ago(minutes: float) -> str:
    return "just now" if minutes < 1 else f"{_dur(minutes)} ago"


def _late(minutes: float) -> str:
    """12 -> '12 min late', -6 -> '6 min early', 0 -> 'on time'."""
    if round(minutes) == 0:
        return "on time"
    return f"{_dur(abs(minutes))} {'late' if minutes > 0 else 'early'}"


def _dur(minutes: float) -> str:
    """75 -> '1 h 15 min', 60 -> '1 h', 40 -> '40 min'."""
    total = round(minutes)
    h, m = divmod(total, 60)
    if not h:
        return f"{m} min"
    return f"{h} h" if not m else f"{h} h {m} min"


def _next_time(hhmm: str, after: datetime) -> datetime:
    """The first time-of-day `hhmm` at or after `after` (trains run daily-ish)."""
    h, m = map(int, hhmm.split(":"))
    t = after.replace(hour=h, minute=m, second=0, microsecond=0)
    return t if t >= after else t + timedelta(days=1)
