"""The hub's route list follows the operations the contract declares, and every route the hub serves
is either declared there or listed as internal with a reason."""

from pathlib import Path

import yaml
from fastapi import APIRouter, FastAPI
from starlette.routing import Route, WebSocketRoute

from picket_hub.contract_routes import CONTRACT_VERSION, INTERNAL, OPERATIONS
from tests.conftest import make_config, running

API = "/api/v1"
SPEC = Path(__file__).resolve().parents[3] / "contracts" / "openapi" / "hub.openapi.yaml"
METHODS = ("get", "put", "post", "patch", "delete")
HTTP_METHODS = {method.upper() for method in METHODS}


def specification() -> dict:
    return yaml.safe_load(SPEC.read_text(encoding="utf-8"))


def declared() -> set[tuple[str, str]]:
    return {(method.upper(), path) for path, item in specification()["paths"].items()
            for method in item if method in METHODS}


def routes_of(routes):
    """The routes in a route table. Newer FastAPI wraps an included router in one object that holds
    the router's own routes, so those are read in its place."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from routes_of(inner.routes)
        else:
            yield route


def served(app) -> set[tuple[str, str]]:
    """The operations the hub serves, from its route table. A route hidden from the OpenAPI schema is
    still listed. The catch-all that answers 501 and 404 is left out, and a websocket route is listed
    as WS, which no declared operation matches."""
    found = set()
    for route in routes_of(app.routes):
        path = getattr(route, "path", "")
        if not path.startswith(API) or "{rest" in path:
            continue
        if isinstance(route, WebSocketRoute):
            found.add(("WS", path[len(API):]))
        elif isinstance(route, Route):
            found |= {(method, path[len(API):]) for method in route.methods if method in HTTP_METHODS}
    return found


def test_a_route_hidden_from_the_schema_is_still_served_and_listed():
    app = FastAPI()
    router = APIRouter(prefix=API)

    @router.get("/hidden", include_in_schema=False)
    def hidden():
        return {}

    app.include_router(router)
    assert ("GET", "/hidden") in served(app)
    assert not any(path.endswith("/hidden") for path in app.openapi()["paths"])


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
    assert found <= set(OPERATIONS) | set(INTERNAL), sorted(found - set(OPERATIONS) - set(INTERNAL))
