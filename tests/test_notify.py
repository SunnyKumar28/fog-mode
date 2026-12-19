"""Phone notifications: a device signs up on the status page and rings with each alert."""

import os
from datetime import timedelta

from cryptography.hazmat.primitives.asymmetric import ec
from fakes import FakeCloud
from test_api import NOW, call

from fogmode import push
from fogmode.api import route
from fogmode.cloud import check_trip
from fogmode.push import _point, b64u


def _device(name="phone"):
    key = ec.generate_private_key(ec.SECP256R1())
    return {
        "endpoint": f"https://fcm.googleapis.com/fcm/send/{name}",
        "keys": {"p256dh": b64u(_point(key.public_key())), "auth": b64u(os.urandom(16))},
    }


def _demo(cloud):
    code, made = call(cloud, "POST", "/api/demo", {"email": "judge@example.com"})
    assert code == 200
    return made["trip_id"]


def _play(cloud, trip_id):
    cloud.confirm_all()
    when = NOW + timedelta(minutes=1)
    while (result := check_trip(trip_id, cloud, when)) and not result.done:
        when = cloud.schedules[-1]


def test_a_device_signs_up_and_gets_a_test_ring_once():
    cloud = FakeCloud()
    trip_id, phone = _demo(cloud), _device()
    code, out = call(cloud, "POST", f"/api/trips/{trip_id}/push", {"subscription": phone})
    assert (code, out) == (200, {"devices": 1, "new": True})
    assert [m["title"] for _, m in cloud.notified] == ["Fog Mode will ring this phone"]
    # Opening the page again re-sends the same subscription: no second test ring.
    code, out = call(cloud, "POST", f"/api/trips/{trip_id}/push", {"subscription": phone})
    assert (code, out) == (200, {"devices": 1, "new": False})
    assert len(cloud.notified) == 1


def test_every_alert_email_also_rings_the_phone():
    cloud = FakeCloud()
    trip_id = _demo(cloud)
    call(cloud, "POST", f"/api/trips/{trip_id}/push", {"subscription": _device()})
    _play(cloud, trip_id)
    rings = [m for _, m in cloud.notified][1:]  # after the test ring
    assert [m["title"].split("]")[1].split(":")[0].strip() for m in rings] == [
        "At risk",
        "Back on track",
    ]
    assert len(rings) == len(cloud.emails)
    assert [m["urgent"] for m in rings] == [True, False]  # the all-clear needn't wake anyone
    assert rings[0]["body"].startswith("Your change at Kanpur Central is at risk")
    assert rings[0]["url"] == f"https://fog.test/#t={trip_id}"


def test_a_dead_device_is_dropped_and_a_failing_one_never_stops_the_email():
    cloud = FakeCloud()
    trip_id = _demo(cloud)
    gone, flaky, ok = _device("gone"), _device("flaky"), _device("ok")
    for d in (gone, flaky, ok):
        assert call(cloud, "POST", f"/api/trips/{trip_id}/push", {"subscription": d})[0] == 200
    cloud.gone.add(gone["endpoint"])
    cloud.unreachable.add(flaky["endpoint"])
    _play(cloud, trip_id)
    assert len(cloud.emails) == 2  # the emails went out regardless
    assert [s["endpoint"] for s in cloud.pushes(trip_id)] == [flaky["endpoint"], ok["endpoint"]]
    assert sum(1 for e, _ in cloud.notified if e == ok["endpoint"]) == 3  # test + 2 alerts


def test_bad_or_unwanted_sign_ups_are_refused():
    cloud = FakeCloud()
    trip_id = _demo(cloud)
    url = f"/api/trips/{trip_id}/push"
    evil = _device() | {"endpoint": "https://169.254.169.254/latest"}
    assert call(cloud, "POST", url, {"subscription": evil})[0] == 400
    assert call(cloud, "POST", url, {"subscription": "nope"})[0] == 400
    assert (
        call(cloud, "POST", "/api/trips/000000000000/push", {"subscription": _device()})[0] == 400
    )
    for i in range(push.MAX_DEVICES):
        assert call(cloud, "POST", url, {"subscription": _device(f"d{i}")})[0] == 200
    code, err = call(cloud, "POST", url, {"subscription": _device("one-too-many")})
    assert code == 400 and "Up to 3 devices" in err["error"]
    assert all("169.254" not in endpoint for endpoint, _ in cloud.notified)


def test_a_device_that_cant_be_reached_is_not_signed_up():
    cloud = FakeCloud()
    trip_id, phone = _demo(cloud), _device()
    cloud.unreachable.add(phone["endpoint"])
    code, err = call(cloud, "POST", f"/api/trips/{trip_id}/push", {"subscription": phone})
    assert code == 400 and "couldn't reach" in err["error"]
    assert cloud.pushes(trip_id) == []


def test_the_page_can_fetch_the_key_and_the_service_worker():
    cloud = FakeCloud()
    code, out = call(cloud, "GET", "/api/push-key")
    assert code == 200 and out["key"] == push.public_key(cloud.vapid_key())
    sw = route("GET", "/sw.js", {}, "", cloud, NOW)
    assert sw["statusCode"] == 200 and sw["headers"]["content-type"] == "text/javascript"
    assert "showNotification" in sw["body"]
    manifest = route("GET", "/manifest.webmanifest", {}, "", cloud, NOW)
    assert manifest["statusCode"] == 200 and '"display": "standalone"' in manifest["body"]
