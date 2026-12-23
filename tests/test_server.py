import json
import urllib.error
import urllib.request

import pytest

from featurestore.server import ACTIONS, SHOWN


def call(link, path, method="GET", headers=None):
    request = urllib.request.Request(link + path, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as problem:
        return problem.code, json.loads(problem.read())


def press(link, path):
    return call(link, path, "POST", {"X-Demo": "1"})


def test_the_four_actions_tell_the_story(link):
    _, state = call(link, "api/state")
    path = f"api/day?courier={state['courier']}"
    _, before = call(link, path)

    status, late = press(link, "api/act/late_event")
    assert status == 200 and late["online"]["values"] != late["known"]
    _, after = call(link, path)
    assert len(after["events"]) == len(before["events"]) + 1
    old = [[o["answers"][kind]["values"] for o in day["orders"]] for day in (before, after) for kind in SHOWN]
    known, served, event_time, _ = range(4)
    assert old[known] == old[4 + known] and old[served] == old[4 + served]
    assert old[event_time] != old[4 + event_time]

    _, published = press(link, "api/act/publish")
    assert published["online"]["values"] == published["known"]
    _, refused = press(link, "api/act/backdate")
    assert refused["message"].startswith("Refused") and call(link, path)[1] == after
    _, found = press(link, "api/act/tamper")
    assert "1 of" in found["message"] and "did not" in found["message"]

    _, again = press(link, "api/start-over")
    assert again == state and call(link, path)[1] == before


def test_actions_must_be_in_order(link):
    status, body = press(link, f"api/act/{ACTIONS[1]}")
    assert status == 400 and "in order" in body["error"]
    assert press(link, "api/act/__init__")[0] == 400


def test_another_site_cannot_press_the_buttons(link):
    assert call(link, "api/act/late_event", "POST")[0] == 403
    assert call(link, "api/state")[1]["done"] == 0


@pytest.mark.parametrize("path, status", [
    ("api/day?courier=nobody", 400), ("api/day", 400), ("../server.py", 404), ("%2e%2e/server.py", 404),
    ("nothing", 404)])
def test_bad_requests_get_an_explanation(link, path, status):
    got, body = call(link, path)
    assert got == status and body["error"]
