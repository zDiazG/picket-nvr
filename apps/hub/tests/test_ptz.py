"""PTZ from the browser to the storage node (ADR-0030): access, forwarding, errors, audit and limits.

The node is the stub of tests/harness/stub_storage.py over real mutual TLS; what it received is
asserted, so a refused request is proved to have sent the node nothing.
"""

import re
import uuid

import httpx
import pytest

from picket_hub import ptz as ptz_module
from tests.conftest import Browser

API = "/api/v1"
NODE_PTZ = ("POST", "/v1/ptz/cam01")
CAPS = {"ptz": True, "zoom": True, "presets": True}
USER_PASSWORD = "viewer password 1"


def command(**fields) -> dict:
    return {"command_id": str(uuid.uuid4()), "action": "move", "pan": 0.5, "duration_ms": 800, **fields}


def accepted(body: dict, outcome: str = "accepted") -> tuple[int, dict]:
    return 202, {"command_id": body["command_id"], "outcome": outcome}


def node_calls(storage, *, include_lease_stops: bool = False, include_envelope: bool = False) -> list[dict]:
    calls = [w for w in storage.writes if w["path"].startswith("/v1/ptz/")]
    if not include_lease_stops:
        calls = [w for w in calls if not (w["body"].get("action") == "stop"
                                          and w["body"].get("sequence") == 1)]
    if include_envelope:
        return calls
    return [{**call, "body": {k: v for k, v in call["body"].items()
                               if k not in ("lease_id", "sequence")}} for call in calls]


def audit(hub, action: str | None = None) -> list[dict]:
    entries = hub.get(f"{API}/audit?limit=200").json()["entries"]
    return [e for e in entries if e["action"].startswith("ptz.") and (action is None or e["action"] == action)]


class Other(Browser):
    """A second user on the admin's test client, with a cookie jar of its own. A second TestClient
    would run on another event loop than the hub's pooled node connections."""

    def __init__(self, client) -> None:
        super().__init__(client)
        self.jar = httpx.Cookies()

    def request(self, *args, **kwargs):
        saved, self.client.cookies = self.client.cookies, self.jar
        try:
            return super().request(*args, **kwargs)
        finally:
            self.jar, self.client.cookies = self.client.cookies, saved


def with_ptz_envelope(browser: Browser, storage) -> Browser:
    original_post = browser.post
    state = {"lease_id": None, "sequence": 0}
    browser.ptz_raw_post = original_post

    def post(url, **kwargs):
        if url.endswith("/ptz") and isinstance(kwargs.get("json"), dict):
            if state["lease_id"] is None:
                base = url[:-4]
                previous = storage.answers.get(NODE_PTZ)
                storage.answers[NODE_PTZ] = (202, {"outcome": "accepted"})
                response = original_post(f"{base}/ptz/control", json={})
                if previous is None:
                    storage.answers.pop(NODE_PTZ, None)
                else:
                    storage.answers[NODE_PTZ] = previous
                if response.status_code == 201:
                    state["lease_id"] = response.json()["lease_id"]
                    state["sequence"] = response.json()["sequence"]
                elif response.status_code in (403, 404):
                    kwargs["json"] = {**kwargs["json"], "lease_id": str(uuid.uuid4()), "sequence": 2}
                    return original_post(url, **kwargs)
                else:
                    raise AssertionError(f"control lease setup failed: {response.status_code} {response.text}")
            state["sequence"] += 1
            kwargs["json"] = {**kwargs["json"], "lease_id": state["lease_id"], "sequence": state["sequence"]}
        return original_post(url, **kwargs)

    browser.post = post
    return browser


def user(hub, name: str, actions: tuple[str, ...]) -> Browser:
    """A signed-in viewer holding `actions` on cam01."""
    state = hub.app.state.hub
    state.accounts.create_user(name, USER_PASSWORD, "viewer")
    if actions:
        state.accounts.grant(name, "cam01", actions)
    browser = Other(hub.client)
    assert browser.sign_in(name, USER_PASSWORD).status_code == 200
    browser.ptz_storage = hub.ptz_storage
    return with_ptz_envelope(browser, browser.ptz_storage)


@pytest.fixture
def ptz(hub, storage):
    storage.get_answers["/v1/cameras"] = (200, {"cameras": [{"id": "cam01", "name": "Front door", "profile": "main",
                                                             "vendor": "generic", "managed": False,
                                                             "credential_set": True, "capabilities": CAPS}]})
    clock = [1000.0]
    router = hub.app.state.hub.ptz
    storage.answers[NODE_PTZ] = (202, {"outcome": "accepted"})
    router.now = router.burst.now = router.sustained.now = router.lists.now = lambda: clock[0]
    hub.clock = clock
    hub.ptz_storage = storage
    return with_ptz_envelope(hub, storage)


class TestCapabilities:
    def test_camera_bodies_carry_what_the_node_reports(self, ptz, storage):
        first = ptz.get(f"{API}/cameras/cam01").json()
        assert first["capabilities"] == CAPS
        assert ptz.get(f"{API}/cameras/cam02").json()["capabilities"] == {"ptz": False, "zoom": False, "presets": False}
        assert [c["capabilities"]["ptz"] for c in ptz.get(f"{API}/cameras").json()["cameras"]] == [True, False]
        assert [r["path"] for r in storage.requests].count("/v1/cameras") == 1, "the node's list is cached"

    def test_a_node_that_does_not_answer_reads_false_and_a_late_answer_is_picked_up(self, ptz, storage):
        del storage.get_answers["/v1/cameras"]
        assert ptz.get(f"{API}/cameras/cam01").json()["capabilities"] == {"ptz": False, "zoom": False, "presets": False}
        storage.get_answers["/v1/cameras"] = (200, {"cameras": [{"id": "cam01", "capabilities": {"ptz": True}}]})
        ptz.clock[0] += 11
        assert ptz.get(f"{API}/cameras/cam01").json()["capabilities"] == {"ptz": True, "zoom": False, "presets": False}

    def test_the_admin_body_carries_the_ptz_profile_the_node_stores(self, ptz, storage):
        storage.get_answers["/v1/cameras"] = (200, {"cameras": [
            {"id": "cam01", "capabilities": CAPS, "ptz_profile": "timed-step-ptz"},
            {"id": "cam02", "capabilities": CAPS, "ptz_profile": "some-other-profile"}]})
        assert ptz.get(f"{API}/cameras/cam01").json()["ptz_profile"] == "timed-step-ptz"
        assert "ptz_profile" not in ptz.get(f"{API}/cameras/cam02").json(), "an unknown name is not passed on"

    def test_only_true_booleans_count(self, ptz, storage):
        storage.get_answers["/v1/cameras"] = (200, {"cameras": [
            {"id": "cam01", "capabilities": {"ptz": "yes", "zoom": 1, "presets": True}}, "junk", {"id": 7}]})
        assert ptz.get(f"{API}/cameras/cam01").json()["capabilities"] == {"ptz": False, "zoom": False, "presets": True}


class TestAccess:
    def test_a_camera_the_caller_cannot_see_is_404_and_sends_nothing(self, ptz, storage):
        stranger = user(ptz, "stranger", ())
        assert stranger.post(f"{API}/cameras/cam01/ptz", json=command()).status_code == 404
        assert stranger.get(f"{API}/cameras/cam01/presets").status_code == 404
        assert ptz.post(f"{API}/cameras/cam99/ptz", json=command()).status_code == 404
        assert node_calls(storage) == []

    def test_a_visible_camera_without_the_grant_is_403(self, ptz, storage):
        watcher = user(ptz, "watcher", ("view_live", "view_archive"))
        for response in (watcher.post(f"{API}/cameras/cam01/ptz", json=command()),
                         watcher.get(f"{API}/cameras/cam01/presets")):
            assert response.status_code == 403 and response.json()["code"] == "forbidden"
        assert node_calls(storage) == [] and not any(r["path"].startswith("/v1/ptz") for r in storage.requests)

    def test_the_grant_and_the_admin_role_allow_it(self, ptz, storage):
        operator = user(ptz, "operator1", ("ptz",))
        for browser in (operator, ptz):
            body = command()
            storage.answers[NODE_PTZ] = accepted(body)
            assert browser.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202
        assert len(node_calls(storage)) == 2
        assert ptz.get(f"{API}/cameras/cam01").json()["actions"] == ["view_live", "view_archive", "ptz", "export", "review"]
        assert operator.get(f"{API}/cameras/cam01").json()["actions"] == ["ptz"]

    def test_a_session_and_the_csrf_token_are_required(self, ptz, storage):
        anonymous = Other(ptz.client)
        assert anonymous.post(f"{API}/cameras/cam01/ptz", json=command()).status_code == 401
        assert anonymous.get(f"{API}/cameras/cam01/presets").status_code == 401
        refused = ptz.post(f"{API}/cameras/cam01/ptz", json=command(), csrf=False)
        assert refused.status_code == 403 and refused.json()["code"] == "csrf_failed"
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=command(), origin="https://elsewhere.test").status_code == 403
        assert node_calls(storage) == []

    def test_removing_the_grant_stops_the_pad_at_once(self, ptz, storage):
        operator = user(ptz, "operator2", ("ptz",))
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        assert operator.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202
        with ptz.app.state.hub.db.connect() as db:
            db.execute("DELETE FROM grants")
        assert operator.post(f"{API}/cameras/cam01/ptz", json=command()).status_code == 404
        assert len(node_calls(storage)) == 1


class TestCommands:
    def test_a_move_reaches_the_node_with_exactly_its_fields(self, ptz, storage):
        body = command(pan=-0.25, tilt=1, zoom=0.5, duration_ms=1200)
        storage.answers[NODE_PTZ] = accepted(body)
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=body)
        assert response.status_code == 202
        assert response.json() == {"command_id": body["command_id"], "outcome": "accepted"}
        (call,) = node_calls(storage)
        assert call["body"] == {"command_id": body["command_id"], "action": "move", "pan": -0.25, "tilt": 1.0,
                                "zoom": 0.5, "duration_ms": 1200}

    def test_stop_and_preset_recall_send_only_what_they_need(self, ptz, storage):
        stop = {"command_id": str(uuid.uuid4()), "action": "stop", "pan": 1, "duration_ms": 5}
        storage.answers[NODE_PTZ] = accepted(stop)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=stop).status_code == 202
        recall = {"command_id": str(uuid.uuid4()), "action": "recall_preset", "preset_id": "3"}
        storage.answers[NODE_PTZ] = accepted(recall)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=recall).status_code == 202
        sent = [c["body"] for c in node_calls(storage)]
        assert sent == [{"command_id": stop["command_id"], "action": "stop"},
                        {"command_id": recall["command_id"], "action": "recall_preset", "preset_id": "3"}]

    @pytest.mark.parametrize("body", [
        {"action": "move", "pan": 0.5, "duration_ms": 800},                                    # no id
        {"command_id": "nope", "action": "stop"},
        {"command_id": str(uuid.uuid4()), "action": "spin"},
        {"command_id": str(uuid.uuid4()), "action": "move", "pan": 1.5, "duration_ms": 800},
        {"command_id": str(uuid.uuid4()), "action": "move", "pan": "left", "duration_ms": 800},
        {"command_id": str(uuid.uuid4()), "action": "move", "pan": 0.5},                       # no duration
        {"command_id": str(uuid.uuid4()), "action": "move", "pan": 0.5, "duration_ms": 5001},
        {"command_id": str(uuid.uuid4()), "action": "move", "pan": 0.5, "duration_ms": 0},
        {"command_id": str(uuid.uuid4()), "action": "recall_preset"},
        {"command_id": str(uuid.uuid4()), "action": "recall_preset", "preset_id": "../etc"},
        {"command_id": str(uuid.uuid4()), "action": "stop", "speed": 1},
    ])
    def test_a_malformed_command_is_400_and_never_forwarded(self, ptz, storage, body):
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=body)
        assert response.status_code == 400 and response.json()["code"] == "invalid_request"
        assert node_calls(storage) == []

    def test_a_move_without_movement_is_refused_here(self, ptz, storage):
        for fields in ({"pan": 0}, {"pan": 0, "tilt": 0, "zoom": 0}):
            response = ptz.post(f"{API}/cameras/cam01/ptz", json=command(**fields))
            assert response.status_code == 400 and response.json()["code"] == "no_movement"
        no_axis = {"command_id": str(uuid.uuid4()), "action": "move", "duration_ms": 500}
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=no_axis).json()["code"] == "no_movement"
        assert node_calls(storage) == []

    def test_a_duplicate_is_reported_by_the_node_and_not_audited_twice(self, ptz, storage):
        body = command()
        storage.answers[NODE_PTZ] = accepted(body, "duplicate")
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=body)
        assert response.status_code == 202 and response.json()["outcome"] == "duplicate"
        assert audit(ptz, "ptz.move") == []

    @pytest.mark.parametrize("status", [500, 503])
    def test_a_node_server_error_is_502_node_error_not_unreachable(self, ptz, storage, status):
        storage.answers[NODE_PTZ] = (status, {"code": "internal", "message": "boom", "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 502 and response.json()["code"] == "node_error"

    def test_an_unreadable_node_answer_is_not_passed_on(self, ptz, storage):
        storage.answers[NODE_PTZ] = (202, {"outcome": "teleported"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 502 and response.json()["code"] == "node_error"


class TestNodeErrors:
    @pytest.mark.parametrize("status, code, expected", [
        (409, "ptz_unsupported", 409), (409, "zoom_unsupported", 409), (409, "presets_unsupported", 409),
        (409, "ptz_busy", 409), (404, "preset_not_found", 404), (404, "not_found", 404),
        (400, "invalid_field", 400), (400, "no_movement", 400), (400, "weird", 400),
    ])
    def test_the_nodes_refusal_keeps_its_code(self, ptz, storage, status, code, expected):
        storage.answers[NODE_PTZ] = (status, {"code": code, "message": "the camera has no such thing",
                                              "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == expected
        wanted = "invalid_request" if code == "weird" else code
        assert response.json()["code"] == wanted

    def test_a_camera_without_ptz_on_the_node_is_409_ptz_unsupported_without_retry_after(self, ptz, storage):
        storage.answers[NODE_PTZ] = (409, {"code": "ptz_unsupported", "message": "the camera reports no PTZ",
                                           "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 409 and response.json()["code"] == "ptz_unsupported"
        assert response.headers.get("retry-after") is None

    def test_a_camera_the_node_cannot_reach_is_503_ptz_unavailable_with_retry_after(self, ptz, storage):
        storage.answers[NODE_PTZ] = (503, {"code": "ptz_unavailable", "message": "no answer", "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 503 and response.json()["code"] == "ptz_unavailable"
        assert response.headers["retry-after"] == "5"

    def test_a_node_that_refuses_the_hub_is_502_node_error(self, ptz, storage):
        storage.answers[NODE_PTZ] = (403, {"code": "forbidden", "message": "role", "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 502 and response.json()["code"] == "node_error"

    def test_a_node_that_is_down_is_503_node_unreachable(self, ptz, storage):
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202   # takes the control lease
        storage.stop()
        for response in (ptz.post(f"{API}/cameras/cam01/ptz", json=command()), ptz.get(f"{API}/cameras/cam01/presets")):
            assert response.status_code == 503 and response.json()["code"] == "node_unreachable"
            assert "127.0.0.1" not in response.text

    def test_a_node_that_does_not_answer_in_time_is_504_node_timeout(self, ptz, storage, monkeypatch):
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202   # takes the control lease
        monkeypatch.setattr(ptz_module, "NODE_SECONDS", 0.2)
        storage.delays[NODE_PTZ] = 1.0
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 504 and response.json()["code"] == "node_timeout"
        assert response.headers.get("retry-after") is None
        assert "127.0.0.1" not in response.text
        assert node_calls(storage)[-1]["body"]["action"] == "move", "the node received the command before the timeout"

    def test_a_refused_start_is_audited_as_a_failure_once(self, ptz, storage):
        storage.answers[NODE_PTZ] = (409, {"code": "ptz_unsupported", "message": "no", "request_id": "x"})
        for _ in range(3):
            ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        rows = audit(ptz, "ptz.move")
        assert [r["outcome"] for r in rows] == ["failure", "failure", "failure"]   # nothing moved, so each try is a start


class TestPresets:
    def test_presets_are_listed_and_cleaned(self, ptz, storage):
        storage.get_answers["/v1/ptz/cam01/presets"] = (200, {"presets": [
            {"id": "1", "name": "Gate"}, {"id": "2", "name": "x" * 300}, {"id": "bad id", "name": "no"},
            {"id": "3"}, "junk"]})
        response = ptz.get(f"{API}/cameras/cam01/presets")
        assert response.status_code == 200
        assert response.json() == {"presets": [{"id": "1", "name": "Gate"}, {"id": "2", "name": "x" * 100},
                                               {"id": "3", "name": "3"}]}

    def test_a_camera_without_presets_says_so(self, ptz, storage):
        storage.get_answers["/v1/ptz/cam01/presets"] = (409, {"code": "presets_unsupported", "message": "no",
                                                              "request_id": "x"})
        response = ptz.get(f"{API}/cameras/cam01/presets")
        assert response.status_code == 409 and response.json()["code"] == "presets_unsupported"

    def test_recalling_a_preset_is_audited_each_time(self, ptz, storage):
        recall = {"command_id": str(uuid.uuid4()), "action": "recall_preset", "preset_id": "2"}
        storage.answers[NODE_PTZ] = accepted(recall)
        ptz.post(f"{API}/cameras/cam01/ptz", json=recall)
        recall = {**recall, "command_id": str(uuid.uuid4())}
        storage.answers[NODE_PTZ] = accepted(recall)
        ptz.post(f"{API}/cameras/cam01/ptz", json=recall)
        assert len(audit(ptz, "ptz.preset")) == 2

    def test_a_recall_on_a_camera_without_presets_is_409_presets_unsupported_not_503(self, ptz, storage):
        recall = {"command_id": str(uuid.uuid4()), "action": "recall_preset", "preset_id": "2"}
        storage.answers[NODE_PTZ] = (409, {"code": "presets_unsupported", "message": "the camera reports no presets",
                                           "request_id": "x"})
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=recall)
        assert response.status_code == 409 and response.json()["code"] == "presets_unsupported"
        assert response.headers.get("retry-after") is None


class TestPresetWrites:
    CREATE = ("POST", "/v1/ptz/cam01/presets")
    PRESETS = f"{API}/cameras/cam01/presets"

    def node_writes(self, storage, method: str, path: str) -> list[dict]:
        return [w for w in storage.writes if w["method"] == method and w["path"] == path]

    def test_a_saved_preset_reaches_the_node_and_is_audited(self, ptz, storage):
        storage.answers[self.CREATE] = (201, {"id": "4", "name": "Gate"})
        response = ptz.post(self.PRESETS, json={"name": "  Gate  "})
        assert response.status_code == 201 and response.json() == {"id": "4", "name": "Gate"}
        assert self.node_writes(storage, *self.CREATE)[-1]["body"] == {"name": "Gate"}
        rows = audit(ptz, "ptz.preset_create")
        assert [r["outcome"] for r in rows] == ["success"]
        assert rows[0]["target"] == {"type": "camera", "id": "cam01"}

    def test_a_token_in_the_request_is_passed_on(self, ptz, storage):
        storage.answers[self.CREATE] = (201, {"id": "2", "name": "Door"})
        assert ptz.post(self.PRESETS, json={"name": "Door", "preset_id": "2"}).status_code == 201
        assert self.node_writes(storage, *self.CREATE)[-1]["body"] == {"name": "Door", "preset_id": "2"}

    @pytest.mark.parametrize("body", [
        {"name": ""}, {"name": "   "}, {"name": "x" * 101}, {}, {"name": 5},
        {"name": "ok", "preset_id": "bad.id"}, {"name": "ok", "extra": True},
    ])
    def test_a_malformed_save_is_400_and_never_forwarded(self, ptz, storage, body):
        response = ptz.post(self.PRESETS, json=body)
        assert response.status_code == 400 and response.json()["code"] == "invalid_request"
        assert self.node_writes(storage, *self.CREATE) == []

    def test_the_node_refusal_keeps_its_code_and_is_audited_as_a_failure(self, ptz, storage):
        storage.answers[self.CREATE] = (409, {"code": "presets_full", "message": "the camera is full",
                                              "request_id": "x"})
        response = ptz.post(self.PRESETS, json={"name": "Gate"})
        assert response.status_code == 409 and response.json()["code"] == "presets_full"
        assert [r["outcome"] for r in audit(ptz, "ptz.preset_create")] == ["failure"]

    def test_a_removed_preset_reaches_the_node_and_is_audited(self, ptz, storage):
        storage.answers[("DELETE", "/v1/ptz/cam01/presets/2")] = (200, {"id": "2"})
        response = ptz.delete(f"{self.PRESETS}/2")
        assert response.status_code == 204
        assert len(self.node_writes(storage, "DELETE", "/v1/ptz/cam01/presets/2")) == 1
        assert [r["outcome"] for r in audit(ptz, "ptz.preset_delete")] == ["success"]

    def test_a_removal_of_an_unknown_preset_keeps_the_node_code(self, ptz, storage):
        storage.answers[("DELETE", "/v1/ptz/cam01/presets/9")] = (404, {"code": "preset_not_found",
                                                                       "message": "no", "request_id": "x"})
        response = ptz.delete(f"{self.PRESETS}/9")
        assert response.status_code == 404 and response.json()["code"] == "preset_not_found"
        assert [r["outcome"] for r in audit(ptz, "ptz.preset_delete")] == ["failure"]

    def test_a_malformed_preset_id_is_404_and_nothing_is_sent(self, ptz, storage):
        response = ptz.delete(f"{self.PRESETS}/bad.id")
        assert response.status_code == 404 and response.json()["code"] == "preset_not_found"
        assert self.node_writes(storage, "DELETE", "/v1/ptz/cam01/presets/bad.id") == []

    def test_access_is_the_same_as_for_recall(self, ptz, storage):
        stranger = user(ptz, "stranger2", ())
        watcher = user(ptz, "watcher2", ("view_live", "view_archive"))
        assert stranger.post(self.PRESETS, json={"name": "Gate"}).status_code == 404
        assert stranger.delete(f"{self.PRESETS}/2").status_code == 404
        assert watcher.post(self.PRESETS, json={"name": "Gate"}).status_code == 403
        assert watcher.delete(f"{self.PRESETS}/2").status_code == 403
        assert not any(r["path"].startswith("/v1/ptz/cam01/presets") for r in storage.requests)

    def test_a_user_with_the_grant_may_save_and_remove(self, ptz, storage):
        operator = user(ptz, "operator5", ("ptz",))
        storage.answers[self.CREATE] = (201, {"id": "5", "name": "Pier"})
        storage.answers[("DELETE", "/v1/ptz/cam01/presets/5")] = (200, {"id": "5"})
        assert operator.post(self.PRESETS, json={"name": "Pier"}).status_code == 201
        assert operator.delete(f"{self.PRESETS}/5").status_code == 204
        assert [r["actor"]["user_name"] for r in audit(ptz, "ptz.preset_create")] == ["operator5"]

    def test_a_node_that_is_down_is_503_and_audited(self, ptz, storage):
        storage.stop()
        response = ptz.post(self.PRESETS, json={"name": "Gate"})
        assert response.status_code == 503 and response.json()["code"] == "node_unreachable"
        assert "127.0.0.1" not in response.text
        assert [r["outcome"] for r in audit(ptz, "ptz.preset_create")] == ["failure"]

    def test_saves_are_rate_limited_like_recall(self, ptz, storage):
        operator = user(ptz, "operator6", ("ptz",))
        storage.answers[self.CREATE] = (201, {"id": "6", "name": "Gate"})
        statuses = [operator.post(self.PRESETS, json={"name": "Gate"}).status_code for _ in range(12)]
        assert statuses == [201] * 10 + [429, 429]
        assert len(self.node_writes(storage, *self.CREATE)) == 10


class TestAudit:
    def send(self, hub, storage, **fields):
        body = command(**fields)
        storage.answers[NODE_PTZ] = accepted(body)
        response = hub.post(f"{API}/cameras/cam01/ptz", json=body)
        assert response.status_code == 202
        return response

    def test_one_row_per_movement_start_not_per_repeat(self, ptz, storage):
        for _ in range(4):               # a held pad repeats a move before the last one ends
            self.send(ptz, storage, duration_ms=1000)
            ptz.clock[0] += 0.9
        rows = audit(ptz, "ptz.move")
        assert len(rows) == 1 and rows[0]["outcome"] == "success"
        assert rows[0]["target"] == {"type": "camera", "id": "cam01"}
        assert rows[0]["actor"]["user_name"] == "owner"
        assert len(node_calls(storage)) == 4, "every repeat still reaches the camera"

    def test_a_pause_a_stop_or_a_second_user_starts_a_new_movement(self, ptz, storage):
        self.send(ptz, storage, duration_ms=1000)
        ptz.clock[0] += 5                 # the move ended long ago
        self.send(ptz, storage, duration_ms=1000)
        assert len(audit(ptz, "ptz.move")) == 2
        stop = {"command_id": str(uuid.uuid4()), "action": "stop"}
        storage.answers[NODE_PTZ] = accepted(stop)
        ptz.post(f"{API}/cameras/cam01/ptz", json=stop)
        self.send(ptz, storage, duration_ms=1000)
        assert len(audit(ptz, "ptz.move")) == 3 and len(audit(ptz, "ptz.stop")) == 2
        ptz.clock[0] += 16                # the admin's hold on the camera has ended
        operator = user(ptz, "operator3", ("ptz",))
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        operator.post(f"{API}/cameras/cam01/ptz", json=body)
        assert len(audit(ptz, "ptz.move")) == 4

    def test_a_slow_audit_write_delays_neither_the_first_press_nor_the_next(self, ptz, storage, monkeypatch):
        # The rows are written on a disk whose commit can take longer than the camera. A press must
        # reach the camera without waiting for the row of the command before it.
        accounts = ptz.app.state.hub.accounts
        write, order = accounts.audit, []

        def slow(action, *args, **kwargs):
            order.append((action, ptz.app.state.hub.ptz.command_lock("cam01").locked()))
            return write(action, *args, **kwargs)

        monkeypatch.setattr(accounts, "audit", slow)
        answered = []
        real_log = ptz_module.log.info
        monkeypatch.setattr(ptz_module.log, "info", lambda *a: (answered.append(len(order)), real_log(*a)))
        self.send(ptz, storage)
        assert [action for action, _ in order] == ["ptz.stop", "ptz.move"]
        assert answered == [0, 1], "each call finished before its own row was written"
        assert not any(locked for _, locked in order), "no row is written while the camera's command lock is held"
        assert len(audit(ptz, "ptz.move")) == 1 and len(audit(ptz, "ptz.stop")) == 1

    def test_the_audit_holds_no_command_content(self, ptz, storage):
        self.send(ptz, storage, pan=0.123456)
        assert "0.123456" not in ptz.get(f"{API}/audit").text


class TestControlLease:
    def test_newer_stop_rejects_a_delayed_older_move(self, ptz, storage):
        control = ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz/control", json={}).json()
        lease = control["lease_id"]
        stop = {"command_id": str(uuid.uuid4()), "action": "stop", "lease_id": lease,
                "sequence": control["sequence"] + 1}
        storage.answers[NODE_PTZ] = accepted(stop)
        assert ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz", json=stop).status_code == 202
        move = {**command(), "lease_id": lease, "sequence": 1}
        refused = ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz", json=move)
        assert refused.status_code == 409 and refused.json()["code"] == "stale_ptz_command"
        assert [call["body"]["action"] for call in node_calls(storage)] == ["stop"]

    def test_control_expires_and_reacquiring_stops_an_active_move(self, ptz, storage):
        control = ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz/control", json={}).json()
        lease = control["lease_id"]
        move = {**command(), "lease_id": lease, "sequence": control["sequence"] + 1}
        storage.answers[NODE_PTZ] = accepted(move)
        assert ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz", json=move).status_code == 202
        ptz.clock[0] += 31
        expired = ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz", json={**move, "sequence": move["sequence"] + 1})
        assert expired.status_code == 409 and expired.json()["code"] == "ptz_control_expired"
        refreshed = ptz.ptz_raw_post(f"{API}/cameras/cam01/ptz/control", json={})
        assert refreshed.status_code == 201 and refreshed.json()["lease_id"] != lease
        assert [call["body"]["action"] for call in node_calls(storage, include_lease_stops=True)] == [
            "stop", "move", "stop"]


class TestControlPriority:
    def take(self, browser) -> "httpx.Response":
        return browser.ptz_raw_post(f"{API}/cameras/cam01/ptz/control", json={})

    def move(self, browser, control: dict, storage, sequence: int | None = None) -> "httpx.Response":
        body = {**command(), "lease_id": control["lease_id"], "sequence": sequence or control["sequence"] + 1}
        storage.answers[NODE_PTZ] = accepted(body)
        return browser.ptz_raw_post(f"{API}/cameras/cam01/ptz", json=body)

    def test_a_viewer_waits_while_another_viewer_holds_the_camera_then_takes_it(self, ptz, storage):
        first, second = user(ptz, "viewer1", ("ptz",)), user(ptz, "viewer2", ("ptz",))
        control = self.take(first).json()
        assert self.move(first, control, storage).status_code == 202
        ptz.clock[0] += 10
        held = self.take(second)
        assert held.status_code == 409 and held.json()["code"] == "ptz_control_held"
        assert held.headers["Retry-After"] == "5"
        assert self.move(first, control, storage, control["sequence"] + 2).status_code == 202, \
            "a refused takeover leaves the holder in control"
        ptz.clock[0] += 16
        assert self.take(second).status_code == 201

    def test_an_admin_takes_a_held_camera_at_once_and_the_viewer_cannot_take_it_back(self, ptz, storage):
        viewer = user(ptz, "viewer3", ("ptz",))
        control = self.take(viewer).json()
        assert self.move(viewer, control, storage).status_code == 202
        assert self.take(ptz).status_code == 201, "an admin outranks a viewer"
        late = self.move(viewer, control, storage, control["sequence"] + 2)
        assert late.status_code == 409 and late.json()["code"] == "ptz_control_superseded"
        back = self.take(viewer)
        assert back.status_code == 409 and back.json()["code"] == "ptz_control_held"
        assert [c["body"]["action"] for c in node_calls(storage, include_lease_stops=True)] == ["stop", "move", "stop"]

    def test_the_same_user_in_another_tab_is_never_held(self, ptz, storage):
        control = self.take(ptz).json()
        assert self.move(ptz, control, storage).status_code == 202
        assert self.take(ptz).status_code == 201

    def test_a_closed_browser_frees_the_camera_without_any_cleanup(self, ptz, storage):
        viewer = user(ptz, "viewer4", ("ptz",))
        control = self.take(viewer).json()
        assert self.move(viewer, control, storage).status_code == 202
        other = user(ptz, "viewer5", ("ptz",))
        ptz.clock[0] += 15.5
        assert self.take(other).status_code == 201


class TestRateLimit:
    def test_a_burst_is_cut_off_with_retry_after_and_per_user(self, ptz, storage):
        operator = user(ptz, "operator4", ("ptz",))
        statuses = []
        for _ in range(12):
            body = command()
            storage.answers[NODE_PTZ] = accepted(body)
            statuses.append(operator.post(f"{API}/cameras/cam01/ptz", json=body))
        assert [r.status_code for r in statuses] == [202] * 10 + [429, 429]
        assert statuses[-1].json()["code"] == "too_many_requests" and statuses[-1].headers["retry-after"] == "1"
        assert len(node_calls(storage)) == 10
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202        # not shared
        ptz.clock[0] += 1.1
        body = command()
        storage.answers[NODE_PTZ] = accepted(body)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202        # the window slid

    def test_stop_bypasses_saturated_limits_but_still_requires_access(self, ptz, storage):
        for _ in range(100):
            body = command()
            storage.answers[NODE_PTZ] = accepted(body)
            assert ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code == 202
            ptz.clock[0] += 0.2
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=command()).status_code == 429
        stop = {"command_id": str(uuid.uuid4()), "action": "stop"}
        watcher = user(ptz, "stop_watcher", ("view_live",))
        assert watcher.post(f"{API}/cameras/cam01/ptz", json=stop).status_code == 403
        assert Other(ptz.client).post(f"{API}/cameras/cam01/ptz", json=stop).status_code == 401
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=stop, csrf=False).status_code == 403
        assert len(node_calls(storage)) == 100
        storage.answers[NODE_PTZ] = accepted(stop)
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=stop).status_code == 202
        assert node_calls(storage)[-1]["body"] == stop

    def test_a_long_run_is_capped_per_minute(self, ptz, storage):
        codes = []
        for _ in range(105):
            body = command()
            storage.answers[NODE_PTZ] = accepted(body)
            codes.append(ptz.post(f"{API}/cameras/cam01/ptz", json=body).status_code)
            ptz.clock[0] += 0.2
        assert codes[:100] == [202] * 100 and set(codes[100:]) == {429}

    def test_preset_lists_are_limited_too(self, ptz, storage):
        storage.get_answers["/v1/ptz/cam01/presets"] = (200, {"presets": []})
        codes = [ptz.get(f"{API}/cameras/cam01/presets").status_code for _ in range(11)]
        assert codes == [200] * 10 + [429]


def test_a_database_with_the_old_grant_check_is_rebuilt_and_keeps_its_grants(tmp_path):
    import sqlite3
    from contextlib import closing

    from picket_hub import db as db_module

    path = tmp_path / "hub.sqlite3"
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(db_module.SCHEMA + "".join(db_module.MIGRATIONS[n] for n in range(2, 6)))
        raw.execute("INSERT INTO users(id, user_name, display_name, password_hash, role, created_utc, status) "
                    "VALUES ('u1', 'old', NULL, 'x', 'viewer', '2026-11-01T00:00:00Z', 'active')")
        raw.execute("INSERT INTO grants VALUES ('u1', 'cam01', 'view_live')")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("INSERT INTO grants VALUES ('u1', 'cam01', 'ptz')")
        raw.execute("PRAGMA user_version = 5")
        raw.commit()
    database = db_module.Database(path)
    with database.connect() as conn:
        conn.execute("INSERT INTO grants VALUES ('u1', 'cam01', 'ptz')")
        rows = [tuple(r) for r in conn.execute("SELECT user_id, camera_id, action FROM grants ORDER BY action")]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION == 12
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO grants VALUES ('u1', 'cam01', 'operate')")
    assert rows == [("u1", "cam01", "ptz"), ("u1", "cam01", "view_live")]


class TestCallLog:
    """One INFO line per PTZ call. The lines carry the fields an operator needs to line a press up
    with the node's line, and never a lease, a session or a camera login."""

    def lines(self, caplog, action: str) -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "picket_hub.ptz" and f"action={action} " in r.getMessage()]

    def test_a_move_logs_one_line_with_the_request_id_the_node_received(self, ptz, storage, caplog):
        caplog.set_level("INFO", logger="picket_hub.ptz")
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command())
        assert response.status_code == 202
        (line,) = self.lines(caplog, "move")
        request_id = response.headers["X-Request-Id"]
        assert f"request={request_id} " in line
        assert "camera='cam01' request=" in line
        assert "outcome=accepted code=-" in line
        assert re.search(r" elapsed_ms=\d+$", line)
        index = max(i for i, w in enumerate(storage.writes) if w["path"] == "/v1/ptz/cam01")
        assert storage.write_request_ids[index] == request_id
        assert storage.writes[index]["body"]["lease_id"] not in "\n".join(r.getMessage() for r in caplog.records)

    def test_a_long_camera_id_is_cut_to_64_characters_in_the_log(self, ptz, storage, caplog):
        caplog.set_level("INFO", logger="picket_hub.ptz")
        response = ptz.post(f"{API}/cameras/{'c' * 200}/ptz", json=command())
        assert response.status_code == 404
        (line,) = self.lines(caplog, "move")
        assert f"camera='{'c' * 64}' " in line and "c" * 65 not in line

    def test_a_refused_call_logs_its_code_and_sends_nothing(self, ptz, storage, caplog):
        caplog.set_level("INFO", logger="picket_hub.ptz")
        assert ptz.post(f"{API}/cameras/cam01/ptz", json=command()).status_code == 202   # takes the lease first
        before = len(storage.writes)
        response = ptz.post(f"{API}/cameras/cam01/ptz", json=command(pan=0))
        assert response.status_code == 400
        *_, line = self.lines(caplog, "move")   # the warm-up move logged first
        assert "outcome=refused code=no_movement" in line
        assert len(storage.writes) == before

    def test_taking_control_logs_its_own_line(self, ptz, storage, caplog):
        caplog.set_level("INFO", logger="picket_hub.ptz")
        storage.answers[NODE_PTZ] = (202, {"outcome": "accepted"})
        response = ptz.post(f"{API}/cameras/cam01/ptz/control", json={})
        assert response.status_code == 201
        (line,) = self.lines(caplog, "control")
        assert "outcome=accepted" in line
        assert response.json()["lease_id"] not in line
