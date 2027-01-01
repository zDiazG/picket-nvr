"""Hub backup archive: round trip, refusals and what is left out."""

import io
import json
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path

import pytest

from picket_hub import backup


def make_hub(root: Path) -> tuple[Path, Path, Path]:
    config = root / "etc" / "hub.toml"
    config.parent.mkdir(parents=True)
    config.write_text('data_dir = "/var/lib/picket/hub"\n', encoding="utf-8")
    dropins = root / "etc" / "hub.d"
    dropins.mkdir()
    (dropins / "10-extra.toml").write_text("# extra\n", encoding="utf-8")
    state = root / "state"
    (state / "live").mkdir(parents=True)
    (state / "live" / "socket-buffer").write_bytes(b"x" * 10)
    with closing(sqlite3.connect(state / "hub.sqlite3")) as db:
        db.execute("CREATE TABLE users (id TEXT, name TEXT)")
        db.execute("INSERT INTO users VALUES ('u1', 'alice')")
        db.commit()
    (state / "setup-token").write_text("secret-token\n", encoding="utf-8")
    creds = root / "credentials"
    creds.mkdir()
    (creds / "hub-identity-hmac").write_text("credential body", encoding="utf-8")
    return config, state, creds


def test_round_trip_keeps_the_database_and_config_and_leaves_live_out(tmp_path):
    config, state, creds = make_hub(tmp_path)
    archive = tmp_path / "out" / "hub.tar"
    manifest = backup.create(config_path=config, state_dir=state, output=archive, credentials_dir=creds)
    paths = {f["path"] for f in manifest["files"]}
    assert paths == {"state/hub.sqlite3", "state/setup-token", "config/hub.toml", "config/hub.d/10-extra.toml"}
    assert manifest["credentials"] == ["hub-identity-hmac"]
    assert manifest["component"] == "hub"
    with tarfile.open(archive) as tar:
        blob = b"".join(tar.extractfile(m).read() for m in tar.getmembers())
    assert b"credential body" not in blob, "credential contents are never read"

    target_state, target_etc = tmp_path / "restored" / "hub", tmp_path / "restored-etc"
    report = backup.restore(archive, state_dir=target_state, config_dir=target_etc, credentials_dir=creds)
    assert report["warnings"] == [] and report["restored"] == {"databases": 1, "state_files": 1, "config_files": 2,
                                                                "journal_entries": 0}
    with closing(sqlite3.connect(target_state / "hub.sqlite3")) as db:
        assert db.execute("SELECT name FROM users").fetchall() == [("alice",)]
    assert (target_etc / "hub.toml").read_text() == config.read_text()
    assert (target_etc / "hub.d" / "10-extra.toml").is_file()
    assert not (target_state / "live").exists()


def test_a_missing_credential_is_a_warning_with_exit_3(tmp_path, capsys):
    config, state, creds = make_hub(tmp_path)
    archive = tmp_path / "hub.tar"
    backup.create(config_path=config, state_dir=state, output=archive, credentials_dir=creds)
    empty = tmp_path / "nocreds"
    empty.mkdir()
    code = backup.main(["restore", str(archive), "--state-dir", str(tmp_path / "s"), "--config-dir",
                        str(tmp_path / "c"), "--credentials-dir", str(empty)])
    assert code == backup.EXIT_WARNINGS
    assert json.loads(capsys.readouterr().out)["credentials_missing"] == ["hub-identity-hmac"]


def test_a_non_empty_target_is_refused_until_replace_and_then_moved_aside(tmp_path):
    config, state, creds = make_hub(tmp_path)
    archive = tmp_path / "hub.tar"
    backup.create(config_path=config, state_dir=state, output=archive)
    with pytest.raises(backup.BackupError, match="not empty"):
        backup.restore(archive, state_dir=state, config_dir=config.parent)
    report = backup.restore(archive, state_dir=state, config_dir=config.parent, replace=True)
    assert any(".replaced-" in p for p in report["replaced"])
    assert all(Path(p).exists() for p in report["replaced"]), "old state is kept, never deleted"


def test_damage_is_detected(tmp_path):
    config, state, _ = make_hub(tmp_path)
    archive = tmp_path / "hub.tar"
    backup.create(config_path=config, state_dir=state, output=archive)
    data = bytearray(archive.read_bytes())
    at = data.find(b"data_dir")
    data[at] ^= 0x01
    archive.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError, match="checksum"):
        backup.verify(archive)
    assert backup.main(["verify", str(archive)]) == backup.EXIT_REFUSED


def test_an_archive_of_another_component_is_refused(tmp_path):
    config, state, _ = make_hub(tmp_path)
    archive = tmp_path / "hub.tar"
    backup.create(config_path=config, state_dir=state, output=archive)
    with tarfile.open(archive) as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
    manifest = json.loads(members["manifest.json"])
    manifest["component"] = "storage"
    members["manifest.json"] = json.dumps(manifest).encode()
    forged = tmp_path / "forged.tar"
    with tarfile.open(forged, "w:") as tar:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    with pytest.raises(backup.BackupError, match="not a hub backup"):
        backup.verify(forged)


def test_an_unsafe_name_in_the_manifest_is_refused(tmp_path):
    config, state, _ = make_hub(tmp_path)
    archive = tmp_path / "hub.tar"
    backup.create(config_path=config, state_dir=state, output=archive)
    with tarfile.open(archive) as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
    manifest = json.loads(members["manifest.json"])
    manifest["config"]["main"] = "/etc/passwd"
    members["manifest.json"] = json.dumps(manifest).encode()
    forged = tmp_path / "forged.tar"
    with tarfile.open(forged, "w:") as tar:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    with pytest.raises(backup.BackupError, match="unsafe"):
        backup.verify(forged)


def test_refusals_before_writing(tmp_path):
    config, state, _ = make_hub(tmp_path)
    out = tmp_path / "hub.tar"
    out.write_text("exists")
    with pytest.raises(backup.BackupError, match="already exists"):
        backup.create(config_path=config, state_dir=state, output=out)
    with pytest.raises(backup.BackupError, match="state directory"):
        backup.create(config_path=config, state_dir=tmp_path / "missing", output=tmp_path / "x.tar")
    config.write_text("not = = toml")
    with pytest.raises(backup.BackupError, match="TOML"):
        backup.create(config_path=config, state_dir=state, output=tmp_path / "y.tar")


def test_a_running_writer_does_not_break_the_copy(tmp_path):
    config, state, _ = make_hub(tmp_path)
    with closing(sqlite3.connect(state / "hub.sqlite3")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO users VALUES ('u2', 'bob')")
        writer.commit()
        archive = tmp_path / "hub.tar"
        backup.create(config_path=config, state_dir=state, output=archive)
    restored = tmp_path / "r"
    backup.restore(archive, state_dir=restored, config_dir=tmp_path / "rc")
    with closing(sqlite3.connect(restored / "hub.sqlite3")) as db:
        assert sorted(db.execute("SELECT name FROM users").fetchall()) == [("alice",), ("bob",)]
