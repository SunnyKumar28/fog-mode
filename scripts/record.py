"""Record live delays for a few trains, for replay later.

On your laptop (keeps going until --max-requests):

    python3 scripts/record.py 12556 12560 19725 --every 15 --max-requests 200

In the cloud (GitHub Actions calls this every 15 min, one pass per run):

    python3 scripts/record.py 12556 12560 19725 --once --until 2026-12-18T12:30+05:30

The free RailRadar key is read from RAILRADAR_API_KEY, or from the git-ignored
.env file at the repo root (RAILRADAR_API_KEY=rg_...). Never commit it.

Each pass costs one request per train (the free plan has 500 a month). Only
time, station and delay are saved, one JSON line per new reading.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fogmode.config import load_env_file  # noqa: E402
from fogmode.feed import LiveFeed, parse_live  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    args = _args()
    if args.until and datetime.now(IST) > args.until:
        print(f"Past --until {args.until:%d %b %H:%M} IST; not recording.")
        return

    load_env_file(ROOT / ".env")
    key = os.environ.get("RAILRADAR_API_KEY")
    if not key:
        sys.exit("Set RAILRADAR_API_KEY in .env first (free key from https://railradar.in/docs).")

    live = LiveFeed(key)
    out = args.out or ROOT / "recordings" / f"recorded-{datetime.now(IST):%Y%m%d}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)

    if args.once:
        record_once(live, args.trains, out)
        return

    used = 0
    print(f"Recording {', '.join(args.trains)} every {args.every} min into {out}")
    while used + len(args.trains) <= args.max_requests:
        record_once(live, args.trains, out)
        used += len(args.trains)
        print(f"  requests used: {used}/{args.max_requests}")
        time.sleep(args.every * 60)
    print("Stopped: request limit reached.")


def record_once(live: LiveFeed, trains: list[str], out: Path) -> None:
    """One request per train; append readings we have not saved before."""
    seen = _seen(out)
    for train in trains:
        stamp = f"{datetime.now(IST):%H:%M} {train}:"
        try:
            report = parse_live(live.train_live(train), leg=1)
        except Exception as err:  # keep recording the other trains
            print(stamp, f"failed ({err})")
            continue
        if report is None:
            print(stamp, "no live data (not started or not tracked)")
            continue
        if (train, report.at.isoformat()) in seen:
            print(stamp, "no new report since last check")
            continue
        line = {
            "train": train,
            "at": report.at.isoformat(),
            "delay": report.delay_min,
            "station": report.station,
        }
        with out.open("a") as f:
            f.write(json.dumps(line) + "\n")
        print(stamp, f"{report.delay_min:.0f} min late near {report.station}")


def _seen(out: Path) -> set[tuple[str, str]]:
    if not out.exists():
        return set()
    lines = (json.loads(s) for s in out.read_text().splitlines() if s.strip())
    return {(r["train"], r["at"]) for r in lines}


def _args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("trains", nargs="+", help="train numbers to record")
    p.add_argument("--once", action="store_true", help="one pass, then exit (for schedulers)")
    p.add_argument("--until", type=datetime.fromisoformat, help="do nothing after this time")
    p.add_argument("--out", type=Path, help="output .jsonl (default recordings/recorded-<date>)")
    p.add_argument("--every", type=int, default=15, help="minutes between checks (default 15)")
    p.add_argument("--max-requests", type=int, default=200, help="stop after this many")
    return p.parse_args()


if __name__ == "__main__":
    main()
