import tomllib
from pathlib import Path

import pytest

from picket_hub import config as cfg

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "hub.toml"


def test_example_file_is_valid():
    config = cfg.load(EXAMPLE)
    assert config.listen_port == 18800
    assert config.cameras == (), "the example takes its cameras from the storage node"
    assert config.storage.expected_san.startswith("urn:picket:node:storage:")


def base() -> dict:
    data = tomllib.loads(EXAMPLE.read_text())
    data["cameras"] = [{"id": "cam01", "name": "Front", "restream_url": "rtsp://127.0.0.1:18554/cam01_sub"}]
    return data


@pytest.mark.parametrize("edit, message", [
    (lambda d: d.update(surprise=1), "unknown keys"),
    (lambda d: d["storage"].update(base_url="http://127.0.0.1:1"), "https"),
    (lambda d: d["storage"].update(node_id="Bad Id"), "node ID"),
    (lambda d: d.update(public_origin="https://hub.example/path"), "origin"),
    (lambda d: d["cameras"][0].update(restream_url="http://x/y"), "rtsp"),
    (lambda d: d["cameras"].append(dict(d["cameras"][0])), "twice"),
    (lambda d: d["live"].update(segment_seconds=0), "segment_seconds"),
    (lambda d: d.update(nodes={"poll_seconds": 0}), "poll_seconds"),
    (lambda d: d.update(nodes={"interval": 5}), "unknown keys"),
])
def test_bad_config_is_refused(edit, message):
    data = base()
    edit(data)
    with pytest.raises(cfg.ConfigError, match=message):
        cfg.parse(data, Path("/etc/picket"))


def test_relative_paths_resolve_against_the_file():
    config = cfg.parse(base(), Path("/srv/hub"))
    assert config.data_dir.is_absolute()
    assert str(config.storage.ca).startswith(("/srv/hub", "/"))


def test_node_polling_defaults_to_thirty_seconds():
    assert cfg.parse(base(), Path("/srv/hub")).nodes.poll_seconds == 30
    data = base()
    data["nodes"] = {"poll_seconds": 10}
    assert cfg.parse(data, Path("/srv/hub")).nodes.poll_seconds == 10


def test_optional_vision_node_uses_the_hub_identity_and_checks_its_endpoint():
    data = base()
    data["vision"] = {"base_url": "https://127.0.0.1:18690", "node_id": "vision-hub"}
    config = cfg.parse(data, Path("/srv/hub"))
    assert config.vision.node_id == "vision-hub"
    assert config.vision.expected_san == "urn:picket:node:vision:vision-hub"
    assert config.vision.client_cert == config.storage.client_cert
    for bad in ({"base_url": "http://127.0.0.1:1", "node_id": "vision-hub"},
                {"base_url": "https://127.0.0.1:1/path", "node_id": "vision-hub"},
                {"base_url": "https://127.0.0.1:1", "node_id": "Bad Id"},
                {"base_url": "https://127.0.0.1:1", "node_id": "storage-01"}):
        data["vision"] = bad
        with pytest.raises(cfg.ConfigError, match="vision"):
            cfg.parse(data, Path("/srv/hub"))


def test_cameras_are_optional_and_a_restream_url_is_an_override():
    data = base()
    data["cameras"] = [{"id": "cam01", "name": "Front"}]
    config = cfg.parse(data, Path("/srv/hub"))
    assert config.cameras[0].restream_url == ""
    del data["cameras"]
    assert cfg.parse(data, Path("/srv/hub")).cameras == ()


def test_fallback_urls_name_a_camera_and_an_rtsp_url():
    data = base()
    data["live"] = {"fallback_urls": {"cam01": "rtsp://127.0.0.1:18564/cam01_main"}}
    assert cfg.parse(data, Path("/srv/hub")).live.fallback_urls == {"cam01": "rtsp://127.0.0.1:18564/cam01_main"}
    for bad in ({"cam01": "http://x/y"}, {"Bad Id": "rtsp://x/y"}, ["cam01"]):
        data["live"] = {"fallback_urls": bad}
        with pytest.raises(cfg.ConfigError, match="fallback_urls"):
            cfg.parse(data, Path("/srv/hub"))
