"""The scheduled check, as it runs in AWS Lambda.

EventBridge Scheduler invokes `check_handler` with {"trip_id": ...}. One check:
load the trip from DynamoDB, run the same `run_check` that replay uses, email
through SNS if the state calls for it, book the next check, save.

`check_trip` takes a `cloud` object, so tests run it with an in-memory fake
and only `AwsCloud` touches AWS.
"""

import hashlib
import http.client
import json
import logging
import os
import urllib.error
from datetime import UTC, datetime, timedelta

from . import push
from .engine import train1_so_far
from .feed import LiveFeed, ReplayFeed
from .messages import alert_email
from .models import ON_TRACK, Assessment
from .setup import SetupError
from .store import TripRecord, dump, load
from .tracker import run_check

log = logging.getLogger(__name__)

MAX_CHECKS = 150  # about a day of checks; a stuck trip stops by itself
MIN_WAIT = timedelta(minutes=1)  # Scheduler works in whole minutes
RETRY_AFTER_ERROR = timedelta(minutes=5)
CONFIRM_WINDOW = timedelta(hours=1)  # an email never confirmed ends the trip
WAKE_BEFORE_BOARDING = timedelta(minutes=30)  # nothing to watch before that
LIVE_SLOTS = 3  # live trips at once: the free RailRadar plan allows 500 calls a month
CACHE = timedelta(days=7)  # how long a fetched timetable is reused
CACHE_MISSING = timedelta(days=1)  # and a "no such train" answer
UNAVAILABLE = "Train data is unavailable right now. Try again in a few minutes."


def check_trip(trip_id: str, cloud, real_now: datetime) -> Assessment | None:
    """Run one check of a saved trip. Returns None if nothing was assessed."""
    rec = cloud.load(trip_id)
    if rec is None or rec.done:
        return None
    rec.wakes += 1  # names the next schedule, so a retried invocation books it only once
    result = None
    if rec.replay is not None and rec.due and real_now > rec.due:
        # Scheduler fires up to a minute late. At replay speed that is 20 minutes of
        # train time, enough to age every report out; so the clock waits instead.
        rec.started += real_now - rec.due

    if not rec.confirmed and not cloud.email_confirmed(rec.subscription):
        # Nobody can hear us yet: spend no train data, and hold the replay clock.
        rec.done = real_now - (rec.created or real_now) > CONFIRM_WINDOW
        if rec.replay is not None:
            rec.started = real_now
        wake = real_now + MIN_WAIT
    elif rec.replay is None and rec.trip.dep1 and real_now < rec.trip.dep1 - WAKE_BEFORE_BOARDING:
        rec.confirmed = True
        wake = rec.trip.dep1 - WAKE_BEFORE_BOARDING
    else:
        rec.confirmed = True
        try:
            result = _check(rec, cloud, real_now)
            wake = real_now + max(timedelta(minutes=result.next_check_min / rec.speed), MIN_WAIT)
        except Exception:
            # Keep the chain alive: a lost check is better than a trip that goes silent.
            log.exception("check failed for trip %s", trip_id)
            rec.done = rec.checks >= MAX_CHECKS
            wake = real_now + max(RETRY_AFTER_ERROR / rec.speed, MIN_WAIT)

    if rec.done:
        cloud.finish(rec)
    else:
        cloud.schedule(trip_id, wake, rec.wakes)
        rec.due = wake
    cloud.save(rec)
    return result


def _check(rec: TripRecord, cloud, real_now: datetime) -> Assessment:
    rec.checks += 1
    feed, now = _feed_and_clock(rec, real_now, cloud)
    state_before = rec.trip.state
    result = run_check(rec.trip, rec.reports, feed, now)
    rec.done = result.done or rec.checks >= MAX_CHECKS
    rec.last, rec.last_checked = result, real_now

    if result.email:
        latest = train1_so_far(rec.trip, rec.reports, now)[0]
        subject, body = alert_email(
            rec.trip,
            result,
            latest[-1] if latest else None,
            now,
            rec.next_trains,
            rec.label or getattr(feed, "label", ""),
            status_url=cloud.status_url(rec.trip_id),
        )
        try:
            cloud.send(rec.subscription, subject, body)
        except Exception:
            # Not sent: forget it, so the next check decides again.
            rec.trip.emails_sent.pop()
            rec.trip.state = state_before
            raise
        buzz(cloud, rec.trip_id, subject, body.split("\n", 1)[0], urgent=result.email != ON_TRACK)
    return result


def buzz(cloud, trip_id: str, title: str, text: str, urgent: bool = True) -> int:
    """Ring every device that asked for notifications; returns how many got it.

    Best effort: the email already went out, so a failed push never undoes it.
    """
    message = {"title": title, "body": text, "url": cloud.status_url(trip_id), "tag": trip_id}
    message["urgent"] = urgent
    sent = 0
    for sub in cloud.pushes(trip_id):
        try:
            cloud.notify(sub, message, urgent)
            sent += 1
        except push.Gone:
            cloud.drop_push(trip_id, sub["endpoint"])
        except Exception:
            log.exception("push failed for trip %s", trip_id)
    return sent


def _feed_and_clock(rec: TripRecord, real_now: datetime, cloud):
    """Live: real data, real time. Replay: the recording, on a sped-up clock."""
    if rec.replay is None:
        return cloud.live_feed(), real_now
    feed = ReplayFeed(rec.replay)
    return feed, feed.start + (real_now - rec.started) * rec.speed


def email_key(email: str) -> str:
    """Rate limits count per address without storing the address."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:24]


# --- AWS --------------------------------------------------------------------


def check_handler(event, context):
    logging.getLogger().setLevel(logging.INFO)
    cloud = AwsCloud(check_arn=context.invoked_function_arn)
    result = check_trip(event["trip_id"], cloud, datetime.now(UTC))
    return {"trip_id": event["trip_id"], "state": result.state if result else None}


class AwsCloud:
    """DynamoDB for trips, SNS for email, Scheduler for the next check.

    Each trip gets its own SNS topic with one email subscription, deleted when
    the trip ends. No shared topic means no filter policies, which take up to
    15 minutes to apply, and no way for one trip to affect another's email.
    """

    def __init__(self, check_arn: str | None = None):
        import boto3  # in the Lambda runtime; not needed for local tests

        self.table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
        self.failed = self.table.meta.client.exceptions.ConditionalCheckFailedException
        self.sns = boto3.client("sns")
        self.scheduler = boto3.client("scheduler")
        self.ssm = boto3.client("ssm")
        self.check_arn = check_arn or os.environ["CHECK_FUNCTION_ARN"]
        self._api_key = None
        self._vapid = None

    # trips

    def load(self, trip_id: str) -> TripRecord | None:
        item = self.table.get_item(Key={"trip_id": trip_id}).get("Item")
        return load(item["data"]) if item else None

    def save(self, rec: TripRecord) -> None:
        self.table.put_item(Item={"trip_id": rec.trip_id, "data": dump(rec)})

    def finish(self, rec: TripRecord) -> None:
        """The trip is over: remove its email topic, its devices and its live slot."""
        try:
            self.table.delete_item(Key={"trip_id": f"push#{rec.trip_id}"})
            if rec.subscription:
                self.sns.delete_topic(TopicArn=_topic(rec.subscription))
            if rec.replay is None:
                self.release_slot(rec.trip_id)
        except Exception:
            log.exception("cleanup failed for trip %s", rec.trip_id)

    # limits

    def reserve_slot(self, trip_id: str) -> bool:
        """Take one of the LIVE_SLOTS, atomically. A slot whose trip is over is free."""
        now = datetime.now(UTC)
        for i in range(LIVE_SLOTS):
            key = {"trip_id": f"slot#{i}"}
            item = self.table.get_item(Key=key).get("Item")
            if item is None:
                cond = {"ConditionExpression": "attribute_not_exists(trip_id)"}
            else:
                holder = self.load(item["holder"])
                being_set_up = now - datetime.fromisoformat(item["at"]) < timedelta(minutes=10)
                if (holder is not None and not holder.done) or (holder is None and being_set_up):
                    continue
                cond = {
                    "ConditionExpression": "holder = :old",
                    "ExpressionAttributeValues": {":old": item["holder"]},
                }
            try:
                self.table.put_item(Item={**key, "holder": trip_id, "at": now.isoformat()}, **cond)
                return True
            except self.failed:
                continue  # someone else took it first
        return False

    def release_slot(self, trip_id: str) -> None:
        for i in range(LIVE_SLOTS):
            try:
                self.table.delete_item(
                    Key={"trip_id": f"slot#{i}"},
                    ConditionExpression="holder = :t",
                    ExpressionAttributeValues={":t": trip_id},
                )
            except self.failed:
                pass

    def allow(self, key: str, limit: int, window: timedelta) -> bool:
        """Count one use of `key` in the current window; False once `limit` is reached."""
        now = datetime.now(UTC).timestamp()
        bucket = int(now // window.total_seconds())
        try:
            self.table.update_item(
                Key={"trip_id": f"limit#{key}#{bucket}"},
                UpdateExpression="ADD n :one SET expires = :exp",
                ConditionExpression="attribute_not_exists(n) OR n < :limit",
                ExpressionAttributeValues={
                    ":one": 1,
                    ":limit": limit,
                    ":exp": int(now + 2 * window.total_seconds()),
                },
            )
            return True
        except self.failed:
            return False

    # train data

    def live_feed(self) -> LiveFeed:
        budget = int(os.environ.get("RAILRADAR_BUDGET", "200"))
        return LiveFeed(
            self.api_key(), budget=lambda: self.allow("railradar", budget, timedelta(days=30))
        )

    def timetable(self, train: str) -> dict:
        """A train's timetable, cached for a week: each RailRadar call counts."""
        key = f"timetable#{train}"
        item = self.table.get_item(Key={"trip_id": key}).get("Item")
        if item:
            age = datetime.now(UTC) - datetime.fromisoformat(item["fetched"])
            if item.get("missing") and age < CACHE_MISSING:
                raise SetupError(f"We couldn't find train {train}.")
            if not item.get("missing") and age < CACHE:
                return json.loads(item["data"])
        fetched = datetime.now(UTC).isoformat()
        try:
            tt = self.live_feed()._get(f"/trains/{train}", {})
        except urllib.error.HTTPError as err:
            if err.code in (400, 404):
                self.table.put_item(Item={"trip_id": key, "missing": True, "fetched": fetched})
                raise SetupError(f"We couldn't find train {train}.") from err
            log.warning("RailRadar timetable %s failed: %s", train, err)
            raise SetupError(UNAVAILABLE) from err
        except (OSError, http.client.HTTPException, ValueError) as err:
            log.warning("RailRadar timetable %s failed: %s", train, err)
            raise SetupError(UNAVAILABLE) from err
        self.table.put_item(Item={"trip_id": key, "data": json.dumps(tt), "fetched": fetched})
        return tt

    def between(self, frm: str, to: str) -> dict:
        """Trains from one station to another, cached for a week."""
        key = f"between#{frm}#{to}"
        item = self.table.get_item(Key={"trip_id": key}).get("Item")
        if item and datetime.now(UTC) - datetime.fromisoformat(item["fetched"]) < CACHE:
            return json.loads(item["data"])
        try:
            data = self.live_feed()._get(f"/trains/between/{frm}/{to}", {})
        except (OSError, http.client.HTTPException, ValueError) as err:
            log.warning("RailRadar between %s %s failed: %s", frm, to, err)
            raise SetupError(UNAVAILABLE) from err
        fetched = datetime.now(UTC).isoformat()
        self.table.put_item(Item={"trip_id": key, "data": json.dumps(data), "fetched": fetched})
        return data

    def api_key(self) -> str:
        if self._api_key is None:
            param = self.ssm.get_parameter(Name=os.environ["API_KEY_PARAM"], WithDecryption=True)
            self._api_key = param["Parameter"]["Value"]
        return self._api_key

    # email

    def subscribe(self, trip_id: str, email: str) -> str:
        """A new topic for this trip, with the email subscribed; returns the subscription ARN."""
        topic = self.sns.create_topic(
            Name=f"{os.environ['TOPIC_PREFIX']}-{trip_id}",
            Attributes={"DisplayName": "Fog Mode"},
        )["TopicArn"]
        try:
            return self.sns.subscribe(
                TopicArn=topic, Protocol="email", Endpoint=email, ReturnSubscriptionArn=True
            )["SubscriptionArn"]
        except Exception:
            self.sns.delete_topic(TopicArn=topic)
            raise

    def email_confirmed(self, arn: str) -> bool:
        try:
            attrs = self.sns.get_subscription_attributes(SubscriptionArn=arn)["Attributes"]
        except (
            self.sns.exceptions.NotFoundException,
            self.sns.exceptions.InvalidParameterException,
        ):
            return False
        return attrs.get("PendingConfirmation") == "false"

    def send(self, subscription: str, subject: str, body: str) -> None:
        self.sns.publish(TopicArn=_topic(subscription), Subject=_subject(subject), Message=body)

    # push notifications

    def vapid_key(self) -> str:
        """The server's push signing key, made on first use and kept in the table."""
        if self._vapid is None:
            item = self.table.get_item(Key={"trip_id": "config#vapid"}).get("Item")
            if item is None:
                try:
                    self.table.put_item(
                        Item={"trip_id": "config#vapid", "pem": push.new_private_key()},
                        ConditionExpression="attribute_not_exists(trip_id)",
                    )
                except self.failed:
                    pass  # another request made it first: use theirs
                item = self.table.get_item(Key={"trip_id": "config#vapid"}, ConsistentRead=True)
                item = item["Item"]
            self._vapid = item["pem"]
        return self._vapid

    def pushes(self, trip_id: str) -> list[dict]:
        item = self.table.get_item(Key={"trip_id": f"push#{trip_id}"}).get("Item")
        return json.loads(item["subs"]) if item else []

    def save_pushes(self, trip_id: str, subs: list[dict]) -> None:
        # Kept apart from the trip record, so a running check can't overwrite it.
        expires = int((datetime.now(UTC) + timedelta(days=4)).timestamp())
        self.table.put_item(
            Item={"trip_id": f"push#{trip_id}", "subs": json.dumps(subs), "expires": expires}
        )

    def drop_push(self, trip_id: str, endpoint: str) -> None:
        subs = self.pushes(trip_id)
        self.save_pushes(trip_id, [s for s in subs if s["endpoint"] != endpoint])

    def notify(self, sub: dict, message: dict, urgent: bool = True) -> None:
        site = os.environ.get("SITE_URL") or "mailto:fog-mode@example.com"
        push.send(sub, message, self.vapid_key(), subject=site, urgent=urgent)

    # schedule

    def schedule(self, trip_id: str, when: datetime, check_no: int) -> None:
        try:
            self.scheduler.create_schedule(
                Name=f"fog-{trip_id}-{check_no}",
                ScheduleExpression=f"at({when.astimezone(UTC):%Y-%m-%dT%H:%M:%S})",
                ScheduleExpressionTimezone="UTC",
                FlexibleTimeWindow={"Mode": "OFF"},
                ActionAfterCompletion="DELETE",
                Target={
                    "Arn": self.check_arn,
                    "RoleArn": os.environ["SCHEDULER_ROLE_ARN"],
                    "Input": json.dumps({"trip_id": trip_id}),
                },
            )
        except self.scheduler.exceptions.ConflictException:
            pass  # already booked by an earlier attempt of this same check

    def status_url(self, trip_id: str) -> str:
        return f"{os.environ.get('SITE_URL', '')}#t={trip_id}"


def _topic(subscription_arn: str) -> str:
    """arn:aws:sns:region:account:topic:subscription-id -> the topic's ARN."""
    return subscription_arn.rsplit(":", 1)[0]


def _subject(subject: str) -> str:
    """SNS subjects must be ASCII, one line and under 100 characters."""
    return " ".join(subject.encode("ascii", "ignore").decode().split())[:99] or "Fog Mode"
