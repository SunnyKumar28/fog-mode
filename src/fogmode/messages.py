"""Words the user sees: the trip card line and the alert emails.

Every message explains itself in plain sentences: what happened, how sure we
are, how old the data is, and what to do.
"""

from datetime import datetime

from .models import AT_RISK, LIKELY_MISSED, ON_TRACK, WATCHING, Assessment, Report, Trip

STATE_LABEL = {
    ON_TRACK: "On track",
    WATCHING: "Watching",
    AT_RISK: "At risk",
    LIKELY_MISSED: "Likely missed",
}

FOOTER = (
    "Fog Mode is not affiliated with Indian Railways. Check NTES or call 139 before acting.\n"
    "Train data: RailRadar (crowdsourced, can be late or missing)."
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
) -> tuple[str, str]:
    """Subject and body for an email about `result.email`."""
    junction = trip.junction_name or trip.junction
    prefix = f"[{label}] " if label else ""

    if result.email == ON_TRACK:
        subject = f"{prefix}Back on track: your {junction} connection looks safe again"
        lead = f"Good news: your {junction} connection looks safe again."
    elif result.email == LIKELY_MISSED:
        subject = f"{prefix}You will likely miss train {trip.train2} at {junction}"
        lead = f"You will likely miss your connection at {junction}. Plan on a later train."
    else:
        subject = f"{prefix}Your {junction} connection is at risk"
        lead = f"Your {junction} connection is at risk."

    lines = [lead, ""]
    if latest:
        ago = (now - latest.at).total_seconds() / 60
        where = f" at {latest.station}" if latest.station else ""
        lines.append(
            f"Train {trip.train1} was {latest.delay_min:.0f} min late{where} {_ago(ago)}, "
            f"and we expect it about {result.delay1_min:.0f} min late at {junction}."
        )
    leaves = f"Train {trip.train2} leaves {junction} at {trip.dep2:%H:%M}"
    if result.delay2_min:
        lines.append(f"{leaves} and is running {result.delay2_min:.0f} min late.")
    elif result.check_train2:
        lines.append(f"{leaves} and is on time so far.")
    else:  # not fetched yet, so "on time" would be a guess
        lines.append(f"{leaves}. We start checking it 2 hours before it leaves.")
    lines.append(f"You need about {trip.transfer_min:.0f} min to change platforms.")
    lines.append(f"Margin: {result.margin_min:+.0f} min (±{result.range_min:.0f}).")

    if result.email != ON_TRACK and next_trains:
        home = f" to {trip.destination}" if trip.destination else ""
        options = ", ".join(_train_option(t) for t in next_trains[:3])
        lines += ["", f"Next trains{home}: {options}.", "Check your ticket rules before switching."]

    lines += ["", "We will write again only if this changes.", "", FOOTER]
    return subject, "\n".join(lines)


def _ago(minutes: float) -> str:
    return "just now" if minutes < 1 else f"{minutes:.0f} min ago"


def _train_option(t: dict) -> str:
    name = f" {t['name']}" if t.get("name") else ""
    if "delay" not in t:  # timetable only: no live status to report
        return f"{t['departs']}{name}"
    status = "on time" if not t["delay"] else f"running {t['delay']} min late"
    return f"{t['departs']}{name} ({status})"
