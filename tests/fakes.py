"""An in-memory stand-in for AWS, with the same methods as cloud.AwsCloud."""

import json
from pathlib import Path

from fogmode import push
from fogmode.cloud import LIVE_SLOTS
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
        self.trip_of, self.finished, self.slots = {}, [], set()
        self.limits = {}  # key -> uses; a test can lower `limit_override`
        self.schedule_names = []
        self.devices = {}  # trip_id -> push subscriptions
        self.notified = []  # (endpoint, message) for every push "delivered"
        self.gone = set()  # endpoints whose browser has unsubscribed
        self.unreachable = set()  # endpoints that fail for another reason
        self._vapid = None

    # push notifications

    def vapid_key(self):
        if self._vapid is None:
            self._vapid = push.new_private_key()
        return self._vapid

    def pushes(self, trip_id):
        return list(self.devices.get(trip_id, []))

    def save_pushes(self, trip_id, subs):
        self.devices[trip_id] = list(subs)

    def drop_push(self, trip_id, endpoint):
        self.save_pushes(trip_id, [s for s in self.pushes(trip_id) if s["endpoint"] != endpoint])

    def notify(self, sub, message, urgent=True):
        if sub["endpoint"] in self.gone:
            raise push.Gone(sub["endpoint"])
        if sub["endpoint"] in self.unreachable:
            raise OSError("push service down")
        self.notified.append((sub["endpoint"], message))

    def load(self, trip_id):
        return load(self.saved[trip_id]) if trip_id in self.saved else None

    def save(self, rec):
        self.saved[rec.trip_id] = dump(rec)

    def send(self, subscription, subject, body):
        self.emails.append((self.trip_of[subscription], subject, body))

    def schedule(self, trip_id, when, check_no):
        self.schedules.append(when)
        self.schedule_names.append(f"fog-{trip_id}-{check_no}")

    def status_url(self, trip_id):
        return f"https://fog.test/#t={trip_id}"

    def api_key(self):
        raise AssertionError("tests must not call the live API")

    def live_feed(self):
        raise AssertionError("tests must not call the live API")

    def reserve_slot(self, trip_id):
        if len(self.slots) >= LIVE_SLOTS:
            return False
        self.slots.add(trip_id)
        return True

    def release_slot(self, trip_id):
        self.slots.discard(trip_id)

    def allow(self, key, limit, window):
        self.limits[key] = self.limits.get(key, 0) + 1
        return self.limits[key] <= limit

    def finish(self, rec):
        self.finished.append(rec.trip_id)
        self.release_slot(rec.trip_id)

    def timetable(self, train):
        self.timetable_calls += 1
        if train not in TIMETABLES:
            from fogmode.setup import SetupError

            raise SetupError(f"We couldn't find train {train}.")
        return TIMETABLES[train]

    def between(self, frm, to):
        return json.loads((Path(__file__).parent / "fixtures/between_CNB_GKP.json").read_text())

    def subscribe(self, trip_id, email):
        # Like AwsCloud: a topic per trip, and the ARN doesn't contain the address.
        arn = f"arn:aws:sns:ap-south-1:1:fog-mode-{trip_id}:{len(self.trip_of) + 1}"
        self.trip_of[arn] = trip_id
        return arn

    def confirm_all(self):
        self.confirmed |= set(self.trip_of)

    def email_confirmed(self, arn):
        return arn in self.confirmed
