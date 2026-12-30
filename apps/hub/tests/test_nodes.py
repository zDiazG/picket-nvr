"""Node registry, health polling and the system routes, over real HTTP and mutual TLS."""

import hashlib
import ssl
import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, Browser, make_config, running
from tests.harness.stub_storage import StubStorage
from picket_hub.config import parse
from picket_hub.nodes import clean_storage_health

API = "/api/v1"
POLL = {"nodes": {"poll_seconds": 1}}


def wait_for(check, what, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    pytest.fail(f"timed out waiting for {what}")


def node_of(browser) -> dict:
    return browser.get(f"{API}/nodes").json()["nodes"][0]


@pytest.fixture
def system(tmp_path, pki, storage):
    config = make_config(tmp_path, pki, storage.url, **POLL)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config, browser.stub = app, config, storage
        yield browser


@pytest.fixture
def lonely(tmp_path, pki):
    """A hub whose storage node never answers."""
    config = make_config(tmp_path, pki, "https://127.0.0.1:9", **POLL)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


def test_node_list_describes_the_configured_storage_node(system, pki):
    nodes = system.get(f"{API}/nodes").json()
    assert set(nodes) == {"nodes"} and len(nodes["nodes"]) == 1
    node = nodes["nodes"][0]
    assert set(node) == {"node_id", "role", "instance_id", "endpoint", "certificate_fingerprint", "enabled", "state",
                         "version", "last_contact_utc", "missed_polls", "enrolled_utc"}
    assert node["node_id"] == "storage-test" and node["role"] == "storage" and node["enabled"] is True
    assert node["state"] == "reachable" and node["missed_polls"] == 0 and node["version"] == "0.1.0"
    assert node["instance_id"] == system.stub.instance_id and node["endpoint"] == system.stub.url
    der = ssl.PEM_cert_to_DER_cert(pki.server_cert.read_text())
    assert node["certificate_fingerprint"] == hashlib.sha256(der).hexdigest()
    assert node["last_contact_utc"].endswith("Z") and node["enrolled_utc"].endswith("Z")
    one = system.get(f"{API}/nodes/storage-test")
    assert one.status_code == 200 and one.json() == node
    assert system.get(f"{API}/nodes/nope").status_code == 404


def test_node_health_carries_the_snapshot_and_free_space(system):
    body = system.get(f"{API}/nodes/storage-test/health").json()
    assert set(body) == {"node_id", "role", "observed_utc", "stale", "snapshot"}
    assert body["stale"] is False and body["observed_utc"].endswith("Z")
    snapshot = body["snapshot"]
    assert snapshot["role"] == "storage" and snapshot["ready"] is True and snapshot["open_alerts"] == 0
    assert snapshot["reserve"] == {"free_bytes": 400 * 10**9, "reserve_bytes": 50 * 10**9}
    assert snapshot["recorders"] == [{"camera_id": "cam01", "state": "recording",
                                      "last_segment_utc": "2026-11-14T10:00:00Z"}]
    assert system.get(f"{API}/nodes/other/health").status_code == 404


def test_optional_vision_node_exposes_fallback_conditions_through_the_node_routes(tmp_path, pki, media):
    certificate, key = pki.authority.issue("vision", "vision-hub", usage="serverAuth")
    with StubStorage(certificate, key, pki.ca, media.files, media.intervals, role="vision") as vision:
        raw = {
            "listen": {"host": "127.0.0.1", "port": 18800}, "data_dir": str(tmp_path / "data"),
            "public_origin": ORIGIN,
            "storage": {"base_url": "https://127.0.0.1:9", "node_id": "storage-test",
                        "client_cert": str(pki.hub_cert), "client_key": str(pki.hub_key), "ca": str(pki.ca)},
            "vision": {"base_url": vision.url, "node_id": "vision-hub"}, "nodes": {"poll_seconds": 1},
            "cameras": [{"id": "cam01", "name": "Front door"}],
        }
        config = parse(raw, tmp_path)
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            nodes = browser.get(f"{API}/nodes").json()["nodes"]
            assert {(node["node_id"], node["role"]) for node in nodes} == {
                ("storage-test", "storage"), ("vision-hub", "vision")}
            health = browser.get(f"{API}/nodes/vision-hub/health").json()
            assert health["snapshot"]["cameras"][0]["fallback"] == {
                "enabled": True, "sessions": 1, "profile": "sub", "audio_state": "with_audio",
                "state": "recording"}
            overview = browser.get(f"{API}/health/overview").json()
            assert {node["node_id"] for node in overview["nodes"]} == {"storage-test", "vision-hub"}


def test_overview_has_nodes_reserve_and_camera_states(system):
    system.stub.open_alerts = 2
    wait_for(lambda: system.get(f"{API}/health/overview").json()["nodes"][0]["open_alerts"] == 2, "the new alert count")
    body = system.get(f"{API}/health/overview").json()
    assert set(body) == {"generated_utc", "nodes", "cameras"}
    (node,) = body["nodes"]
    assert node == {"node_id": "storage-test", "role": "storage", "state": "reachable",
                    "last_contact_utc": node["last_contact_utc"], "stale": False, "open_alerts": 2,
                    "reserve": {"free_bytes": 400 * 10**9, "reserve_bytes": 50 * 10**9}}
    cameras = {c["camera_id"]: c for c in body["cameras"]}
    assert set(cameras) == {"cam01", "cam02"} and cameras["cam01"]["name"] == "Front door"
    live = cameras["cam01"]["state"]
    assert live["capture"] == "capturing" and live["recording"] == "recording"
    assert live["node_reachable"] is True and live["stale"] is False and live["as_of_utc"] == node["last_contact_utc"]
    assert live["last_segment_utc"] == "2026-11-14T10:00:00Z"
    unknown = cameras["cam02"]["state"]   # the node does not run a recorder for it
    assert unknown["capture"] == "unknown" and unknown["recording"] == "unknown" and unknown["node_reachable"] is True


def test_a_recorder_that_stopped_shows_in_the_overview(system):
    system.stub.recorder_state = "stopped"
    wait_for(lambda: system.get(f"{API}/health/overview").json()["cameras"][0]["state"]["recording"] == "stopped",
             "the stopped recorder")


def test_system_routes_are_admin_only(system):
    system.post(f"{API}/users", json={"user_name": "viewer1", "email": "v@example.org", "roles": ["viewer"],
                                      "initial_password": "initial password 1"})
    viewer = Browser(TestClient(system.app, base_url=ORIGIN))
    anonymous = Browser(TestClient(system.app, base_url=ORIGIN))
    paths = ("/nodes", "/nodes/storage-test", "/nodes/storage-test/health", "/health/overview")
    for path in paths:
        assert anonymous.get(API + path).status_code == 401
    changed = viewer.post(f"{API}/session", json={"user_name": "viewer1", "password": "initial password 1"})
    assert changed.status_code == 200
    viewer.csrf = changed.json()["csrf_token"]
    viewer.client.put(f"{API}/me/password", headers={"Origin": ORIGIN, "X-CSRF-Token": viewer.csrf},
                      json={"current_password": "initial password 1", "new_password": "a better password 22"})
    viewer.sign_in("viewer1", "a better password 22")
    for path in paths:
        response = viewer.get(API + path)
        assert response.status_code == 403 and response.json()["code"] == "forbidden", path


def test_a_node_that_never_answers_is_unreachable_after_three_polls(lonely):
    node = wait_for(lambda: (n := node_of(lonely))["state"] == "unreachable" and n["missed_polls"] >= 3 and n,
                    "three missed polls")
    assert node["last_contact_utc"] is None and node["version"] is None
    health = lonely.get(f"{API}/nodes/storage-test/health").json()
    assert health["snapshot"] is None and health["observed_utc"] is None and health["stale"] is True
    body = lonely.get(f"{API}/health/overview").json()
    assert body["nodes"][0]["state"] == "unreachable" and body["nodes"][0]["reserve"] is None
    assert body["nodes"][0]["stale"] is True
    for camera in body["cameras"]:
        state = camera["state"]
        assert state["node_reachable"] is False and state["stale"] is True and state["as_of_utc"] is None
        assert state["capture"] == "unknown" and state["recording"] == "unknown"


def test_an_outage_keeps_the_last_snapshot_and_marks_it_stale(system):
    first = node_of(system)
    assert first["state"] == "reachable"
    system.stub.stop()
    node = wait_for(lambda: (n := node_of(system))["state"] == "unreachable" and n, "the node to be unreachable")
    assert node["missed_polls"] >= 3 and node["last_contact_utc"] is not None
    assert node["instance_id"] == first["instance_id"] and node["certificate_fingerprint"] == first["certificate_fingerprint"]
    monitor = system.app.state.hub.nodes
    monitor.now = lambda: time.time() + 120          # the last observation is now two minutes old
    health = system.get(f"{API}/nodes/storage-test/health").json()
    assert health["stale"] is True and health["observed_utc"] == node["last_contact_utc"]
    assert health["snapshot"]["reserve"]["free_bytes"] == 400 * 10**9      # shown as old data, with its time
    body = system.get(f"{API}/health/overview").json()
    assert body["nodes"][0]["state"] == "unreachable" and body["nodes"][0]["stale"] is True
    state = body["cameras"][0]["state"]
    assert state["stale"] is True and state["node_reachable"] is False
    assert state["as_of_utc"] == node["last_contact_utc"] and state["offline_since_utc"] == node["last_contact_utc"]
    assert state["capture"] == "capturing"      # last known, flagged stale, never presented as current


def test_one_missed_poll_does_not_change_the_state(system):
    system.stub.health_status = 503
    node = wait_for(lambda: (n := node_of(system))["missed_polls"] >= 1 and n, "a missed poll")
    if node["missed_polls"] < 3:
        assert node["state"] == "reachable"
    system.stub.health_status = 200
    wait_for(lambda: (n := node_of(system))["missed_polls"] == 0 and n["state"] == "reachable", "recovery")


def test_a_node_that_says_it_is_not_ready_is_not_ready(system):
    system.stub.ready = False
    wait_for(lambda: node_of(system)["state"] == "not_ready", "not_ready")
    assert system.get(f"{API}/nodes/storage-test/health").json()["snapshot"]["ready"] is False


def test_a_malformed_answer_counts_as_a_missed_poll(system):
    system.stub.health = lambda: {"role": "storage", "ready": True}
    node = wait_for(lambda: (n := node_of(system))["state"] == "unreachable" and n, "unreachable")
    assert node["missed_polls"] >= 3
    assert system.get(f"{API}/nodes/storage-test/health").json()["snapshot"]["reserve"]["free_bytes"] == 400 * 10**9


def test_a_node_with_another_identity_is_refused(tmp_path, pki, media):
    cert, key = pki.authority.issue("storage", "storage-other", usage="serverAuth")
    with StubStorage(cert, key, pki.ca, media.files, media.intervals) as stub:
        config = make_config(tmp_path, pki, stub.url, **POLL)
        with running(config) as (_app, browser):
            assert browser.setup(config).status_code == 201
            node = wait_for(lambda: (n := node_of(browser))["state"] == "refused" and n, "refused")
            assert node["last_contact_utc"] is None
            assert browser.get(f"{API}/nodes/storage-test/health").json()["snapshot"] is None
            assert browser.get(f"{API}/health/overview").json()["cameras"][0]["state"]["node_reachable"] is False


def test_the_registry_survives_a_restart(tmp_path, pki, storage):
    config = make_config(tmp_path, pki, storage.url, **POLL)
    with running(config) as (_app, browser):
        assert browser.setup(config).status_code == 201
        before = node_of(browser)
    gone = make_config(tmp_path, pki, "https://127.0.0.1:9", **POLL)       # same data directory, node away
    with running(gone) as (app, browser):
        assert browser.sign_in("owner").status_code == 200
        monitor = app.state.hub.nodes
        monitor.now = lambda: time.time() + 300
        after = node_of(browser)
        assert after["enrolled_utc"] == before["enrolled_utc"] and after["instance_id"] == before["instance_id"]
        assert after["endpoint"] == "https://127.0.0.1:9"
        health = browser.get(f"{API}/nodes/storage-test/health").json()
        assert health["stale"] is True and health["snapshot"]["reserve"]["free_bytes"] == 400 * 10**9


@pytest.mark.parametrize("change", [
    {"role": "vision"}, {"ready": "yes"}, {"version": 3}, {"instance_id": "x"}, {"open_alerts": -1},
    {"reserve": {"free_bytes": "1", "reserve_bytes": 1}}, {"recorders": "none"},
    {"recorders": [{"camera_id": "cam01", "state": "weird", "last_segment_utc": None}]},
    {"recorders": [{"camera_id": "Bad Id", "state": "recording", "last_segment_utc": None}]},
    {"recorders": [{"camera_id": "cam01", "state": "recording", "last_segment_utc": "yesterday"}]},
])
def test_health_answers_without_the_contract_shape_are_dropped(change):
    good = {"role": "storage", "instance_id": "0b1f6e52-3d4a-4c1e-9a77-5d2c1f0e8a11", "version": "0.1.0",
            "ready": True, "recorders": [], "reserve": {"free_bytes": 1, "reserve_bytes": 1}, "open_alerts": 0}
    assert clean_storage_health(good) == good
    assert clean_storage_health({**good, **change}) is None
    assert clean_storage_health(["not", "a", "dict"]) is None


def test_health_drops_fields_the_contract_does_not_name():
    good = {"role": "storage", "instance_id": "0b1f6e52-3d4a-4c1e-9a77-5d2c1f0e8a11", "version": "0.1.0",
            "ready": True, "recorders": [{"camera_id": "cam01", "state": "recording", "last_segment_utc": None,
                                          "rtsp": "rtsp://user:secret@camera/x"}],
            "reserve": {"free_bytes": 1, "reserve_bytes": 1, "path": "/srv/media"}, "open_alerts": 0, "host": "h"}
    cleaned = clean_storage_health(good)
    assert "host" not in cleaned and "path" not in cleaned["reserve"] and "rtsp" not in cleaned["recorders"][0]
