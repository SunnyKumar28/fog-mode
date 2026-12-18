"""An in-memory stand-in for AWS, with the same methods as cloud.AwsCloud."""

import json
from pathlib import Path

from fogmode.store import dump, load

TIMETABLES = json.loads(
    (Path(__file__).parent / "fixtures/timetables_12556_19725.json").read_text()
)


class FakeCloud:
    """Keeps trips as saved JSON text, so every call also tests save/load."""

    def __init__(self):
        self.saved, self.emails, self.schedules = {}, [], []
        self.subscriptions, self.confirmed = {}, set()
        self.timetable_calls = 0
        self.arns = {}

    def load(self, trip_id):
        return load(self.saved[trip_id]) if trip_id in self.saved else None

    def save(self, rec):
        self.saved[rec.trip_id] = dump(rec)

    def send(self, trip_id, subject, body):
        self.emails.append((trip_id, subject, body))

    def schedule(self, trip_id, when, check_no):
        self.schedules.append(when)

    def status_url(self, trip_id):
        return f"https://fog.test/#t={trip_id}"

    def api_key(self):
        raise AssertionError("tests must not call the live API")

    def active_live_trips(self):
        return sum(1 for text in self.saved.values() if not json.loads(text)["replay"])

    def timetable(self, train):
        self.timetable_calls += 1
        if train not in TIMETABLES:
            from fogmode.setup import SetupError

            raise SetupError(f"We couldn't find train {train}.")
        return TIMETABLES[train]

    def subscribe(self, trip_id, email):
        # Like SNS: one subscription per address, and its ID doesn't contain the address.
        arn = self.arns.setdefault(email, f"arn:sub:{len(self.arns) + 1}")
        self.subscriptions.setdefault(arn, []).append(trip_id)
        return arn

    def email_confirmed(self, arn):
        return arn in self.confirmed
