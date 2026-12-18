"""One check of a trip: fetch, decide, remember.

The AWS poller and the local replay both call `run_check`, so what you see in
replay is exactly what runs in the cloud.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta

from .engine import TRAIN2_WINDOW_MIN, assess, train1_so_far
from .feed import ReplayFeed
from .models import Assessment, Report, Trip


def run_check(trip: Trip, reports: list[Report], feed, now: datetime) -> Assessment:
    """Fetch the latest reports, assess the trip and update its state.

    `reports` is the trip's history; new readings are appended to it.
    `feed` is a LiveFeed or a ReplayFeed.
    """
    fetched = []
    if not train1_so_far(trip, reports, now)[1]:  # once it is at the junction, stop asking
        fetched.append(feed.latest(trip.train1, 1, now, trip.run1))
    if trip.dep2 - now <= timedelta(minutes=TRAIN2_WINDOW_MIN):
        fetched.append(feed.latest(trip.train2, 2, now, trip.run2))

    known = {(r.leg, r.at) for r in reports}
    for report in fetched:
        if report and (report.leg, report.at) not in known:
            reports.append(report)

    result = assess(trip, reports, now)
    trip.state = result.state
    if result.email:
        trip.emails_sent.append(result.email)
    return result


def replay(feed: ReplayFeed) -> Iterator[tuple[datetime, Assessment, list[Report]]]:
    """Run a recorded trip check by check, on the engine's own schedule."""
    trip, reports, now = feed.trip, [], feed.start
    while True:
        result = run_check(trip, reports, feed, now)
        yield now, result, reports
        if result.done:
            return
        now += timedelta(minutes=result.next_check_min)
