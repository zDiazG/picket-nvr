"""Tests for tools/check_contracts.py. Each failure case copies the repository,
breaks one thing and expects the checker to report it."""

from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_contracts  # noqa: E402


def copy_contracts(destination: Path) -> Path:
    for folder in ("schemas", "fixtures", "openapi"):
        shutil.copytree(ROOT / folder, destination / folder)
    return destination


class RepositoryTests(unittest.TestCase):
    def test_committed_contracts_pass(self) -> None:
        self.assertEqual(check_contracts.run(ROOT), [])

    def test_every_schema_has_valid_and_invalid_fixtures(self) -> None:
        for name in check_contracts.schema_names(ROOT):
            for kind in ("valid", "invalid"):
                with self.subTest(schema=name, kind=kind):
                    files = list((ROOT / "fixtures" / name / kind).iterdir())
                    self.assertTrue(files, "a schema without fixtures proves nothing")


class OpenApiConventionTests(unittest.TestCase):
    """Node documents share one error model and one set of identifier rules."""

    def load(self, name: str) -> dict:
        import yaml
        return yaml.safe_load((ROOT / "openapi" / f"{name}.openapi.yaml").read_text(encoding="utf-8"))

    def test_operation_ids_are_unique_within_each_document(self) -> None:
        for name in ("storage", "vision", "hub"):
            with self.subTest(document=name):
                ids = [op["operationId"]
                       for item in self.load(name)["paths"].values()
                       for method, op in item.items() if method in ("get", "put", "post", "patch", "delete")]
                self.assertEqual(len(ids), len(set(ids)))

    def test_shared_schemas_match_storage(self) -> None:
        storage = self.load("storage")["components"]["schemas"]
        vision = self.load("vision")["components"]["schemas"]
        for shared in ("Identifier", "Uuid", "UtcTimestamp", "NotifySettingsWrite", "NotifySettingsRead"):
            with self.subTest(schema=shared):
                self.assertEqual(storage[shared], vision[shared])
        self.assertEqual(storage["Error"]["required"], vision["Error"]["required"])
        self.assertEqual(storage["PtzResult"], vision["PtzResult"])

    def test_vision_health_names_the_vision_role(self) -> None:
        self.assertEqual(self.load("vision")["components"]["schemas"]["Health"]["properties"]["role"],
                         {"const": "vision"})

    def test_every_vision_route_requires_the_node_certificate_by_default(self) -> None:
        document = self.load("vision")
        self.assertEqual(document["security"], [{"nodeCertificate": []}])
        for path, item in document["paths"].items():
            for method, op in item.items():
                if method in ("get", "put", "post", "patch", "delete"):
                    with self.subTest(route=f"{method} {path}"):
                        self.assertIn("401", op["responses"])
                        self.assertNotIn("security", op)

    def test_no_vision_schema_carries_a_secret_field_in_a_response(self) -> None:
        schemas = self.load("vision")["components"]["schemas"]
        for name, schema in schemas.items():
            for field in schema.get("properties", {}):
                with self.subTest(schema=name, field=field):
                    self.assertNotIn(field, ("password", "secret", "credential", "rtsp_url", "address"))


    def test_hub_shares_identifiers_and_the_error_model_with_the_nodes(self) -> None:
        vision = self.load("vision")["components"]["schemas"]
        hub = self.load("hub")["components"]["schemas"]
        for shared in ("Identifier", "Uuid", "UtcTimestamp", "PtzPreset", "PtzCommand", "PtzResult",
                       "NotifySettingsWrite", "NotifySettingsRead", "SettingsRead", "SettingsChange",
                       "SettingsResult", "SettingsRefusal", "LogPage", "Metrics", "SpoolState"):
            with self.subTest(schema=shared):
                self.assertEqual(vision[shared], hub[shared])
        self.assertEqual(vision["Error"]["required"], hub["Error"]["required"])
        self.assertEqual(vision["Error"]["properties"]["request_id"], hub["Error"]["properties"]["request_id"])

    def test_hub_health_schemas_equal_the_node_health_schemas(self) -> None:
        hub = self.load("hub")["components"]["schemas"]
        self.assertEqual(hub["VisionHealth"], self.load("vision")["components"]["schemas"]["Health"])
        self.assertEqual(hub["StorageHealth"], self.load("storage")["components"]["schemas"]["Health"])

    def test_hub_coverage_equals_storage_coverage(self) -> None:
        storage = self.load("storage")["components"]["schemas"]
        hub = self.load("hub")["components"]["schemas"]
        for name in ("CoveragePage", "Interval"):
            with self.subTest(schema=name):
                self.assertEqual(storage[name], hub[name])

    def test_hub_pagination_follows_the_node_convention(self) -> None:
        document = self.load("hub")
        cursor = document["components"]["parameters"]["Cursor"]["schema"]
        limit = document["components"]["parameters"]["Limit"]["schema"]
        self.assertEqual(cursor, {"type": "string", "maxLength": 512})
        self.assertEqual(limit, {"type": "integer", "minimum": 1, "maximum": 500, "default": 100})
        for name, schema in document["components"]["schemas"].items():
            if name.endswith("Page") and name not in ("CoveragePage",):
                with self.subTest(schema=name):
                    self.assertEqual(schema["properties"]["next_cursor"]["oneOf"],
                                     [{"type": "string", "maxLength": 512}, {"type": "null"}])
        for path, item in document["paths"].items():
            for method, op in item.items():
                if method in ("get",) and any(p.get("name") == "cursor" or p.get("$ref", "").endswith("/Cursor")
                                              for p in op.get("parameters", [])):
                    with self.subTest(route=path):
                        self.assertIn("410", op["responses"], "an expired cursor must be answerable")

    def test_hub_declares_who_may_call_each_route(self) -> None:
        document = self.load("hub")
        self.assertEqual(document["info"]["version"], "0.9.0")
        self.assertEqual(document["servers"], [{"url": "/api/v1"}])
        count = 0
        for path, item in document["paths"].items():
            for method, op in item.items():
                if method in ("get", "put", "post", "patch", "delete"):
                    count += 1
                    with self.subTest(route=f"{method} {path}"):
                        self.assertIn("x-access", op)
        self.assertGreater(count, 80)

    def test_public_hub_routes_are_exactly_sign_in_setup_sign_up_health_and_about(self) -> None:
        document = self.load("hub")
        public = sorted(f"{m} {p}" for p, item in document["paths"].items()
                        for m, op in item.items() if m in ("get", "post") and op.get("security") == [])
        self.assertEqual(public, ["get /about", "get /health", "get /setup/state", "post /session",
                                  "post /setup/admin", "post /signup"])

    def test_admin_routes_for_users_nodes_and_audit_are_admin_only(self) -> None:
        document = self.load("hub")
        for path, item in document["paths"].items():
            if path.startswith(("/users", "/grants", "/audit", "/nodes")) or path == "/setup":
                for method, op in item.items():
                    if method in ("get", "put", "post", "patch", "delete"):
                        with self.subTest(route=f"{method} {path}"):
                            self.assertEqual(op["x-access"].get("roles"), ["admin"])

    def test_hub_fields_that_hold_a_secret_are_write_only(self) -> None:
        schemas = self.load("hub")["components"]["schemas"]
        secret_names = {"password", "current_password", "new_password", "initial_password", "totp_code",
                        "username", "address", "token", "secret", "private_key", "rtsp_url"}
        # The discovery result repeats the address an admin sent; the hub stores none of it (see the document).
        echoed = {("CameraDiscovery", "address")}
        for name, schema in schemas.items():
            for field, definition in schema.get("properties", {}).items():
                if field in secret_names and (name, field) not in echoed:
                    with self.subTest(schema=name, field=field):
                        self.assertTrue(definition.get("writeOnly"), f"{name}.{field} must be writeOnly")
        self.assertTrue(schemas["TotpCode"]["properties"]["code"].get("writeOnly"))

    def test_hub_responses_never_carry_a_secret_except_the_one_time_reveals(self) -> None:
        schemas = self.load("hub")["components"]["schemas"]
        reveals = {("SessionInfo", "csrf_token"), ("TotpEnrolment", "setup_key"), ("TotpEnrolment", "otpauth_uri"),
                   ("NtfyTopicIssue", "read_token")}
        suspicious = {"password", "secret", "token", "key", "credential", "private"}
        not_secrets = {"profile_token", "must_change_password"}
        for name, schema in schemas.items():
            for field, definition in schema.get("properties", {}).items():
                words = set(field.split("_"))
                if words & suspicious and not definition.get("writeOnly") and field not in not_secrets:
                    with self.subTest(schema=name, field=field):
                        self.assertTrue("set" in words or (name, field) in reveals,
                                        f"{name}.{field} may leak a secret")

    def test_event_carries_the_detector_fields(self) -> None:
        event = self.load("hub")["components"]["schemas"]["Event"]
        for field in ("sub_label", "attributes", "description", "retain", "false_positive", "source", "severity"):
            with self.subTest(field=field):
                self.assertIn(field, event["required"])
        schemas = self.load("hub")["components"]["schemas"]
        self.assertEqual(schemas["EventSource"]["enum"], ["detector", "motion", "manual"])
        self.assertEqual(schemas["ReviewSeverity"]["enum"], ["alert", "detection"])
        self.assertEqual(schemas["ReviewItem"]["properties"]["severity"]["$ref"], "#/components/schemas/ReviewSeverity")
        attribute = event["properties"]["attributes"]["items"]
        self.assertEqual(attribute["required"], ["label", "score", "box"])

    def test_storage_media_route_is_specified_for_the_hub_with_ranges(self) -> None:
        operation = self.load("storage")["paths"]["/v1/media/{id}"]["get"]
        self.assertEqual(set(operation["responses"]), {"200", "206", "304", "401", "403", "404", "416"})
        for status in ("200", "206"):
            self.assertEqual(list(operation["responses"][status]["content"]), ["video/mp4"])
            self.assertIn("Accept-Ranges", operation["responses"][status]["headers"])
            self.assertIn("ETag", operation["responses"][status]["headers"])
        self.assertIn("Content-Range", operation["responses"]["206"]["headers"])
        self.assertIn("Content-Range", operation["responses"]["416"]["headers"])
        range_pattern = next(p for p in operation["parameters"] if p["name"] == "Range")["schema"]["pattern"]
        import re
        for good in ("bytes=0-1", "bytes=5-", "bytes=-10"):
            self.assertRegex(good, re.compile(range_pattern))
        self.assertNotRegex("bytes=0-1,3-4", re.compile(range_pattern))

    def test_hub_accounts_shapes(self) -> None:
        document = self.load("hub")
        schemas = document["components"]["schemas"]
        self.assertEqual(schemas["UserStatus"]["enum"], ["active", "pending", "disabled"])
        self.assertEqual(schemas["Registration"]["enum"], ["approval", "disabled"])
        self.assertIn("setup_token", schemas["SetupAdmin"]["required"])
        self.assertTrue(schemas["SetupAdmin"]["properties"]["setup_token"]["writeOnly"])
        self.assertEqual(set(document["paths"]["/signup"]["post"]["responses"]), {"202", "400", "403", "429"})
        for field in ("email", "email_verified", "status", "updated_utc"):
            self.assertIn(field, schemas["User"]["required"])

    def test_hub_playlist_is_an_hls_vod_playlist_and_media_is_mp4(self) -> None:
        paths = self.load("hub")["paths"]
        ok = paths["/cameras/{camera_id}/playlist"]["get"]["responses"]["200"]["content"]
        self.assertIn("application/vnd.apple.mpegurl", ok)
        self.assertIn("#EXT-X-ENDLIST", ok["application/vnd.apple.mpegurl"]["example"])
        self.assertIn("application/json", ok)
        media = paths["/media/{media_id}"]["get"]["responses"]
        self.assertEqual(list(media["206"]["content"]), ["video/mp4"])

    def test_storage_activity_requires_the_vision_role_and_names_forbidden(self) -> None:
        operation = self.load("storage")["paths"]["/v1/activity"]["post"]
        self.assertIn("403", operation["responses"])

    def test_storage_accepts_activity_windows(self) -> None:
        document = self.load("storage")
        self.assertEqual(document["info"]["version"], "0.9.0")
        self.assertIn("post", document["paths"]["/v1/activity"])
        window = document["components"]["schemas"]["ActivityWindow"]
        self.assertEqual(window["properties"]["kind"]["enum"], ["motion", "object", "event"])

    def test_appearance_schema_equals_the_openapi_appearance(self) -> None:
        import json
        openapi = self.load("hub")["components"]["schemas"]
        document = json.loads((ROOT / "schemas/hub/appearance.schema.json").read_text(encoding="utf-8"))

        def resolve(node, lookup):
            if isinstance(node, dict):
                if "$ref" in node:
                    return resolve(lookup(node["$ref"]), lookup)
                return {k: resolve(v, lookup) for k, v in node.items() if k != "description"}
            if isinstance(node, list):
                return [resolve(v, lookup) for v in node]
            return node

        from_openapi = resolve(openapi["Appearance"], lambda ref: openapi[ref.rsplit("/", 1)[1]])
        body = {k: v for k, v in document.items() if k in ("type", "required", "additionalProperties", "properties")}
        from_schema = resolve(body, lambda ref: document["$defs"][ref.rsplit("/", 1)[1]])
        self.assertEqual(from_openapi, from_schema)
        self.assertEqual(openapi["Scale"]["multipleOf"], 5)

    def test_brand_pace_names_the_three_presets_in_both_documents(self) -> None:
        import json
        openapi = self.load("hub")["components"]["schemas"]
        document = json.loads((ROOT / "schemas/hub/appearance.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(openapi["BrandPace"]["enum"], ["calm", "normal", "lively"])
        self.assertEqual(document["$defs"]["brandPace"]["enum"], ["calm", "normal", "lively"])
        self.assertEqual(openapi["Motion"]["properties"]["brand_pace"]["$ref"], "#/components/schemas/BrandPace")
        self.assertNotIn("brand_pace", openapi["Motion"]["required"])


class OpenApiExampleTests(unittest.TestCase):
    """Example bodies validated against the component schemas of the OpenAPI documents."""

    @classmethod
    def setUpClass(cls) -> None:
        import yaml
        cls.docs = {name: yaml.safe_load((ROOT / "openapi" / f"{name}.openapi.yaml").read_text(encoding="utf-8"))
                    for name in ("hub", "storage")}

    def errors(self, document: str, schema: str, instance: object) -> list:
        from jsonschema import Draft202012Validator
        root = {"$ref": f"#/components/schemas/{schema}", "components": self.docs[document]["components"]}
        return list(Draft202012Validator(root).iter_errors(instance))

    EVENT = {
        "id": "0b1c2d3e-4f50-4a61-8b72-93a4b5c6d7e8", "camera_id": "front-door", "producer_node_id": "vision-main",
        "source": "detector", "severity": "alert", "label": "person", "score": 0.91,
        "sub_label": {"text": "courier", "score": 0.64},
        "attributes": [{"label": "backpack", "score": 0.7, "box": [0.1, 0.2, 0.3, 0.6]}],
        "description": None, "retain": False, "false_positive": None, "zones": ["porch"],
        "start_utc": "2026-11-14T10:00:00Z", "end_utc": None, "revision": 2, "state": "open",
        "footage": {"state": "available", "media_id": "7c0a8e1e-2f5a-4b49-9a1b-5d1e0c3f6a21",
                    "from_utc": "2026-11-14T09:59:55Z", "to_utc": "2026-11-14T10:00:30Z"},
        "has_thumbnail": True, "reviewed": False,
    }

    def test_detector_event_is_valid(self) -> None:
        self.assertEqual(self.errors("hub", "Event", self.EVENT), [])

    def test_manual_event_without_detector_fields_is_valid(self) -> None:
        event = dict(self.EVENT, producer_node_id=None, source="manual", severity="detection", sub_label=None,
                     attributes=[], description="Delivery left at the gate", retain=True, false_positive=False)
        del event["score"]
        self.assertEqual(self.errors("hub", "Event", event), [])

    def test_invalid_events_are_refused(self) -> None:
        cases = {
            "unknown source": {"source": "cloud"},
            "false_positive as text": {"false_positive": "yes"},
            "box with three numbers": {"attributes": [{"label": "hat", "score": 0.5, "box": [0.1, 0.2, 0.3]}]},
            "box outside the frame": {"attributes": [{"label": "hat", "score": 0.5, "box": [0.1, 0.2, 0.3, 1.5]}]},
            "sub_label without score": {"sub_label": {"text": "courier"}},
            "score above one": {"score": 1.2},
            "naive start": {"start_utc": "2026-11-14T10:00:00"},
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                self.assertTrue(self.errors("hub", "Event", dict(self.EVENT, **change)))
        missing = {k: v for k, v in self.EVENT.items() if k != "sub_label"}
        self.assertTrue(self.errors("hub", "Event", missing))

    def test_review_item_groups_objects_of_one_camera(self) -> None:
        item = {"id": "11111111-2222-4333-8444-555555555555", "camera_id": "front-door", "severity": "alert",
                "start_utc": "2026-11-14T10:00:00Z", "end_utc": "2026-11-14T10:01:10Z", "reviewed": False,
                "thumbnail_event_id": self.EVENT["id"],
                "objects": [{"event_id": self.EVENT["id"], "label": "person", "sub_label": "courier",
                             "score": 0.91, "zones": ["porch"]},
                            {"event_id": "22222222-3333-4444-8555-666666666666", "label": "car",
                             "sub_label": None, "score": None, "zones": []}]}
        self.assertEqual(self.errors("hub", "ReviewItem", item), [])
        self.assertTrue(self.errors("hub", "ReviewItem", dict(item, severity="motion")))
        self.assertTrue(self.errors("hub", "ReviewItem", dict(item, objects=[])))

    def test_activity_report_accepts_open_and_closed_windows(self) -> None:
        report = {"report_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "camera_id": "front-door", "windows": [
            {"window_id": "10000000-0000-4000-8000-000000000001", "revision": 1, "kind": "motion",
             "start_utc": "2026-11-14T10:00:00Z", "end_utc": None},
            {"window_id": "10000000-0000-4000-8000-000000000002", "revision": 3, "kind": "event",
             "start_utc": "2026-11-14T10:00:05Z", "end_utc": "2026-11-14T10:01:00Z", "label": "person",
             "event_id": self.EVENT["id"]}]}
        self.assertEqual(self.errors("storage", "ActivityReport", report), [])
        bad_kind = {**report, "windows": [dict(report["windows"][0], kind="sound")]}
        self.assertTrue(self.errors("storage", "ActivityReport", bad_kind))
        self.assertTrue(self.errors("storage", "ActivityReport", {**report, "windows": []}))
        no_revision = {**report, "windows": [{k: v for k, v in report["windows"][0].items() if k != "revision"}]}
        self.assertTrue(self.errors("storage", "ActivityReport", no_revision))

    def test_camera_create_requires_write_only_connection_and_both_nodes(self) -> None:
        body = {"id": "gate", "name": "Gate",
                "connection": {"address": "192.0.2.50:554", "username": "viewer", "password": "example-only"},
                "vision": {"node_id": "vision-main", "profile_token": "profile_1"},
                "storage": {"node_id": "storage-main", "profile_token": "profile_2"}}
        self.assertEqual(self.errors("hub", "CameraCreate", body), [])
        self.assertTrue(self.errors("hub", "CameraCreate", {k: v for k, v in body.items() if k != "storage"}))
        self.assertTrue(self.errors("hub", "CameraCreate", dict(body, stream_url="rtsp://192.0.2.50/live")))

    def test_camera_logins_keep_the_storage_node_limits(self) -> None:
        base = {"address": "192.0.2.50:554", "username": "viewer", "password": "example-only"}
        bodies = {"CameraConnection": base, "CameraPatch": base,
                  "CameraCredentials": {k: v for k, v in base.items() if k != "address"}}
        refused = [("username", "u:x"), ("username", "u\n"), ("username", "u" * 129), ("username", ""),
                   ("password", "pw\n"), ("password", "pw\nsecond"), ("password", ""), ("password", "p" * 257)]
        for schema, body in bodies.items():
            self.assertEqual(self.errors("hub", schema, body), [], schema)
            self.assertEqual(self.errors("hub", schema, dict(body, username="u" * 128, password="p" * 256)), [], schema)
            self.assertEqual(self.errors("hub", schema, dict(body, password="pw:with/odd@chars")), [], schema)
            for field, value in refused:
                with self.subTest(schema=schema, field=field, value=value):
                    self.assertTrue(self.errors("hub", schema, dict(body, **{field: value})))

class FailureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = copy_contracts(Path(self.tmp.name) / "contracts")

    def problems(self) -> list[str]:
        return check_contracts.run(self.root)

    def test_valid_fixture_that_fails_is_reported(self) -> None:
        bad = self.root / "fixtures/storage/marker/valid/broken.toml"
        bad.write_text('version = 1\ncomponent = "vision"\n'
                       'instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"\n'
                       'creation_release = "0.1.0"\n', encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("broken.toml" in p and "expected valid" in p for p in found), found)

    def test_invalid_fixture_that_validates_is_reported(self) -> None:
        good = self.root / "fixtures/storage/marker/invalid/actually-fine.toml"
        good.write_text('version = 1\ncomponent = "storage"\n'
                        'instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"\n'
                        'creation_release = "0.1.0"\n', encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("actually-fine.toml" in p and "but it validates" in p for p in found), found)

    def test_schema_with_unknown_type_is_reported(self) -> None:
        schema = self.root / "schemas/storage/marker.schema.json"
        data = json.loads(schema.read_text(encoding="utf-8"))
        data["properties"]["version"] = {"type": "nonsense"}
        schema.write_text(json.dumps(data), encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("invalid schema" in p for p in found), found)

    def test_duplicate_schema_identifier_is_reported(self) -> None:
        target = self.root / "schemas/storage/configuration.schema.json"
        other = self.root / "schemas/storage/marker.schema.json"
        data = json.loads(other.read_text(encoding="utf-8"))
        data["$id"] = json.loads(target.read_text(encoding="utf-8"))["$id"]
        other.write_text(json.dumps(data), encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("already used" in p for p in found), found)

    def test_fixture_folder_without_schema_is_reported(self) -> None:
        orphan = self.root / "fixtures/storage/unknown/valid"
        orphan.mkdir(parents=True)
        (orphan / "x.json").write_text("{}", encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("fixtures/storage/unknown" in p for p in found), found)

    def test_broken_openapi_reference_is_reported(self) -> None:
        document = self.root / "openapi/storage.openapi.yaml"
        text = document.read_text(encoding="utf-8")
        document.write_text(text.replace("#/components/schemas/Health", "#/components/schemas/Missing", 1),
                            encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("invalid OpenAPI" in p for p in found), found)

    def test_missing_openapi_info_is_reported(self) -> None:
        document = self.root / "openapi/storage.openapi.yaml"
        lines = document.read_text(encoding="utf-8").splitlines()
        start = lines.index("info:")
        end = lines.index("paths:")
        del lines[start:end]
        document.write_text("\n".join(lines) + "\n", encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("invalid OpenAPI" in p for p in found), found)

    def test_hub_route_without_access_declaration_is_reported(self) -> None:
        document = self.root / "openapi/hub.openapi.yaml"
        text = document.read_text(encoding="utf-8")
        marker = "      operationId: getSetup\n      tags: [administration]\n"
        self.assertIn(marker, text)
        start = text.index(marker)
        end = text.index("      responses:", start)
        block = text[start:end]
        cut = block.index("      x-access:")
        document.write_text(text[:start] + block[:cut] + text[end:], encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("GET /setup" in p and "x-access" in p for p in found), found)

    def test_hub_state_change_without_csrf_is_reported(self) -> None:
        document = self.root / "openapi/hub.openapi.yaml"
        text = document.read_text(encoding="utf-8")
        marker = "      operationId: createGroup\n      tags: [cameras]\n      summary: Create a camera group.\n      security:\n        - sessionCookie: []\n          csrfToken: []\n"
        self.assertIn(marker, text)
        document.write_text(text.replace(marker, marker.replace("          csrfToken: []\n", ""), 1), encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("POST /groups" in p and "CSRF" in p for p in found), found)

    def test_hub_node_call_to_a_missing_node_route_is_reported(self) -> None:
        document = self.root / "openapi/hub.openapi.yaml"
        text = document.read_text(encoding="utf-8")
        document.write_text(text.replace("- vision GET /v1/cameras/{camera}/still", "- vision GET /v1/nonexistent", 1),
                            encoding="utf-8")
        found = self.problems()
        self.assertTrue(any("/v1/nonexistent" in p for p in found), found)

    def test_main_exit_status_is_nonzero_on_problems(self) -> None:
        bad = self.root / "fixtures/storage/marker/valid/broken.toml"
        bad.write_text('version = 9\ncomponent = "storage"\n'
                       'instance_id = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"\n'
                       'creation_release = "0.1.0"\n', encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = check_contracts.main(["--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("problem", err.getvalue())


if __name__ == "__main__":
    unittest.main()


class CameraManagementTests(unittest.TestCase):
    """Storage camera write routes and the hub's login reuse (ADR-0028)."""

    @staticmethod
    def validator(document: str, name: str):
        import yaml
        from jsonschema import Draft202012Validator
        spec = yaml.safe_load((check_contracts.ROOT / "openapi" / f"{document}.openapi.yaml").read_text(encoding="utf-8"))
        schema = {"$ref": f"#/components/schemas/{name}", "components": spec["components"]}
        return spec, Draft202012Validator(schema)

    def test_storage_has_the_camera_write_routes(self) -> None:
        spec, _ = self.validator("storage", "CameraCreate")
        self.assertIn("post", spec["paths"]["/v1/cameras"])
        self.assertIn("patch", spec["paths"]["/v1/cameras/{camera}"])
        self.assertIn("put", spec["paths"]["/v1/cameras/{camera}/credentials"])
        self.assertIn("post", spec["paths"]["/v1/cameras/probe"])
        self.assertIn("post", spec["paths"]["/v1/cameras/test"])

    def test_a_login_is_a_pair_or_a_reference_never_both(self) -> None:
        _, check = self.validator("storage", "CameraCredentialsWrite")
        self.assertTrue(check.is_valid({"username": "u", "password": "p"}))
        self.assertTrue(check.is_valid({"use_login_of": "cam01", "verify": False}))
        self.assertFalse(check.is_valid({"username": "u", "password": "p", "use_login_of": "cam01"}))
        self.assertFalse(check.is_valid({"username": "u"}))
        self.assertFalse(check.is_valid({"username": "u", "password": "p", "extra": 1}))
        self.assertFalse(check.is_valid({"username": "a:b", "password": "p"}))

    def test_create_defaults_and_aliases(self) -> None:
        _, check = self.validator("storage", "CameraCreate")
        base = {"id": "cam02", "name": "Yard", "address": "192.0.2.22:80", "login": {"use_login_of": "cam01"}}
        self.assertTrue(check.is_valid(base))
        for profile in ("main", "sub", "primary", "secondary"):
            self.assertTrue(check.is_valid({**base, "profile": profile}))
        self.assertFalse(check.is_valid({**base, "profile": "high"}))
        self.assertFalse(check.is_valid({**base, "login": {"use_login_of": "cam01", "extra": 1}}))

    def test_no_camera_response_carries_an_address_or_secret(self) -> None:
        spec, _ = self.validator("storage", "Camera")
        for name in ("Camera", "CameraApplied", "CameraTestResult", "CameraProbeResult"):
            text = json.dumps(spec["components"]["schemas"][name])
            for word in ("password", "username", "address", "use_login_of"):
                self.assertNotIn(f'"{word}"', text, f"{name} carries {word}")

    def test_hub_forwards_login_reuse_and_profile(self) -> None:
        _, check = self.validator("hub", "CameraCreate")
        body = {"id": "cam02", "name": "Yard", "connection": {"address": "192.0.2.22", "use_login_of": "cam01"},
                "storage": {"node_id": "storage-a", "profile": "main"}}
        self.assertTrue(check.is_valid(body))
        body["connection"]["password"] = "x"
        self.assertFalse(check.is_valid(body))
        _, patch = self.validator("hub", "CameraPatch")
        self.assertTrue(patch.is_valid({"storage_profile": "sub"}))
        _, test = self.validator("hub", "CameraTestRequest")
        self.assertTrue(test.is_valid({"node_id": "storage-a", "camera_id": "cam01"}))
        self.assertFalse(test.is_valid({"node_id": "storage-a"}))


class LiveRelayAndDeleteTests(unittest.TestCase):
    """The storage live relay, camera removal and the hub's delete route (contracts 0.8.0)."""

    @staticmethod
    def spec(name: str) -> dict:
        import yaml
        return yaml.safe_load((check_contracts.ROOT / "openapi" / f"{name}.openapi.yaml").read_text(encoding="utf-8"))

    def test_the_live_relay_is_a_stream_without_a_length_for_the_hub(self) -> None:
        operation = self.spec("storage")["paths"]["/v1/cameras/{camera}/live"]["get"]
        ok = operation["responses"]["200"]
        self.assertEqual(list(ok["content"]), ["video/mp4"])
        self.assertNotIn("Content-Length", ok.get("headers", {}))
        self.assertEqual(set(operation["responses"]), {"200", "401", "403", "404", "503"})
        self.assertIn("hub", operation["description"])

    def test_removing_a_camera_names_its_conflicts_and_keeps_media(self) -> None:
        spec = self.spec("storage")
        operation = spec["paths"]["/v1/cameras/{camera}"]["delete"]
        self.assertEqual(set(operation["responses"]), {"200", "400", "401", "403", "404", "409"})
        conflict = spec["components"]["responses"]["Conflict"]["description"]
        self.assertIn("defined_by_main_file", conflict)
        from jsonschema import Draft202012Validator
        check = Draft202012Validator({"$ref": "#/components/schemas/CameraRemoved", "components": spec["components"]})
        body = {"camera_id": "cam02", "removed": True, "recorder_stopped": True, "restreamer_restarted": False,
                "credential_removed": True, "media": "retained"}
        self.assertTrue(check.is_valid(body))
        self.assertFalse(check.is_valid({**body, "media": "deleted"}))
        self.assertFalse(check.is_valid({**body, "address": "192.0.2.5"}))
        self.assertFalse(check.is_valid({**body, "removed": False}))

    def test_the_relay_limit_is_a_bounded_integer_that_can_switch_it_off(self) -> None:
        import json
        schema = json.loads((check_contracts.ROOT / "schemas/storage/configuration.schema.json").read_text(encoding="utf-8"))
        limit = schema["properties"]["restream"]["properties"]["live_relays"]
        self.assertEqual((limit["minimum"], limit["maximum"], limit["default"]), (0, 32, 12))

    def test_the_hub_delete_calls_the_storage_route_and_reports_a_failed_node(self) -> None:
        operation = self.spec("hub")["paths"]["/cameras/{camera_id}"]["delete"]
        self.assertIn("storage DELETE /v1/cameras/{camera}", operation["x-node-call"])
        self.assertTrue(operation["x-access"]["recent_sign_in"])
        self.assertEqual(operation["x-access"]["roles"], ["admin"])
        self.assertTrue(operation["parameters"][0]["required"])
        for status in ("200", "207", "404", "409", "422"):
            self.assertIn(status, operation["responses"])

    def test_the_hub_names_the_storage_relay_as_the_live_source(self) -> None:
        paths = self.spec("hub")["paths"]
        for route, method in (("/cameras/{camera_id}/live", "post"), ("/cameras/{camera_id}/still", "get")):
            with self.subTest(route=route):
                self.assertIn("storage GET /v1/cameras/{camera}/live", paths[route][method]["x-node-call"])

    def test_live_profiles_share_a_session_and_the_hub_reports_pool_state(self) -> None:
        hub, storage = self.spec("hub"), self.spec("storage")
        create = hub["paths"]["/cameras/{camera_id}/live"]["post"]
        request = create["requestBody"]["content"]["application/json"]["schema"]
        self.assertEqual(request["$ref"], "#/components/schemas/LiveSessionRequest")
        live_request = hub["components"]["schemas"]["LiveSessionRequest"]
        self.assertEqual(live_request["properties"]["profile_preference"]["enum"], ["auto", "sd", "hd"])
        self.assertEqual(live_request["properties"]["profile_preference"]["default"], "auto")
        live = hub["components"]["schemas"]["LiveSession"]["properties"]
        self.assertIn("sd_path", live)
        self.assertIn("hd_path", live)
        self.assertEqual(live["audio_codec"]["const"], "aac")
        self.assertEqual(live["audio_sample_rate_hz"]["const"], 48000)
        self.assertEqual(live["audio_channels"]["const"], 1)
        self.assertIn("cached latest GOP", hub["paths"]["/live-sessions/{session_id}/{profile}/{name}"]["get"]["description"])
        self.assertIn("/live-pools", hub["paths"])
        self.assertIn("/settings/live", hub["paths"])
        profile = next(p for p in storage["paths"]["/v1/cameras/{camera}/live"]["get"]["parameters"]
                       if p.get("name") == "profile")
        self.assertEqual((profile["schema"]["enum"], profile["schema"]["default"]), (["sd", "hd"], "hd"))

    def test_live_response_examples_validate_against_the_openapi_schemas(self) -> None:
        from jsonschema import Draft202012Validator

        spec = self.spec("hub")
        session_id = "0b8f6c1e-5f0a-4d6e-9a53-2f6c1d9d4a10"
        session_path = f"/api/v1/live-sessions/{session_id}"
        session = {
            "session_id": session_id, "camera_id": "cam01", "container": "fmp4",
            "profile_preference": "auto", "sd_video_codec": "h264", "video_codec": "h264",
            "hd_video_codec": None, "audio_codec": "aac", "audio_sample_rate_hz": 48000,
            "audio_channels": 1, "sd_path": session_path + "/sd", "connect_path": session_path,
            "hd_path": session_path + "/hd", "sd_playlist_path": session_path + "/sd/index.m3u8",
            "playlist_path": session_path + "/index.m3u8", "hd_playlist_path": None,
            "hd_state": "starting", "hd_reason": None, "source": "storage", "degraded_reason": None,
            "expires_utc": "2026-12-23T12:00:00Z", "recheck_seconds": 30,
        }
        upgrade = {
            "hd_state": "starting", "retry_after_ms": 250, "hd_path": session_path + "/hd",
            "hd_playlist_path": None, "hd_reason": None, "source": "storage", "degraded_reason": None,
        }
        pools = {"pools": [{"camera_id": "cam01", "sd_state": "ready", "sd_viewers": 1,
                            "hd_state": "starting", "hd_viewers": 0, "hd_idle_seconds": 10800,
                            "hd_last_viewer_utc": None, "hd_idle_deadline_utc": None}]}
        settings = {"hd_idle_seconds": 10800}

        for name, body in (("LiveSession", session), ("LiveUpgrade", upgrade),
                           ("LivePools", pools), ("LiveSettings", settings)):
            with self.subTest(schema=name):
                validator = Draft202012Validator({"$ref": f"#/components/schemas/{name}",
                                                  "components": spec["components"]})
                self.assertEqual(list(validator.iter_errors(body)), [])


class PtzTests(unittest.TestCase):
    """PTZ through the storage node for the hub (contracts 0.9.0)."""

    @staticmethod
    def check(document: str, name: str):
        import yaml
        from jsonschema import Draft202012Validator
        spec = yaml.safe_load((check_contracts.ROOT / "openapi" / f"{document}.openapi.yaml").read_text(encoding="utf-8"))
        return spec, Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": spec["components"]})

    COMMAND_ID = "0b8f6c1e-5f0a-4d6e-9a53-2f6c1d9d4a10"
    LEASE_ID = "bcde1234-1234-4234-8234-123456789abc"

    def test_all_documents_accept_the_same_commands(self) -> None:
        bodies = [
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "pan": 0.5, "tilt": -0.25, "duration_ms": 800}, True),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "zoom": 1, "duration_ms": 5000}, True),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 1, "action": "stop"}, True),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "recall_preset", "preset_id": "preset-2"}, True),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "pan": 0.5}, False),          # no duration
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "pan": 1.5, "duration_ms": 100}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "pan": 1, "duration_ms": 5001}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "move", "pan": 1, "duration_ms": 0}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "recall_preset"}, False),             # no preset
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 2,
              "action": "recall_preset", "preset_id": "a b"}, False),
            ({"command_id": "not-a-uuid", "lease_id": self.LEASE_ID, "sequence": 1, "action": "stop"}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": "not-a-uuid", "sequence": 1, "action": "stop"}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 0, "action": "stop"}, False),
            ({"command_id": self.COMMAND_ID, "sequence": 1, "action": "stop"}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "action": "stop"}, False),
            ({"command_id": self.COMMAND_ID, "lease_id": self.LEASE_ID, "sequence": 1,
              "action": "stop", "speed": 1}, False),
        ]
        for document in ("hub", "storage", "vision"):
            _, validator = self.check(document, "PtzCommand")
            for body, valid in bodies:
                with self.subTest(document=document, body=body):
                    self.assertEqual(validator.is_valid(body), valid)

    def test_the_storage_routes_are_for_the_hub_and_name_their_errors(self) -> None:
        spec, _ = self.check("storage", "PtzCommand")
        post = spec["paths"]["/v1/ptz/{camera}"]["post"]
        self.assertEqual(set(post["responses"]), {"202", "400", "401", "403", "404", "409", "503"})
        for route in ("/v1/ptz/{camera}", "/v1/ptz/{camera}/capabilities", "/v1/ptz/{camera}/presets"):
            for operation in spec["paths"][route].values():
                self.assertIn("403", operation["responses"], route)
        refused = spec["components"]["responses"]["PtzRefused"]["description"]
        for code in ("ptz_unsupported", "zoom_unsupported", "presets_unsupported", "ptz_busy"):
            self.assertIn(code, refused)
        self.assertIn("ptz_unavailable", spec["components"]["responses"]["PtzUnavailable"]["description"])

    def test_capabilities_and_camera_bodies_carry_zoom(self) -> None:
        _, caps = self.check("storage", "PtzCapabilities")
        body = {"camera_id": "cam01", "probed": True, "ptz": True, "zoom": False, "presets": True, "max_duration_ms": 5000}
        self.assertTrue(caps.is_valid(body))
        self.assertFalse(caps.is_valid({**body, "address": "192.0.2.5"}))
        self.assertFalse(caps.is_valid({k: v for k, v in body.items() if k != "zoom"}))
        _, camera = self.check("storage", "Camera")
        base = {"id": "cam01", "name": "Gate", "profile": "main", "vendor": "acme", "managed": True,
                "credential_set": True}
        self.assertTrue(camera.is_valid({**base, "capabilities": {"ptz": True, "zoom": False, "presets": True}}))
        # nodes older than 0.9.0 do not send zoom
        self.assertTrue(camera.is_valid({**base, "capabilities": {"ptz": False, "presets": False}}))

    def test_the_hub_sends_ptz_to_the_vision_node_or_else_the_storage_node(self) -> None:
        spec, _ = self.check("hub", "PtzCommand")
        move = spec["paths"]["/cameras/{camera_id}/ptz"]["post"]
        presets = spec["paths"]["/cameras/{camera_id}/presets"]["get"]
        self.assertEqual(move["x-node-call"], ["vision POST /v1/ptz/{camera}", "storage POST /v1/ptz/{camera}"])
        self.assertEqual(presets["x-node-call"], ["vision GET /v1/ptz/{camera}/presets",
                                                  "storage GET /v1/ptz/{camera}/presets"])
        for operation in (move, presets):
            self.assertEqual(operation["x-access"]["grants"], ["ptz"])
            for status in ("401", "403", "404", "409", "429", "503"):
                self.assertIn(status, operation["responses"])
        self.assertIn("ptz", spec["components"]["schemas"]["GrantAction"]["enum"])


class EmergencyIdentitySnapshotTests(unittest.TestCase):
    def test_snapshot_action_bounds_match_the_storage_endpoint(self) -> None:
        import json
        schema = json.loads((check_contracts.ROOT / "schemas/hub/emergency-identity-snapshot.schema.json")
                            .read_text(encoding="utf-8"))
        spec, _ = PtzTests.check("storage", "PtzCommand")
        openapi_schema = spec["paths"]["/v1/emergency-identities"]["put"]["requestBody"]["content"]
        openapi_schema = openapi_schema["application/json"]["schema"]
        json_actions = schema["properties"]["accounts"]["items"]["properties"]["grants"]["items"]
        json_actions = json_actions["properties"]["actions"]
        api_actions = openapi_schema["properties"]["accounts"]["items"]["properties"]["grants"]["items"]
        api_actions = api_actions["properties"]["actions"]
        self.assertEqual((json_actions["minItems"], json_actions["maxItems"]), (1, 3))
        self.assertEqual((api_actions["minItems"], api_actions["maxItems"]), (1, 3))


class ManualCaptureContractTests(unittest.TestCase):
    """Manual capture sessions (ADR-0033): the bounds, states and clip listing the node and the Hub share."""

    @classmethod
    def setUpClass(cls) -> None:
        import yaml
        cls.docs = {name: yaml.safe_load((ROOT / "openapi" / f"{name}.openapi.yaml").read_text(encoding="utf-8"))
                    for name in ("hub", "storage")}

    def errors(self, document: str, schema: str, instance: object) -> list:
        from jsonschema import Draft202012Validator
        root = {"$ref": f"#/components/schemas/{schema}", "components": self.docs[document]["components"]}
        return list(Draft202012Validator(root).iter_errors(instance))

    PART = {"clip_id": "0d1e2f30-4152-4637-8495-a6b7c8d9e0f1", "index": 0, "start": "2026-11-20T12:00:00Z",
            "end": "2026-11-20T12:15:00Z", "state": "published", "sha256": "a" * 64}
    SESSION = {
        "session_id": "5f1d2c3b-4a59-4e7f-8a6b-1c2d3e4f5a6b", "camera_id": "cam01",
        "request_id": "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b", "state": "recording",
        "started_at": "2026-11-20T12:00:00Z", "deadline": "2026-11-20T13:30:00Z", "part_seconds": 900,
        "requested_profile": "main", "actual_profile": "main", "fallback_reason": None, "stop_reason": None,
        "parts": [PART],
    }

    def test_a_recording_session_is_valid_on_both_documents(self) -> None:
        self.assertEqual(self.errors("storage", "CaptureSession", self.SESSION), [])
        self.assertEqual(self.errors("hub", "CaptureSession", self.SESSION), [])

    def test_a_fallback_session_names_the_reason_and_the_actual_profile(self) -> None:
        fallback = dict(self.SESSION, actual_profile="sub", fallback_reason="main_unavailable",
                        parts=[dict(self.PART, state="interrupted", sha256=None)])
        self.assertEqual(self.errors("storage", "CaptureSession", fallback), [])

    def test_part_length_is_bounded_from_five_to_sixty_minutes(self) -> None:
        start = {"request_id": self.SESSION["request_id"], "deadline": "2026-11-20T13:30:00Z"}
        for seconds, valid in ((299, False), (300, True), (3600, True), (3601, False)):
            with self.subTest(part_seconds=seconds):
                errors = self.errors("storage", "CaptureStart", dict(start, part_seconds=seconds))
                self.assertEqual(errors == [], valid)

    def test_a_session_cannot_hold_more_parts_than_an_eight_hour_run_makes(self) -> None:
        many = dict(self.SESSION, parts=[dict(self.PART, index=i) for i in range(98)])
        self.assertTrue(self.errors("storage", "CaptureSession", many))

    def test_states_and_stop_reasons_are_closed_sets(self) -> None:
        self.assertTrue(self.errors("storage", "CaptureSession", dict(self.SESSION, state="paused")))
        self.assertTrue(self.errors("storage", "CaptureSession", dict(self.SESSION, stop_reason="timeout")))
        stopped = dict(self.SESSION, state="completed", stop_reason="deadline")
        self.assertEqual(self.errors("storage", "CaptureSession", stopped), [])

    def test_a_tail_shorter_than_five_seconds_is_discarded_and_never_published(self) -> None:
        self.assertEqual(self.errors("storage", "CaptureSessionPart", dict(self.PART, state="discarded", sha256=None)), [])
        self.assertTrue(self.errors("storage", "CaptureSessionPart", dict(self.PART, state="unpublished")))

    def test_the_hub_duration_bounds_are_five_seconds_to_eight_hours(self) -> None:
        request = {"request_id": self.SESSION["request_id"]}
        for seconds, valid in ((4, False), (5, True), (28800, True), (28801, False)):
            with self.subTest(duration_seconds=seconds):
                errors = self.errors("hub", "CaptureRequest", dict(request, duration_seconds=seconds))
                self.assertEqual(errors == [], valid)

    def test_a_clip_listing_marks_manual_parts_with_their_session(self) -> None:
        item = {"clip_id": self.PART["clip_id"], "camera_id": "cam01", "category": "manual",
                "start": self.PART["start"], "end": self.PART["end"], "state": "published",
                "requested_profile": "main", "actual_profile": "main", "fallback_reason": None,
                "sha256": "a" * 64, "capture_session_id": self.SESSION["session_id"], "part_index": 0}
        self.assertEqual(self.errors("storage", "ClipPage", {"clips": [item], "next_cursor": None}), [])
        self.assertTrue(self.errors("storage", "ClipPage", {"clips": [dict(item, state="writing")], "next_cursor": None}))
        hub_item = dict(item, recorded_by={"kind": "user", "name": "ana"})
        self.assertEqual(self.errors("hub", "ClipPage", {"clips": [hub_item], "next_cursor": None}), [])
        self.assertTrue(self.errors("hub", "ClipPage", {"clips": [item], "next_cursor": None}), "the hub names who recorded it")
        self.assertTrue(self.errors("hub", "ClipPage", {"clips": [dict(hub_item, category="scheduled")], "next_cursor": None}))
        self.assertEqual(self.errors("hub", "ClipPage", {"clips": [dict(hub_item, category=None)], "next_cursor": None}), [])

    def test_a_manual_part_sidecar_names_its_session_and_profile(self) -> None:
        import json
        sidecar = json.loads((ROOT / "fixtures/storage/segment-sidecar/valid/manual-capture-part.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["producer_id"], sidecar["capture"]["session_id"])
        self.assertEqual((sidecar["category"], sidecar["source"]["profile"]), ("manual", "main"))
        self.assertEqual(sidecar["duration_ms"], 900000)
        fallback = json.loads((ROOT / "fixtures/storage/segment-sidecar/valid/manual-capture-fallback-part.json").read_text(encoding="utf-8"))
        self.assertEqual((fallback["source"]["profile"], fallback["capture"]["fallback_reason"]), ("sub", "main_unavailable"))

    def test_capture_routes_need_the_live_grant_and_a_csrf_token_to_change_state(self) -> None:
        hub = self.docs["hub"]["paths"]
        for method in ("post", "delete"):
            with self.subTest(method=method):
                operation = hub["/cameras/{camera_id}/capture"][method]
                self.assertEqual(operation["x-access"]["grants"], ["view_live"])
                self.assertIn("csrfToken", operation["security"][0])
        self.assertEqual(hub["/cameras/{camera_id}/capture"]["get"]["x-access"]["grants"], ["view_live"])
        self.assertEqual(hub["/cameras/{camera_id}/clips"]["get"]["x-node-call"], ["storage GET /v1/clips"])


class CameraDiscoveryContractTests(unittest.TestCase):
    """Camera port discovery (storage 0.9.0): the JSON schemas equal their OpenAPI copies, and the
    refusal codes are documented on the routes that answer them. The fixtures are checked by the
    checker itself."""

    @staticmethod
    def resolve(node, lookup):
        if isinstance(node, dict):
            if "$ref" in node:
                return CameraDiscoveryContractTests.resolve(lookup(node["$ref"]), lookup)
            return {k: CameraDiscoveryContractTests.resolve(v, lookup) for k, v in node.items() if k != "description"}
        if isinstance(node, list):
            return [CameraDiscoveryContractTests.resolve(v, lookup) for v in node]
        return node

    def assert_schema_equals_component(self, schema_file: str, component: str) -> None:
        import yaml
        openapi = yaml.safe_load((ROOT / "openapi" / "storage.openapi.yaml").read_text(encoding="utf-8"))
        schemas = openapi["components"]["schemas"]
        document = json.loads((ROOT / "schemas" / schema_file).read_text(encoding="utf-8"))
        body = {k: v for k, v in document.items() if k in ("type", "required", "additionalProperties", "properties")}
        from_openapi = self.resolve(schemas[component], lambda ref: schemas[ref.rsplit("/", 1)[1]])
        from_schema = self.resolve(body, lambda ref: document["$defs"][ref.rsplit("/", 1)[1]])
        self.assertEqual(from_openapi, from_schema)

    def test_discovery_schema_equals_the_storage_component(self) -> None:
        self.assert_schema_equals_component("storage/camera-discovery.schema.json", "CameraDiscovery")

    def test_error_schema_equals_the_storage_error_component(self) -> None:
        self.assert_schema_equals_component("storage/error.schema.json", "Error")

    def test_refusal_codes_are_documented_on_their_routes(self) -> None:
        import yaml
        spec = yaml.safe_load((ROOT / "openapi" / "storage.openapi.yaml").read_text(encoding="utf-8"))
        paths = spec["paths"]
        self.assertIn("port_required", paths["/v1/cameras"]["post"]["description"])
        self.assertIn("port_required", paths["/v1/cameras/{camera}"]["patch"]["description"])
        probe = paths["/v1/cameras/probe"]["post"]
        self.assertIn("onvif_port_not_found", probe["description"])
        self.assertIn("onvif_port_not_found", spec["components"]["responses"]["ApplyFailed"]["description"])
        self.assertIn("discovery", spec["components"]["schemas"]["CameraProbeResult"]["properties"])
        self.assertIn("403", paths["/v1/cameras/discover"]["post"]["responses"])

    def test_hub_discovery_schemas_equal_the_storage_components(self) -> None:
        import yaml
        hub = yaml.safe_load((ROOT / "openapi" / "hub.openapi.yaml").read_text(encoding="utf-8"))["components"]["schemas"]
        storage = yaml.safe_load((ROOT / "openapi" / "storage.openapi.yaml").read_text(encoding="utf-8"))["components"]["schemas"]
        for name in ("CameraDiscovery", "CameraDiscoveryPort"):
            with self.subTest(schema=name):
                self.assertEqual(hub[name], storage[name])

    def test_hub_discover_is_admin_only_with_a_recent_sign_in(self) -> None:
        import yaml
        hub = yaml.safe_load((ROOT / "openapi" / "hub.openapi.yaml").read_text(encoding="utf-8"))
        operation = hub["paths"]["/cameras/discover"]["post"]
        self.assertEqual(operation["x-access"], {"auth": "session", "roles": ["admin"], "recent_sign_in": True})
        self.assertEqual(operation["x-node-call"], ["storage POST /v1/cameras/discover"])
        self.assertIn("csrfToken", operation["security"][0])
