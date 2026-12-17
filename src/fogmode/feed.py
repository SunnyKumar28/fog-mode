"""Train data for the engine.

Two feeds with the same method, `latest(train, leg, now) -> Report | None`:

- LiveFeed   asks the RailRadar API (https://railradar.in/docs).
- ReplayFeed plays back a recorded run, so a 6-hour trip can be shown in seconds.

RailRadar's terms allow showing its data but not redistributing it in bulk, so
recordings keep only what replay needs: time, station and delay.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from .models import Report, Trip

API_BASE = "https://api.railradar.in/v1"
log = logging.getLogger(__name__)


# --- reading RailRadar responses --------------------------------------------


def parse_live(payload: dict, leg: int) -> Report | None:
    """Turn a /trains/{number}/live response into a Report (None if no live data)."""
    data = payload.get("data") or {}
    if not data.get("isLive") or not data.get("lastUpdatedAt"):
        return None
    # Before a run starts RailRadar still says isLive, but with no tracking and
    # the previous run's timestamp. That is not a report.
    if data.get("status") == "not-started" or data.get("trackingMode") == "none":
        return None
    where = data.get("currentLocation") or {}
    delay = data.get("delayMinutes", where.get("delayMinutes"))
    if delay is None:
        return None
    return Report(
        leg=leg,
        at=datetime.fromisoformat(data["lastUpdatedAt"]),
        delay_min=float(delay),
        station=where.get("stationName", ""),
    )


def find_junctions(route1: list[dict], route2: list[dict]) -> list[str]:
    """Stations where train 1 stops and train 2 also stops: the possible changes.

    Leaves out where train 1 starts and where train 2 ends, since you cannot
    change trains there.
    """
    halts2 = [s["stationCode"] for s in route2 if s.get("isHalt", True)][:-1]
    halts1 = [s["stationCode"] for s in route1 if s.get("isHalt", True)][1:]
    return [code for code in halts1 if code in halts2]


# --- live -------------------------------------------------------------------


class LiveFeed:
    def __init__(self, api_key: str, timeout: float = 10):
        self.api_key = api_key
        self.timeout = timeout

    def latest(self, train: str, leg: int, now: datetime) -> Report | None:
        try:
            return parse_live(self.train_live(train), leg)
        except (urllib.error.URLError, TimeoutError, ValueError) as err:
            # No report means the engine treats the data as stale; it never guesses.
            log.warning("RailRadar live fetch failed for %s: %s", train, err)
            return None

    def train_live(self, train: str, date: str | None = None) -> dict:
        return self._get(
            f"/trains/{urllib.parse.quote(train)}/live", {"date": date} if date else {}
        )

    def _get(self, path: str, params: dict) -> dict:
        url = API_BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)


# --- replay -----------------------------------------------------------------


class ReplayFeed:
    """A recorded run. Shows only the reports that existed at `now`."""

    def __init__(self, recording: dict):
        self.label = recording["label"]
        self.simulated = recording.get("simulated", False)
        self.trip = trip_from_dict(recording["trip"])
        self.next_trains = recording.get("next_trains", [])
        self.reports = sorted(
            (
                Report(
                    leg=r["leg"],
                    at=datetime.fromisoformat(r["at"]),
                    delay_min=float(r["delay"]),
                    station=r.get("station", ""),
                )
                for r in recording["reports"]
            ),
            key=lambda r: r.at,
        )
        # Replay starts a little before the first report unless the recording says.
        first = self.reports[0].at if self.reports else self.trip.arr1
        self.start = datetime.fromisoformat(recording["start"]) if "start" in recording else first

    @classmethod
    def load(cls, path: str | Path) -> "ReplayFeed":
        return cls(json.loads(Path(path).read_text()))

    def latest(self, train: str, leg: int, now: datetime) -> Report | None:
        seen = [r for r in self.reports if r.leg == leg and r.at <= now]
        return seen[-1] if seen else None


def trip_from_dict(d: dict) -> Trip:
    return Trip(
        train1=d["train1"],
        train2=d["train2"],
        junction=d["junction"],
        arr1=datetime.fromisoformat(d["arr1"]),
        dep2=datetime.fromisoformat(d["dep2"]),
        transfer_min=float(d.get("transfer_min", 20)),
        junction_name=d.get("junction_name", ""),
        destination=d.get("destination", ""),
    )
