"""The scheduled check, as it runs in AWS Lambda.

EventBridge Scheduler invokes `check_handler` with {"trip_id": ...}. One check:
load the trip from DynamoDB, run the same `run_check` that replay uses, email
through SNS if the state calls for it, book the next check, save.

`check_trip` takes a `cloud` object, so tests run it with an in-memory fake
and only `AwsCloud` touches AWS.
"""

import json
import os
from datetime import UTC, datetime, timedelta

from .feed import LiveFeed, ReplayFeed
from .messages import alert_email
from .models import Assessment
from .store import TripRecord, dump, load
from .tracker import run_check

MAX_CHECKS = 150  # about a day of checks; a stuck trip stops by itself
MIN_WAIT = timedelta(minutes=1)  # Scheduler works in whole minutes


def check_trip(trip_id: str, cloud, real_now: datetime) -> Assessment | None:
    """Run one check of a saved trip. Returns None if the trip is gone or done."""
    rec = cloud.load(trip_id)
    if rec is None or rec.done:
        return None

    feed, now = _feed_and_clock(rec, real_now, cloud)
    result = run_check(rec.trip, rec.reports, feed, now)
    rec.checks += 1
    rec.done = result.done or rec.checks >= MAX_CHECKS

    # Order matters on a retry: a repeated email is better than a lost one,
    # and the schedule name (trip + check number) makes re-booking harmless.
    if result.email:
        latest = next((r for r in reversed(rec.reports) if r.leg == 1), None)
        label = feed.label if rec.replay else ""
        subject, body = alert_email(rec.trip, result, latest, now, rec.next_trains, label)
        cloud.send(trip_id, subject, body)
    if not rec.done:
        wait = max(timedelta(minutes=result.next_check_min / rec.speed), MIN_WAIT)
        cloud.schedule(trip_id, real_now + wait, rec.checks)
    cloud.save(rec)
    return result


def _feed_and_clock(rec: TripRecord, real_now: datetime, cloud):
    """Live: real data, real time. Replay: the recording, on a sped-up clock."""
    if rec.replay is None:
        return LiveFeed(cloud.api_key()), real_now
    feed = ReplayFeed(rec.replay)
    return feed, feed.start + (real_now - rec.started) * rec.speed


# --- AWS --------------------------------------------------------------------


def check_handler(event, context):
    cloud = AwsCloud(check_arn=context.invoked_function_arn)
    result = check_trip(event["trip_id"], cloud, datetime.now(UTC))
    return {"trip_id": event["trip_id"], "state": result.state if result else None}


class AwsCloud:
    """DynamoDB for trips, SNS for email, Scheduler for the next check."""

    def __init__(self, check_arn: str | None = None):
        import boto3  # in the Lambda runtime; not needed for local tests

        self.table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
        self.sns = boto3.client("sns")
        self.scheduler = boto3.client("scheduler")
        self.ssm = boto3.client("ssm")
        self.check_arn = check_arn or os.environ["CHECK_FUNCTION_ARN"]

    def load(self, trip_id: str) -> TripRecord | None:
        item = self.table.get_item(Key={"trip_id": trip_id}).get("Item")
        return load(item["data"]) if item else None

    def save(self, rec: TripRecord) -> None:
        self.table.put_item(Item={"trip_id": rec.trip_id, "data": dump(rec)})

    def send(self, trip_id: str, subject: str, body: str) -> None:
        # Each traveller's email subscription filters on trip_id.
        self.sns.publish(
            TopicArn=os.environ["TOPIC_ARN"],
            Subject=subject[:100],  # SNS limit
            Message=body,
            MessageAttributes={"trip_id": {"DataType": "String", "StringValue": trip_id}},
        )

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

    def api_key(self) -> str:
        param = self.ssm.get_parameter(Name=os.environ["API_KEY_PARAM"], WithDecryption=True)
        return param["Parameter"]["Value"]
