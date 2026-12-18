"""Turn what a traveller knows into a trip.

They know their two train numbers, where they board, the date on the ticket
and where they change. Everything else comes from the two timetables: arrival
and departure times, which day's run of each train, the gap, the destination.

Timetables are RailRadar's /trains/{number} responses. Pure functions, no network.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .engine import transfer_minutes
from .models import Trip

IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VERY_LARGE = {"NDLS", "HWH", "SDAH", "CSMT", "MAS", "SBC", "PNBE", "LTT", "BCT", "ADI"}


class SetupError(ValueError):
    """A plain-language reason the two trains don't make a trip."""


@dataclass
class Stop:
    code: str
    name: str
    arrival: str | None  # "HH:MM"
    arrival_day: int | None  # 1 = the day the train starts
    departure: str | None
    departure_day: int | None


def stops(timetable: dict) -> list[Stop]:
    data = timetable.get("data", timetable)
    return [
        Stop(
            code=s["station"]["code"],
            name=s["station"]["name"],
            arrival=s.get("arrival"),
            arrival_day=s.get("arrivalDay"),
            departure=s.get("departure"),
            departure_day=s.get("departureDay"),
        )
        for s in data["route"]
        if s.get("isHalt", True)
    ]


def names_after(timetable: dict, code: str) -> list[str]:
    """Every station name on the route after `code`, halts or not (GPS reports both)."""
    route = timetable.get("data", timetable)["route"]
    codes = [s["station"]["code"] for s in route]
    return [s["station"]["name"] for s in route[codes.index(code) + 1 :]]


def boarding_options(tt1: dict) -> list[Stop]:
    """Where you can get on train 1: every halt but the last."""
    return [s for s in stops(tt1) if s.departure]


def change_options(tt1: dict, tt2: dict, board: str) -> list[Stop]:
    """Stations after `board` where train 1 stops and train 2 departs from."""
    route1 = stops(tt1)
    codes1 = [s.code for s in route1]
    if board not in codes1:
        raise SetupError(f"Train {_number(tt1)} does not stop at {board}.")
    after = route1[codes1.index(board) + 1 :]
    departs2 = {s.code for s in stops(tt2) if s.departure}
    return [s for s in after if s.arrival and s.code in departs2]


@dataclass
class Plan:
    trip: Trip
    summary: str  # one sentence to echo back, so the traveller can check it


def plan_trip(
    tt1: dict, tt2: dict, board: str, ticket_date: date, change: str, pace: str = "light"
) -> Plan:
    """Build the trip: which run of each train, and every time we need."""
    route1 = {s.code: s for s in stops(tt1)}
    if change not in {s.code for s in change_options(tt1, tt2, board)}:
        raise SetupError(f"You can't change from {_number(tt1)} to {_number(tt2)} at {change}.")
    b, j1 = route1[board], route1[change]
    j2 = {s.code: s for s in stops(tt2)}[change]

    # Train 1: the ticket date is the day you board, not always the day it starts.
    start1 = ticket_date - timedelta(days=b.departure_day - 1)
    run_days1 = tt1.get("data", tt1)["train"].get("runDays") or DAYS
    if DAYS[start1.weekday()] not in run_days1:
        raise SetupError(
            f"Train {_number(tt1)} doesn't leave {b.name} on {ticket_date:%a %d %b}. "
            "Check the date on your ticket."
        )
    boards = _at(start1, b.departure_day, b.departure)
    arr1 = _at(start1, j1.arrival_day, j1.arrival)

    # Train 2: the first run that leaves the junction after train 1 is due.
    start2, dep2 = _first_run_after(tt2, j2, arr1)

    data2 = tt2.get("data", tt2)["train"]
    size = "very_large" if change in VERY_LARGE else "big"
    trip = Trip(
        train1=_number(tt1),
        train2=_number(tt2),
        junction=change,
        junction_name=j1.name,
        destination=data2["destination"]["name"],
        arr1=arr1,
        dep2=dep2,
        transfer_min=transfer_minutes(size, pace),
        run1=start1.isoformat(),
        run2=start2.isoformat(),
        dep1=boards,
        after1=names_after(tt1, change),
    )
    gap = int((dep2 - arr1).total_seconds() // 60)
    summary = (
        f"{trip.train1} {_name(tt1)}: board at {b.name} {boards:%H:%M %a %d %b}, "
        f"due at {j1.name} {arr1:%H:%M %a}. Then {trip.train2} {_name(tt2)} "
        f"leaves {j1.name} {dep2:%H:%M %a} for {trip.destination}: "
        f"{gap // 60} h {gap % 60} min to change."
    )
    return Plan(trip, summary)


def _first_run_after(tt2: dict, j2: Stop, arr1: datetime) -> tuple[date, datetime]:
    run_days = tt2.get("data", tt2)["train"].get("runDays") or DAYS
    first = arr1.date() - timedelta(days=j2.departure_day)  # a day early, to be safe
    for k in range(10):
        start = first + timedelta(days=k)
        dep = _at(start, j2.departure_day, j2.departure)
        if dep >= arr1 and DAYS[start.weekday()] in run_days:
            return start, dep
    raise SetupError(f"Train {_number(tt2)} doesn't run in the week after your first train.")


def _at(start: date, day: int, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(start + timedelta(days=day - 1), time(h, m), tzinfo=IST)


def _number(tt: dict) -> str:
    return tt.get("data", tt)["train"]["number"]


def _name(tt: dict) -> str:
    return tt.get("data", tt)["train"]["name"]


def later_trains(between: dict, trip: Trip, keep: int = 5) -> list[dict]:
    """The next trains from the junction to train 2's destination after train 2,
    on days they actually run. From RailRadar's /trains/between/{from}/{to}."""
    found = []
    for t in between.get("data", between).get("trains", []):
        number, frm = t["train"]["number"], t["from"]
        if number == trip.train2 or not frm.get("departure"):
            continue
        run_days = t["train"].get("runDays") or DAYS
        day = frm.get("day") or 1
        for k in range(2):  # the departure on train 2's day, or the day after
            leaves = datetime.combine(trip.dep2.date() + timedelta(days=k), time(0), tzinfo=IST)
            h, m = map(int, frm["departure"].split(":"))
            leaves = leaves.replace(hour=h, minute=m)
            start = leaves.date() - timedelta(days=day - 1)
            if leaves > trip.dep2 and DAYS[start.weekday()] in run_days:
                found.append((leaves, f"{number} {t['train']['name']}"))
                break
    found.sort()
    return [{"departs": f"{leaves:%H:%M}", "name": name} for leaves, name in found[:keep]]
