"""Camera management through the storage node (ADR-0028) over real HTTP and mTLS to a stub node."""

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser

API = "/api/v1"
SECRET = "pw:with/odd@chars"
# Logins the storage node refuses: each case has a username and a password, so only the limit fails.
REFUSED_LOGINS = [
    {"username": "u:x", "password": SECRET},
    {"username": "u" * 129, "password": SECRET},
    {"username": "u\n", "password": SECRET},
    {"username": "", "password": SECRET},
    {"username": "u", "password": "pw\nsecond"},
    {"username": "u", "password": "pw\n"},
    {"username": "u", "password": ""},
    {"username": "u", "password": "p" * 257},
]
APPLIED = {"changed": True, "recorder_restarted": True, "restreamer_restarted": True, "verified": True,
           "effective": "new_segments"}


def node_camera(camera_id="cam03", profile="sub", name="Yard"):
    return {"id": camera_id, "name": name, "profile": profile, "vendor": "generic", "managed": True,
            "credential_set": True, "capabilities": {"ptz": False, "presets": False}}


def create_body(**extra):
    body = {"id": "cam03", "name": "Yard", "group_id": "outside",
            "connection": {"address": "192.0.2.23", "username": "admin", "password": SECRET},
            "storage": {"node_id": "storage-test"}}
    body.update(extra)
    return body


def hub_db_text(hub) -> str:
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        return "\n".join(str(row) for table in ("cameras", "audit") for row in db.execute(f"SELECT * FROM {table}"))


def test_create_forwards_the_login_once_and_keeps_only_id_name_group(hub, storage):
    storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node_camera(), "applied": APPLIED})
    response = hub.post(f"{API}/cameras", json=create_body())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "complete"
    assert body["nodes"] == [{"node_id": "storage-test", "role": "storage", "outcome": "accepted"}]
    assert body["camera"]["id"] == "cam03" and body["camera"]["group_id"] == "outside"
    assert body["camera"]["storage_profile"] == "sub"
    assert SECRET not in response.text and "192.0.2.23" not in response.text
    (write,) = storage.writes
    assert write["body"] == {"id": "cam03", "name": "Yard", "address": "192.0.2.23", "profile": "sub",
                             "login": {"username": "admin", "password": SECRET}}
    stored = hub_db_text(hub)
    assert SECRET not in stored and "admin\x00" not in stored and "192.0.2.23" not in stored
    assert "camera.create" in stored
    listing = hub.get(f"{API}/cameras").json()["cameras"]
    assert [c["id"] for c in listing] == ["cam01", "cam02", "cam03"]
    assert SECRET not in hub.get(f"{API}/audit").text


def test_use_login_of_and_main_profile_are_forwarded_as_references(hub, storage):
    storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node_camera(profile="main"), "applied": APPLIED})
    body = create_body(connection={"address": "192.0.2.23:8000", "use_login_of": "cam01"},
                       storage={"node_id": "storage-test", "profile": "primary"}, verify=False)
    assert hub.post(f"{API}/cameras", json=body).status_code == 201
    assert storage.writes[0]["body"] == {"id": "cam03", "name": "Yard", "address": "192.0.2.23:8000",
                                         "profile": "main", "login": {"use_login_of": "cam01"}, "verify": False}


def test_a_login_is_a_pair_or_a_reference(hub, storage):
    both = create_body(connection={"address": "192.0.2.23", "username": "a", "password": "b", "use_login_of": "cam01"})
    assert hub.post(f"{API}/cameras", json=both).status_code == 400
    assert hub.post(f"{API}/cameras", json=create_body(connection={"address": "192.0.2.23"})).status_code == 400
    assert storage.writes == []


def test_a_node_refusal_is_reported_per_node_and_nothing_is_kept(hub, storage):
    storage.answers[("POST", "/v1/cameras")] = (422, {"code": "stream_test_failed", "message": "restored",
                                                      "request_id": "x", "rolled_back": True})
    response = hub.post(f"{API}/cameras", json=create_body())
    assert response.status_code == 207
    body = response.json()
    assert body["status"] == "failed" and body["camera"] is None
    assert body["nodes"][0]["outcome"] == "refused" and body["nodes"][0]["code"] == "stream_test_failed"
    assert hub.get(f"{API}/cameras/cam03").status_code == 404


def test_vision_is_reported_as_not_supported(hub, storage):
    storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node_camera(), "applied": APPLIED})
    response = hub.post(f"{API}/cameras", json=create_body(vision={"node_id": "vision-a", "profile_token": "p0"}))
    assert response.status_code == 207 and response.json()["status"] == "partial"


def test_patch_passes_the_ptz_profile_to_the_node_and_refuses_unknown_names(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01"), "applied": APPLIED})
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"ptz_profile": "timed-step-ptz"})
    assert response.status_code == 200, response.text
    assert storage.writes[-1] == {"method": "PATCH", "path": "/v1/cameras/cam01",
                                  "body": {"ptz_profile": "timed-step-ptz"}}
    assert hub.request("PATCH", f"{API}/cameras/cam01", json={"ptz_profile": "other"}).status_code == 400


def test_existing_ids_and_unknown_nodes_are_refused(hub, storage):
    assert hub.post(f"{API}/cameras", json=create_body(id="cam01")).status_code == 409
    response = hub.post(f"{API}/cameras", json=create_body(storage={"node_id": "other"}))
    assert response.status_code == 422 and response.json()["code"] == "unknown_node"


def test_patch_changes_the_profile_on_the_node_and_the_group_here(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01", "main", "Porch"),
                                                             "applied": APPLIED})
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"storage_profile": "main", "name": "Porch",
                                                                  "group_id": "front"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "Porch" and body["group_id"] == "front" and body["storage_profile"] == "main"
    assert storage.writes[-1] == {"method": "PATCH", "path": "/v1/cameras/cam01",
                                  "body": {"name": "Porch", "profile": "main"}}
    # group only: no node call
    count = len(storage.writes)
    assert hub.request("PATCH", f"{API}/cameras/cam01", json={"group_id": None}).status_code == 200
    assert len(storage.writes) == count


def test_patch_passes_on_node_conflicts(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (409, {"code": "defined_by_operator", "message": "pinned",
                                                             "request_id": "x"})
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"storage_profile": "sub"})
    assert response.status_code == 409 and response.json()["code"] == "defined_by_operator"
    assert hub.request("PATCH", f"{API}/cameras/nope", json={"name": "x"}).status_code == 404


def test_patch_forwards_a_login_flat_and_never_keeps_it(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01"), "applied": APPLIED})
    response = hub.request("PATCH", f"{API}/cameras/cam01",
                           json={"address": "192.0.2.99:8000", "username": "u", "password": SECRET})
    assert response.status_code == 200, response.text
    assert storage.writes[-1] == {"method": "PATCH", "path": "/v1/cameras/cam01",
                                  "body": {"address": "192.0.2.99:8000", "username": "u", "password": SECRET}}
    assert SECRET not in response.text and SECRET not in hub_db_text(hub)
    assert SECRET not in hub.get(f"{API}/audit").text
    # a login alone is a credential change on the same host: the node is called
    assert hub.request("PATCH", f"{API}/cameras/cam01", json={"use_login_of": "cam02"}).status_code == 200
    assert storage.writes[-1]["body"] == {"use_login_of": "cam02"}


@pytest.mark.parametrize("login", REFUSED_LOGINS)
def test_patch_login_limits_are_the_storage_nodes(hub, storage, login):
    writes = len(storage.writes)
    refused = hub.request("PATCH", f"{API}/cameras/cam01", json={"address": "192.0.2.99:8000", **login})
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    assert SECRET not in refused.text and "pw\nsecond" not in refused.text
    assert len(storage.writes) == writes


@pytest.mark.parametrize("login", REFUSED_LOGINS)
def test_create_login_limits_are_the_storage_nodes(hub, storage, login):
    writes = len(storage.writes)
    refused = hub.request("POST", f"{API}/cameras", json=create_body(connection={"address": "192.0.2.23", **login}))
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    assert SECRET not in refused.text and "pw\nsecond" not in refused.text
    assert len(storage.writes) == writes


@pytest.mark.parametrize("login", REFUSED_LOGINS)
def test_credentials_login_limits_are_the_storage_nodes(hub, storage, login):
    writes = len(storage.writes)
    refused = hub.request("PUT", f"{API}/cameras/cam01/credentials", json=login)
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    assert SECRET not in refused.text and "pw\nsecond" not in refused.text
    assert len(storage.writes) == writes


def test_patch_login_at_the_limits_is_forwarded(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01"), "applied": APPLIED})
    limits = {"username": "u" * 128, "password": "p" * 256}
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"address": "192.0.2.99:8000", **limits})
    assert response.status_code == 200, response.text
    assert storage.writes[-1]["body"] == {"address": "192.0.2.99:8000", **limits}


def test_patch_passes_on_the_nodes_login_required(hub, storage):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (422, {"code": "login_required", "message": "a new host needs "
                                                             "a login", "request_id": "x"})
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"address": "192.0.2.99:8000"})
    assert response.status_code == 422 and response.json()["code"] == "login_required"


@pytest.mark.parametrize("login", [
    {"username": "u"},
    {"password": SECRET},
    {"username": "u", "password": SECRET, "use_login_of": "cam02"},
])
def test_patch_login_must_be_a_pair_or_a_reference(hub, storage, login):
    writes = len(storage.writes)
    refused = hub.request("PATCH", f"{API}/cameras/cam01", json={"address": "192.0.2.99:8000", **login})
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    assert SECRET not in refused.text
    assert len(storage.writes) == writes
@pytest.mark.parametrize("change", [
    {"address": "192.0.2.99:8000"}, {"vendor": "other"}, {"name": "Porch", "verify": False},
    {"username": "u", "password": SECRET}, {"use_login_of": "cam02"},
])
def test_patch_of_the_connection_or_login_needs_a_recent_sign_in(hub, storage, change):
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        db.execute("UPDATE sessions SET recent_until = 0")
        db.commit()
    stale = hub.request("PATCH", f"{API}/cameras/cam01", json=change)
    assert stale.status_code == 403 and stale.json()["code"] == "recent_sign_in_required"
    assert storage.writes == []
    # a name or group change does not need the recent window
    assert hub.request("PATCH", f"{API}/cameras/cam01", json={"group_id": None}).status_code == 200
    assert hub.post(f"{API}/session/reauth", json={"password": PASSWORD}).status_code == 200
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01"), "applied": APPLIED})
    assert hub.request("PATCH", f"{API}/cameras/cam01", json=change).status_code == 200
    assert storage.writes[-1]["path"] == "/v1/cameras/cam01"


def test_credentials_are_write_only_and_audited_without_the_value(hub, storage):
    storage.answers[("PUT", "/v1/cameras/cam01/credentials")] = (200, {"camera": node_camera("cam01"),
                                                                       "applied": APPLIED})
    response = hub.request("PUT", f"{API}/cameras/cam01/credentials", json={"username": "u", "password": SECRET})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "complete"
    assert SECRET not in response.text and SECRET not in hub_db_text(hub)
    assert storage.writes[-1]["body"] == {"username": "u", "password": SECRET}


def test_probe_and_test_go_through_the_node(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {
        "profiles": [{"token": "p0", "name": "main", "codec": "h264", "width": 1920, "height": 1080,
                      "frame_rate": 15, "bit_rate_bps": 2000000, "audio": "pcm_alaw", "path": "/onvif1"},
                     {"token": "p1", "name": "sub", "codec": "h264", "width": 640, "height": 360,
                      "frame_rate": 15, "bit_rate_bps": None, "audio": None, "path": "/onvif2"}],
        "ptz": True, "suggested": {"main": "p0", "sub": "p1"}})
    response = hub.post(f"{API}/cameras/probe", json={"connection": {"address": "192.0.2.23", "username": "admin",
                                                                     "password": SECRET}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["suggested"] == {"main": "p0", "sub": "p1"}
    assert body["capabilities"] == {"ptz": True, "zoom": False, "presets": False, "audio": True}
    assert SECRET not in response.text
    storage.answers[("POST", "/v1/cameras/test")] = (200, {"ok": True, "mode": "restreamer", "codec": "h264",
                                                           "width": 640, "height": 360, "audio": None,
                                                           "duration_ms": 2100})
    response = hub.post(f"{API}/cameras/test", json={"node_id": "storage-test", "camera_id": "cam01"})
    assert response.status_code == 200, response.text
    assert response.json() == {"node_id": "storage-test", "ok": True, "duration_ms": 2100, "codec": "h264",
                               "width": 640, "height": 360}
    assert storage.writes[-1]["body"] == {"camera_id": "cam01"}


def test_probe_discover_and_test_are_audited_with_what_they_reached(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {"profiles": [], "ptz": False, "suggested": {}})
    storage.answers[("POST", "/v1/cameras/discover")] = (200, DISCOVERY)
    storage.answers[("POST", "/v1/cameras/test")] = (200, {"ok": False, "failure": {"code": "stream_unreadable"}})
    assert hub.post(f"{API}/cameras/probe", json={"connection": {"address": "192.0.2.23", "username": "admin",
                                                                 "password": SECRET}}).status_code == 200
    assert hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.24"}).status_code == 200
    assert hub.post(f"{API}/cameras/test", json={"node_id": "storage-test", "camera_id": "cam01"}).status_code == 200
    entries = {e["action"]: e for e in hub.get(f"{API}/audit?limit=200").json()["entries"]
               if e["action"] in ("camera.probe", "camera.discover", "camera.test")}
    assert set(entries) == {"camera.probe", "camera.discover", "camera.test"}
    assert entries["camera.probe"]["target"] == {"type": "address", "id": "192.0.2.23"}
    assert entries["camera.discover"]["target"] == {"type": "address", "id": "192.0.2.24"}
    assert entries["camera.test"]["target"] == {"type": "camera", "id": "cam01"}
    assert entries["camera.test"]["outcome"] == "failure"   # the stream did not open
    assert entries["camera.probe"]["outcome"] == "success"
    assert SECRET not in hub.get(f"{API}/audit?limit=200").text


def test_viewers_cannot_manage_cameras(hub, storage):
    created = hub.post(f"{API}/users", json={"user_name": "viewer1", "email": "v@example.org", "roles": ["viewer"],
                                             "initial_password": "initial password 1"})
    assert created.status_code == 201, created.text
    viewer = Browser(TestClient(hub.app, base_url=ORIGIN))
    assert viewer.sign_in("viewer1", "initial password 1").status_code == 200
    changed = viewer.request("PUT", f"{API}/me/password", json={"current_password": "initial password 1",
                                                                "new_password": "a new viewer password 2"})
    assert changed.status_code in (200, 204), changed.text
    assert viewer.sign_in("viewer1", "a new viewer password 2").status_code == 200
    assert viewer.post(f"{API}/cameras", json=create_body()).status_code == 403
    assert viewer.post(f"{API}/cameras/probe", json={"camera_id": "cam01"}).status_code == 403
    assert storage.writes == []


def test_a_camera_the_node_already_has_is_listed_so_it_can_be_removed(hub, storage):
    """An earlier create reached the node and its answer was lost: the retry must not dead-end."""
    storage.answers[("POST", "/v1/cameras")] = (409, {"code": "camera_exists", "message": "exists", "request_id": "x"})
    response = hub.post(f"{API}/cameras", json=create_body())
    assert response.status_code == 409 and response.json()["code"] == "camera_exists"
    assert "cam03" in [c["id"] for c in hub.get(f"{API}/cameras").json()["cameras"]]
    assert SECRET not in hub_db_text(hub)
    storage.answers[("DELETE", "/v1/cameras/cam03")] = (200, {"camera_id": "cam03", "removed": True})
    assert hub.delete(f"{API}/cameras/cam03?keep_footage=true").status_code == 200
    assert "cam03" not in [c["id"] for c in hub.get(f"{API}/cameras").json()["cameras"]]


def test_a_malformed_probe_or_test_answer_is_not_a_crash(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {"profiles": ["x", {"codec": "h264", "width": 1, "height": 1},
                                                                        {"token": "t1", "codec": "h264", "width": 640,
                                                                         "height": 360}], "suggested": "main"})
    probe = hub.post(f"{API}/cameras/probe", json={"camera_id": "cam01"})
    assert probe.status_code == 200 and [p["token"] for p in probe.json()["profiles"]] == ["t1"]
    storage.answers[("POST", "/v1/cameras/test")] = (200, {"ok": False, "failure": "broken"})
    tested = hub.post(f"{API}/cameras/test", json={"camera_id": "cam01", "node_id": "storage-test"})
    assert tested.status_code == 200 and tested.json()["ok"] is False and "failure" not in tested.json()


DISCOVERY = {"address": "192.0.2.23", "onvif_port": 5000, "ports": [
    {"port": 80, "protocol": "http", "function": "web interface or ONVIF device service", "detail": "nginx"},
    {"port": 554, "protocol": "rtsp", "function": "RTSP stream control", "detail": "RTSP/1.0 200 OK"},
    {"port": 5000, "protocol": "onvif", "function": "ONVIF device service", "detail": ""}]}


def test_discover_is_admin_only(hub, storage):
    created = hub.post(f"{API}/users", json={"user_name": "viewer2", "email": "v2@example.org", "roles": ["viewer"],
                                             "initial_password": "initial password 2"})
    assert created.status_code == 201, created.text
    viewer = Browser(TestClient(hub.app, base_url=ORIGIN))
    assert viewer.sign_in("viewer2", "initial password 2").status_code == 200
    changed = viewer.request("PUT", f"{API}/me/password", json={"current_password": "initial password 2",
                                                                "new_password": "a new viewer password 3"})
    assert changed.status_code in (200, 204), changed.text
    assert viewer.sign_in("viewer2", "a new viewer password 3").status_code == 200
    assert viewer.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"}).status_code == 403
    assert storage.writes == []


def test_discover_needs_a_recent_sign_in(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (200, DISCOVERY)
    with closing(sqlite3.connect(hub.config.data_dir / "hub.sqlite3")) as db:
        db.execute("UPDATE sessions SET recent_until = 0")
        db.commit()
    stale = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"})
    assert stale.status_code == 403 and stale.json()["code"] == "recent_sign_in_required"
    assert storage.writes == []
    assert hub.post(f"{API}/session/reauth", json={"password": PASSWORD}).status_code == 200
    assert hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"}).status_code == 200


def test_discover_forwards_a_bare_host_and_passes_the_answer_through(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (200, DISCOVERY)
    response = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"})
    assert response.status_code == 200, response.text
    assert response.json() == DISCOVERY
    assert storage.writes[-1] == {"method": "POST", "path": "/v1/cameras/discover",
                                  "body": {"address": "192.0.2.23"}}


def test_discover_accepts_host_and_port_and_refuses_a_login(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (200, {"address": "192.0.2.23:554", "onvif_port": None,
                                                              "ports": []})
    assert hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23:554"}).status_code == 200
    assert storage.writes[-1]["body"] == {"address": "192.0.2.23:554"}
    refused = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23", "username": "admin",
                                                        "password": "not needed"})
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    assert [w["path"] for w in storage.writes].count("/v1/cameras/discover") == 1


def test_discover_drops_malformed_port_entries(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (200, {"address": "192.0.2.23", "onvif_port": True, "ports": [
        {"port": True, "protocol": "rtsp", "function": "x", "detail": ""},
        {"port": 70000, "protocol": "rtsp", "function": "x", "detail": ""},
        {"port": 8554, "protocol": "ftp", "function": "x", "detail": ""},
        "554",
        {"port": 554, "protocol": "rtsp", "function": "RTSP stream control", "detail": "d" * 300}]})
    body = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"}).json()
    assert body["onvif_port"] is None
    assert [(p["port"], p["protocol"]) for p in body["ports"]] == [(554, "rtsp")]
    assert len(body["ports"][0]["detail"]) == 120


def test_discover_answer_that_is_not_an_object_is_an_error(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (200, [])
    response = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"})
    assert response.status_code == 503 and response.json()["code"] == "node_error"


def test_node_discover_refusal_keeps_its_code(hub, storage):
    storage.answers[("POST", "/v1/cameras/discover")] = (422, {"code": "invalid_address", "message": "bad",
                                                              "request_id": "x"})
    response = hub.post(f"{API}/cameras/discover", json={"address": "192.0.2.23"})
    assert response.status_code == 422 and response.json()["code"] == "invalid_address"


def test_probe_of_a_bare_host_carries_the_discovery_and_a_host_port_has_none(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {"profiles": [], "ptz": False, "suggested": {},
                                                           "discovery": DISCOVERY})
    bare = hub.post(f"{API}/cameras/probe", json={"connection": {"address": "192.0.2.23", "username": "admin",
                                                                 "password": SECRET}})
    assert bare.status_code == 200, bare.text
    assert bare.json()["discovery"] == DISCOVERY
    assert storage.writes[-1]["body"]["address"] == "192.0.2.23"
    assert SECRET not in bare.text
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {"profiles": [], "ptz": False, "suggested": {},
                                                           "discovery": None})
    ported = hub.post(f"{API}/cameras/probe", json={"connection": {"address": "192.0.2.23:5000", "username": "admin",
                                                                   "password": SECRET}})
    assert ported.json()["discovery"] is None
    assert storage.writes[-1]["body"]["address"] == "192.0.2.23:5000"


def test_probe_without_an_onvif_port_is_the_nodes_422(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (422, {"code": "onvif_port_not_found", "message": "no ONVIF port",
                                                           "request_id": "x"})
    response = hub.post(f"{API}/cameras/probe", json={"connection": {"address": "192.0.2.23", "username": "admin",
                                                                     "password": SECRET}})
    assert response.status_code == 422 and response.json()["code"] == "onvif_port_not_found"


def test_a_bare_host_is_forwarded_unchanged_on_create_and_patch(hub, storage):
    storage.answers[("POST", "/v1/cameras")] = (400, {"code": "port_required", "message": "give host:port",
                                                      "request_id": "x"})
    created = hub.post(f"{API}/cameras", json=create_body())
    assert created.status_code == 207, created.text
    node = created.json()["nodes"][0]
    assert node["outcome"] == "refused" and node["code"] == "port_required"
    assert storage.writes[-1]["body"]["address"] == "192.0.2.23"
    assert hub.get(f"{API}/cameras/cam03").status_code == 404

    storage.answers[("PATCH", "/v1/cameras/cam01")] = (400, {"code": "port_required", "message": "give host:port",
                                                            "request_id": "x"})
    patched = hub.request("PATCH", f"{API}/cameras/cam01", json={"address": "192.0.2.23"})
    assert patched.status_code == 400 and patched.json()["code"] == "port_required"
    assert storage.writes[-1] == {"method": "PATCH", "path": "/v1/cameras/cam01", "body": {"address": "192.0.2.23"}}


def test_probe_suggestions_use_the_canonical_profile_names(hub, storage):
    storage.answers[("POST", "/v1/cameras/probe")] = (200, {"profiles": [], "ptz": False,
                                                            "suggested": {"main": "p0", "sub": "p1"}})
    body = hub.post(f"{API}/cameras/probe", json={"camera_id": "cam01"}).json()
    assert set(body["suggested"]) == {"main", "sub"}


@pytest.mark.parametrize("given,stored", [("primary", "main"), ("secondary", "sub"), ("main", "main"), ("sub", "sub")])
def test_profile_aliases_are_accepted_and_stored_canonically(hub, storage, given, stored):
    storage.answers[("PATCH", "/v1/cameras/cam01")] = (200, {"camera": node_camera("cam01", stored),
                                                             "applied": APPLIED})
    response = hub.request("PATCH", f"{API}/cameras/cam01", json={"storage_profile": given})
    assert response.status_code == 200, response.text
    assert storage.writes[-1]["body"] == {"profile": stored}
    assert response.json()["storage_profile"] == stored
    storage.answers[("POST", "/v1/cameras")] = (201, {"camera": node_camera(profile=stored), "applied": APPLIED})
    created = hub.post(f"{API}/cameras", json=create_body(storage={"node_id": "storage-test", "profile": given}))
    assert created.status_code == 201, created.text
    assert storage.writes[-1]["body"]["profile"] == stored
    assert created.json()["camera"]["storage_profile"] == stored


def test_an_unknown_profile_name_is_refused(hub, storage):
    writes = len(storage.writes)
    refused = hub.request("PATCH", f"{API}/cameras/cam01", json={"storage_profile": "tertiary"})
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_request"
    created = hub.post(f"{API}/cameras", json=create_body(storage={"node_id": "storage-test", "profile": "high"}))
    assert created.status_code == 400 and created.json()["code"] == "invalid_request"
    assert len(storage.writes) == writes
