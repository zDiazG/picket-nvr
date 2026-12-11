"""The hub's route list follows the operations the contract declares, and every route the hub serves
is either declared there or listed as internal with a reason."""

from pathlib import Path

import yaml
from fastapi.routing import APIRoute

from picket_hub.contract_routes import CONTRACT_VERSION, INTERNAL, OPERATIONS
from tests.conftest import make_config, running

API = "/api/v1"
SPEC = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "hub.openapi.yaml"
METHODS = ("get", "put", "post", "patch", "delete")


def specification() -> dict:
    return yaml.safe_load(SPEC.read_text(encoding="utf-8"))


def declared() -> set[tuple[str, str]]:
    return {(method.upper(), path) for path, item in specification()["paths"].items()
            for method in item if method in METHODS}


def served(app) -> set[tuple[str, str]]:
    found = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith(API) or ":path}" in route.path:
            continue   # the catch-all that answers 501 and 404 is not a route of its own
        for method in route.methods - {"HEAD"}:
            found.add((method, route.path[len(API):]))
    return found


def test_the_route_list_is_the_declared_operations():
    assert len(OPERATIONS) == len(set(OPERATIONS))
    assert set(OPERATIONS) == declared(), sorted(set(OPERATIONS) ^ declared())


def test_the_contract_version_is_the_specification_version():
    assert CONTRACT_VERSION == specification()["info"]["version"]


def test_an_internal_route_is_not_declared():
    assert not set(INTERNAL) & declared()


def test_every_route_the_hub_serves_is_declared_or_internal(tmp_path, pki):
    with running(make_config(tmp_path, pki)) as (app, _browser):
        found = served(app)
    assert ("GET", "/me") in found, "the walk over the routes found the API"
    assert ("GET", "/session") in found, "the internal alias is served, so the list must say so"
    assert found <= set(OPERATIONS) | set(INTERNAL), sorted(found - set(OPERATIONS) - set(INTERNAL))
