import json
import urllib.error
from datetime import datetime
from pathlib import Path

from fogmode import feed
from fogmode.feed import LiveFeed, ReplayFeed, find_junctions, parse_live

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "live_12919.json").read_text())


# --- parsing ----------------------------------------------------------------


def test_parse_live_reads_delay_station_and_report_time():
    report = parse_live(FIXTURE, leg=1)
    assert report.leg == 1
    assert report.delay_min == 4
    assert report.station == "Ujjain Jn"
    assert report.at == datetime.fromisoformat("2026-11-02T14:01:51+05:30")


def test_parse_live_returns_none_when_train_is_not_live():
    not_live = {"data": {**FIXTURE["data"], "isLive": False}}
    assert parse_live(not_live, leg=1) is None
    assert parse_live({"success": False}, leg=1) is None


def test_parse_live_ignores_a_run_that_has_not_started():
    # Real shape seen on 12560 before departure: isLive true, no tracking,
    # no top-level delay, and the previous day's timestamp.
    not_started = {
        "data": {
            "isLive": True,
            "status": "not-started",
            "trackingMode": "none",
            "lastUpdatedAt": "2026-12-16T20:08:17+05:30",
            "currentLocation": {"stationName": "New Delhi", "delayMinutes": 0},
        }
    }
    assert parse_live(not_started, leg=1) is None


def test_find_junctions_returns_shared_halts_in_order():
    route1 = [{"stationCode": c} for c in ["NDLS", "GZB", "ALJN", "CNB", "LKO"]]
    route2 = [{"stationCode": c} for c in ["CNB", "LKO", "GKP"]]
    assert find_junctions(route1, route2) == ["CNB", "LKO"]


def test_find_junctions_skips_non_halts_and_endpoints():
    route1 = [
        {"stationCode": "NDLS"},
        {"stationCode": "GZB", "isHalt": False},
        {"stationCode": "CNB"},
    ]
    route2 = [{"stationCode": "GZB"}, {"stationCode": "CNB"}, {"stationCode": "NDLS"}]
    # GZB: train 1 doesn't stop. NDLS: where train 1 starts and train 2 ends.
    assert find_junctions(route1, route2) == ["CNB"]


# --- live feed --------------------------------------------------------------


class _FakeResponse:
    def __init__(self, body: dict):
        self.body = json.dumps(body).encode()

    def read(self, *args):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_live_feed_sends_bearer_key_and_parses(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        return _FakeResponse(FIXTURE)

    monkeypatch.setattr(feed.urllib.request, "urlopen", fake_urlopen)
    report = LiveFeed("rg_test").latest("12919", leg=1, now=datetime.now())
    assert seen["url"] == "https://api.railradar.in/v1/trains/12919/live"
    assert seen["auth"] == "Bearer rg_test"
    assert report.delay_min == 4


def test_live_feed_failure_gives_no_report(monkeypatch):
    def fail(request, timeout):
        raise urllib.error.URLError("quota exceeded")

    monkeypatch.setattr(feed.urllib.request, "urlopen", fail)
    assert LiveFeed("rg_test").latest("12919", leg=1, now=datetime.now()) is None


# --- replay feed ------------------------------------------------------------

RECORDING = {
    "label": "test run",
    "simulated": True,
    "trip": {
        "train1": "12004",
        "train2": "15004",
        "junction": "CNB",
        "arr1": "2026-12-18T20:00:00+05:30",
        "dep2": "2026-12-18T21:00:00+05:30",
        "transfer_min": 26,
    },
    "reports": [
        {"leg": 1, "at": "2026-12-18T16:20:00+05:30", "delay": 20, "station": "Aligarh"},
        {"leg": 1, "at": "2026-12-18T16:00:00+05:30", "delay": 10, "station": "Khurja"},
        {"leg": 2, "at": "2026-12-18T19:00:00+05:30", "delay": 5, "station": "Kanpur"},
    ],
}


def test_replay_feed_only_shows_reports_up_to_now():
    replay = ReplayFeed(RECORDING)
    assert replay.latest("12004", 1, datetime.fromisoformat("2026-12-18T15:59:00+05:30")) is None
    assert (
        replay.latest("12004", 1, datetime.fromisoformat("2026-12-18T16:10:00+05:30")).delay_min
        == 10
    )
    assert (
        replay.latest("12004", 1, datetime.fromisoformat("2026-12-18T17:00:00+05:30")).delay_min
        == 20
    )
    assert (
        replay.latest("15004", 2, datetime.fromisoformat("2026-12-18T19:30:00+05:30")).delay_min
        == 5
    )


def test_replay_feed_loads_the_trip():
    replay = ReplayFeed(RECORDING)
    assert replay.trip.junction == "CNB"
    assert replay.trip.transfer_min == 26
    assert replay.simulated is True
