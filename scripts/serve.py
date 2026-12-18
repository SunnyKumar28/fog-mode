"""Run the web page and API on your laptop, with AWS replaced by memory.

    python3 scripts/serve.py            # then open http://localhost:8000
    python3 scripts/serve.py --live     # look up real timetables (uses RailRadar requests)

Emails are printed here instead of sent, and every email counts as confirmed.
Scheduled checks run on a background thread, so the replay demo plays for real.
"""

import argparse
import json
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fogmode import api  # noqa: E402
from fogmode.cloud import LIVE_SLOTS, check_trip  # noqa: E402
from fogmode.config import load_env_file  # noqa: E402
from fogmode.feed import LiveFeed  # noqa: E402
from fogmode.setup import SetupError  # noqa: E402
from fogmode.store import dump, load  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/timetables_12556_19725.json"


class LocalCloud:
    """Same methods as cloud.AwsCloud, kept in memory."""

    def __init__(self, live: bool):
        self.saved, self.due, self.lock = {}, [], threading.Lock()
        self.timetables = json.loads(FIXTURE.read_text())
        self.live = live

    def load(self, trip_id):
        return load(self.saved[trip_id]) if trip_id in self.saved else None

    def save(self, rec):
        self.saved[rec.trip_id] = dump(rec)

    def send(self, subscription, subject, body):
        print(f"\n=== EMAIL to {subscription}: {subject}\n{body}\n===\n", flush=True)

    def schedule(self, trip_id, when, check_no):
        with self.lock:
            self.due.append((when, trip_id))

    def status_url(self, trip_id):
        return f"http://localhost:8000/#t={trip_id}"

    def api_key(self):
        load_env_file(ROOT / ".env")
        import os

        return os.environ["RAILRADAR_API_KEY"]

    def live_feed(self):
        return LiveFeed(self.api_key())

    def reserve_slot(self, trip_id):
        live = [t for t in self.saved.values() if not json.loads(t)["replay"]]
        return sum(1 for t in live if not json.loads(t)["done"]) < LIVE_SLOTS

    def release_slot(self, trip_id):
        pass

    def allow(self, key, limit, window):
        return True  # no rate limits on your own laptop

    def finish(self, rec):
        print(f"trip {rec.trip_id} finished", flush=True)

    def timetable(self, train):
        if train not in self.timetables:
            if not self.live:
                raise SetupError(f"Offline mode knows only 12556 and 19725, not {train}.")
            self.timetables[train] = LiveFeed(self.api_key())._get(f"/trains/{train}", {})
        return self.timetables[train]

    def between(self, frm, to):
        if self.live:
            return LiveFeed(self.api_key())._get(f"/trains/between/{frm}/{to}", {})
        return json.loads((ROOT / "tests/fixtures/between_CNB_GKP.json").read_text())

    def subscribe(self, trip_id, email):
        return f"local:{trip_id}"

    def email_confirmed(self, arn):
        return True

    def run_due_checks(self):
        while True:
            now = datetime.now(UTC)
            with self.lock:
                ready = [d for d in self.due if d[0] <= now]
                self.due = [d for d in self.due if d[0] > now]
            for _, trip_id in ready:
                result = check_trip(trip_id, self, now)
                if result:
                    print(f"check {trip_id}: {result.state}", flush=True)
            time.sleep(2)


def make_handler(cloud):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, method, body=""):
            url = urlsplit(self.path)
            query = dict(parse_qsl(url.query))
            r = api.route(method, url.path, query, body, cloud, datetime.now(UTC))
            payload = r["body"].encode()
            self.send_response(r["statusCode"])
            self.send_header("content-type", r["headers"]["content-type"])
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._send("GET")

        def do_POST(self):
            length = int(self.headers.get("content-length") or 0)
            self._send("POST", self.rfile.read(length).decode())

        def log_message(self, *args):
            pass

    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--live", action="store_true", help="fetch unknown timetables from RailRadar")
    args = p.parse_args()
    cloud = LocalCloud(args.live)
    threading.Thread(target=cloud.run_due_checks, daemon=True).start()
    print(f"Fog Mode on http://localhost:{args.port}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(cloud)).serve_forever()


if __name__ == "__main__":
    main()
