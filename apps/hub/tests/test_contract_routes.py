"""The hub's route list follows the operations the contract declares, and every route the hub serves
is either declared there or listed as internal with a reason."""

from pathlib import Path

import yaml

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
    """The operations the hub serves, from its own OpenAPI document. The catch-all that answers 501
    and 404 is left out. A route hidden from the schema would not be checked."""
    found = set()
    for path, item in app.openapi()["paths"].items():
        if not path.startswith(API) or "{rest}" in path:
            continue
        found |= {(method.upper(), path[len(API):]) for method in item if method in METHODS}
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
