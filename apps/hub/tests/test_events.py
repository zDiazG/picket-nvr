"""Manual events: who may see, create, edit and review them, paging, and the contract's shape."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from tests.conftest import make_config, running
from tests.test_exports import viewer

API = "/api/v1"
SPEC = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "hub.openapi.yaml"


@pytest.fixture(scope="module")
def check():
    """Compares the fields and enum values of a body with a schema of the contract."""
    schemas = yaml.safe_load(SPEC.read_text(encoding="utf-8"))["components"]["schemas"]

    def compare(schema: dict, body) -> None:
        if "$ref" in schema:
            schema = schemas[schema["$ref"].rsplit("/", 1)[1]]
        if "enum" in schema:
            assert body in schema["enum"]
        if "properties" in schema:
            assert set(schema["required"]) <= set(body) <= set(schema["properties"])
            for name, value in body.items():
                compare(schema["properties"][name], value)
        if "items" in schema:
            for value in body:
                compare(schema["items"], value)

    def validate(name: str, body: dict) -> dict:
        compare(schemas[name], body)
        return body
    return validate


def mark(browser, start="2026-11-14T10:00:00Z", end="2026-11-14T10:00:05Z", *, camera="cam01", event_id=None, **extra):
    body = {"event_id": event_id or str(uuid.uuid4()), "label": "person", "severity": "detection", "start_utc": start, **extra}
    if end is not None:
        body["end_utc"] = end
    return browser.post(f"{API}/cameras/{camera}/events", json=body)


def listed(browser, query="") -> list[str]:
    answer = browser.get(f"{API}/events{query}")
    assert answer.status_code == 200, answer.text
    return [event["id"] for event in answer.json()["events"]]


def test_a_manual_event_has_the_contract_shape(hub, check):
    created = mark(hub, description="  at the gate ", retain=True)
    assert created.status_code == 201, created.text
    event = check("Event", created.json())
    assert event["source"] == "manual" and event["producer_node_id"] is None and event["state"] == "closed"
    assert event["start_utc"] == "2026-11-14T10:00:00.000Z" and event["end_utc"] == "2026-11-14T10:00:05.000Z"
    assert event["description"] == "at the gate" and event["retain"] is True and event["reviewed"] is False
    assert event["footage"] == {"state": "unknown", "from_utc": event["start_utc"], "to_utc": event["end_utc"]}
    assert hub.get(f"{API}/events/{event['id']}").json() == event
    page = check("EventPage", hub.get(f"{API}/events").json())
    assert page == {"events": [event], "next_cursor": None}
    audit = hub.get(f"{API}/audit?action=event.create").json()["entries"]
    assert [entry["target"] for entry in audit] == [{"type": "event", "id": event["id"]}]


def test_events_work_without_storage_and_survive_a_restart(tmp_path, pki):
    config = make_config(tmp_path, pki)   # no storage node listens there
    with running(config) as (_, browser):
        browser.setup(config)
        event = mark(browser).json()
    with running(config) as (_, browser):
        assert browser.sign_in("owner").status_code == 200
        assert browser.get(f"{API}/events").json()["events"] == [event]


def test_a_repeated_id_changes_nothing_and_is_refused_on_another_camera(hub):
    event_id = str(uuid.uuid4())
    first = mark(hub, event_id=event_id).json()
    again = mark(hub, event_id=event_id, label="car")
    assert again.status_code == 200 and again.json() == first
    other = mark(hub, event_id=event_id, camera="cam02")
    assert other.status_code == 409 and other.json()["code"] == "event_exists"
    assert len(hub.get(f"{API}/audit?action=event.create").json()["entries"]) == 1


def test_a_single_moment_and_the_limits_of_a_range(hub):
    moment = mark(hub, end=None).json()
    assert moment["end_utc"] == moment["start_utc"]
    for start, end, code in (("2026-11-14T10:00:05Z", "2026-11-14T10:00:00Z", "invalid_window"),
                             ("2026-11-14T10:00:00Z", "2026-11-15T10:00:01Z", "window_too_large"),
                             ("2026-11-14 10:00", None, "invalid_timestamp")):
        refused = mark(hub, start, end)
        assert refused.status_code == 400 and refused.json()["code"] == code, refused.text
    ahead = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert mark(hub, ahead, None).json()["code"] == "invalid_window"
    for extra in ({"severity": "motion"}, {"label": "Person"}, {"description": "x" * 1001}, {"retain": "yes"}, {"zones": []}):
        assert mark(hub, **extra).status_code == 400, extra
    assert listed(hub) == [moment["id"]]


def test_pages_are_newest_first_without_gaps_or_repeats(hub):
    # Three share one start, so the page border falls between equal times.
    starts = ["2026-11-14T10:00:00Z", "2026-11-14T11:00:00Z", "2026-11-14T11:00:00Z", "2026-11-14T11:00:00Z",
              "2026-11-14T12:00:00Z"]
    made = [(body["start_utc"], body["id"]) for body in (mark(hub, start, None).json() for start in starts)]
    expected = [event_id for _, event_id in sorted(made, reverse=True)]
    seen, query = [], "?limit=2"
    while query:
        page = hub.get(f"{API}/events{query}").json()
        seen += [event["id"] for event in page["events"]]
        query = f"?limit=2&cursor={page['next_cursor']}" if page["next_cursor"] else ""
    assert seen == expected
    bad = hub.get(f"{API}/events?cursor=nope")
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_cursor"


def test_filters(hub):
    early = mark(hub, "2026-11-14T10:00:00Z", "2026-11-14T10:10:00Z").json()["id"]
    late = mark(hub, "2026-11-14T12:00:00Z", None, severity="alert", label="car", retain=True, camera="cam02").json()["id"]
    assert hub.request("PUT", f"{API}/events/{late}/review", json={"reviewed": True}).status_code == 200
    for query, wanted in (("camera_id=cam01", [early]), ("severity=alert", [late]), ("severity=motion", []),
                          ("label=car", [late]), ("source=manual", [late, early]), ("source=detector", []),
                          ("reviewed=true", [late]), ("reviewed=false", [early]), ("retained=true", [late]),
                          ("retained=false", [early]), ("camera_id=nope", []),
                          ("from=2026-11-14T10:05:00Z&to=2026-11-14T11:00:00Z", [early]),   # began before the window
                          ("from=2026-11-14T10:11:00Z", [late]), ("to=2026-11-14T10:00:00Z", [])):
        assert listed(hub, f"?{query}") == wanted, query


def test_an_edit_changes_only_the_named_fields_and_raises_the_revision(hub, check):
    event = mark(hub, description="gate", retain=True).json()
    url = f"{API}/events/{event['id']}"
    verdict = hub.request("PATCH", url, json={"false_positive": True})
    assert verdict.status_code == 200
    assert check("Event", verdict.json()) == {**event, "false_positive": True, "revision": 2}
    cleared = hub.request("PATCH", url, json={"false_positive": None, "description": None}).json()
    assert cleared == {**event, "description": None, "revision": 3}
    for body in ({}, {"retain": None}, {"label": "car"}):
        assert hub.request("PATCH", url, json=body).status_code == 400, body
    assert hub.get(url).json() == cleared
    assert len(hub.get(f"{API}/audit?action=event.update").json()["entries"]) == 2


def test_grants_decide_who_reads_and_who_writes(hub):
    event = mark(hub).json()
    url = f"{API}/events/{event['id']}"
    hidden = mark(hub, camera="cam02").json()["id"]
    reader, reviewer, watcher = (viewer(hub, name, action) for name, action in
                                 (("reader", "view_archive"), ("reviewer", "review"), ("watcher", "view_live")))
    for user in (reader, reviewer):
        assert listed(user) == [event["id"]]
        assert user.get(url).status_code == 200
        assert user.get(f"{API}/events/{hidden}").status_code == 404
    assert listed(watcher) == [] and watcher.get(url).status_code == 404
    writes = (lambda user: user.request("PATCH", url, json={"retain": True}),
              lambda user: user.request("PUT", f"{url}/review", json={"reviewed": True}),
              lambda user: mark(user), lambda user: user.delete(url))
    assert [write(reader).status_code for write in writes] == [403, 403, 403, 403]
    assert [write(watcher).status_code for write in writes] == [404, 404, 403, 404]
    assert [write(reviewer).status_code for write in writes] == [200, 200, 201, 204]
    assert mark(reviewer, camera="cam02").status_code == 404
    assert hub.get(f"{API}/events/not-an-id").status_code == 404


def test_reviewed_is_kept_per_user_and_bulk_review_skips_what_the_user_may_not_review(hub, check):
    mine, other = mark(hub).json()["id"], mark(hub, camera="cam02").json()["id"]
    missing = str(uuid.uuid4())
    reviewer = viewer(hub, "reviewer", "review")
    result = reviewer.post(f"{API}/events/review", json={"event_ids": [mine, other, missing], "reviewed": True})
    assert result.status_code == 200
    assert check("BulkReviewResult", result.json()) == {"changed": [mine], "skipped": [other, missing]}
    assert reviewer.get(f"{API}/events/{mine}").json()["reviewed"] is True
    assert hub.get(f"{API}/events/{mine}").json()["reviewed"] is False
    for _ in range(2):   # idempotent
        undone = reviewer.request("PUT", f"{API}/events/{mine}/review", json={"reviewed": False})
        assert undone.status_code == 200 and undone.json()["reviewed"] is False and undone.json()["revision"] == 1
    assert reviewer.post(f"{API}/events/review", json={"event_ids": [], "reviewed": True}).status_code == 400


def test_a_deleted_event_is_gone_with_its_review_marks(hub):
    gone, kept = mark(hub).json()["id"], mark(hub).json()["id"]
    hub.post(f"{API}/events/review", json={"event_ids": [gone, kept], "reviewed": True})
    assert hub.delete(f"{API}/events/{gone}").status_code == 204
    assert hub.delete(f"{API}/events/{gone}").status_code == 404
    assert listed(hub) == [kept]
    with hub.app.state.hub.db.connect() as db:
        assert [row["event_id"] for row in db.execute("SELECT event_id FROM event_reviews")] == [kept]
    assert len(hub.get(f"{API}/audit?action=event.delete").json()["entries"]) == 1


def test_a_write_needs_the_csrf_token(hub):
    refused = hub.request("POST", f"{API}/cameras/cam01/events", csrf=False, json={
        "event_id": str(uuid.uuid4()), "label": "person", "severity": "alert", "start_utc": "2026-11-14T10:00:00Z"})
    assert refused.status_code == 403 and listed(hub) == []


def test_the_events_of_a_deleted_user_stay(hub):
    viewer(hub, "reviewer", "review")
    accounts = hub.app.state.hub.accounts
    with accounts.db.connect() as db:
        user_id = db.execute("SELECT id FROM users WHERE user_name = 'reviewer'").fetchone()["id"]
    event_id = mark(hub).json()["id"]
    with accounts.db.connect() as db:
        db.execute("UPDATE events SET created_by = ?", (user_id,))
    accounts.delete_user(user_id)
    assert listed(hub) == [event_id]
