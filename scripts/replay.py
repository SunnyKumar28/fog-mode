"""Play a recorded trip through the real engine, fast.

    python3 scripts/replay.py src/fogmode/recordings/simulated-delhi-kanpur-gorakhpur.json
    python3 scripts/replay.py <recording> --speed 240     # 6 hours in 90 seconds
    python3 scripts/replay.py <recording> --instant       # no waiting

Prints the trip card at every check and every email the trip would send.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fogmode.feed import ReplayFeed  # noqa: E402
from fogmode.messages import alert_email, card_line  # noqa: E402
from fogmode.tracker import replay  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("recording", help="path to a recording .json")
    p.add_argument("--speed", type=float, default=240, help="clock speed-up (default 240x)")
    p.add_argument("--instant", action="store_true", help="don't wait between checks")
    args = p.parse_args()

    feed = ReplayFeed.load(args.recording)
    banner = (
        f"REPLAY of a recorded run · {feed.label}" if feed.label else "REPLAY of a recorded run"
    )
    print(f"=== {banner} ===")
    trip = feed.trip
    print(f"Train {trip.train1} -> {trip.junction_name or trip.junction} -> train {trip.train2}\n")

    emails = 0
    for now, result, reports in replay(feed):
        latest = next((r for r in reversed(reports) if r.leg == 1), None)
        print(f"{now:%H:%M}  {card_line(feed.trip, result, latest)}")
        if result.email:
            emails += 1
            subject, body = alert_email(
                feed.trip, result, latest, now, feed.next_trains, feed.label
            )
            print(_boxed(subject, body))
        if not args.instant:
            time.sleep(result.next_check_min * 60 / args.speed)

    print(f"\nTrip finished. Emails sent: {emails}.")


def _boxed(subject: str, body: str) -> str:
    lines = [f"EMAIL: {subject}", ""] + body.splitlines()
    return "\n".join(
        ["    +" + "-" * 70] + [f"    | {line}" for line in lines] + ["    +" + "-" * 70]
    )


if __name__ == "__main__":
    main()
