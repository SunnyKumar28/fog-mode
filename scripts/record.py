"""Record live delays for a few trains, for replay later.

Run it overnight on fog-prone trains:

    export RAILRADAR_API_KEY=rg_...          # your free key; never commit it
    python3 scripts/record.py 12004 12560 15004 --every 15 --max-requests 200

Each check costs one request per train (the free plan has 500 a month), and the
script stops at --max-requests. It saves only time, station and delay, one JSON
line per reading, to recordings/recorded-<date>.jsonl.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fogmode.feed import LiveFeed, parse_live  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
RECORDINGS = Path(__file__).resolve().parents[1] / "recordings"


def main() -> None:
    args = _args()
    key = os.environ.get("RAILRADAR_API_KEY")
    if not key:
        sys.exit("Set RAILRADAR_API_KEY first (free key from https://railradar.in/docs).")

    live = LiveFeed(key)
    RECORDINGS.mkdir(exist_ok=True)
    out = RECORDINGS / f"recorded-{datetime.now(IST):%Y%m%d}.jsonl"
    used = 0
    print(f"Recording {', '.join(args.trains)} every {args.every} min into {out.name}")

    while used + len(args.trains) <= args.max_requests:
        for train in args.trains:
            used += 1
            try:
                report = parse_live(live.train_live(train), leg=1)
            except Exception as err:  # keep recording the other trains
                print(f"{datetime.now(IST):%H:%M} {train}: failed ({err})")
                continue
            if report is None:
                print(f"{datetime.now(IST):%H:%M} {train}: no live data")
                continue
            line = {
                "train": train,
                "at": report.at.isoformat(),
                "delay": report.delay_min,
                "station": report.station,
            }
            with out.open("a") as f:
                f.write(json.dumps(line) + "\n")
            print(
                f"{datetime.now(IST):%H:%M} {train}: {report.delay_min:.0f} min late near {report.station}"
            )
        print(f"  requests used: {used}/{args.max_requests}")
        time.sleep(args.every * 60)

    print("Stopped: request limit reached.")


def _args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("trains", nargs="+", help="train numbers to record")
    p.add_argument("--every", type=int, default=15, help="minutes between checks (default 15)")
    p.add_argument(
        "--max-requests", type=int, default=200, help="stop after this many (default 200)"
    )
    return p.parse_args()


if __name__ == "__main__":
    main()
