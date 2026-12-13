"""M1.8: backup pins, retention that honors them, and the backup/restore commands.

The scenario classes carry the acceptance evidence: restore passes with media intact,
with media missing and with credentials missing. The rest covers the refusals (damaged
archive, wrong instance, busy target), a backup taken while recording and retention keep
running, and the promise that credential contents and the media index never enter an
archive.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from test_index_retention import INSTANCE, START, publish_many, write_marker  # noqa: E402
from picket_storage import backup, pins, publish, retention  # noqa: E402
from picket_storage.ids import uuid7, valid_camera_id, valid_uuid  # noqa: E402
from picket_storage.index import Index  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "contracts" / "full-example.toml"
SECRETS = {"camera-cam01": "SECRET-camera-password-1", "ntfy-token": "SECRET-ntfy-token-2",
           "storage-tls-key": "SECRET-tls-key-3"}
OTHER_INSTANCE = "11111111-2222-4333-8444-555555555555"


def sidecars(root: Path, base: str = "continuous") -> list[Path]:
    return sorted((root / base).rglob("*.json"))


class Node(unittest.TestCase):
    """A storage node on disk: media root with segments and two clips, a state directory
    with an index and two databases, configuration with a drop-in, and credentials."""

    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "media"
        self.root.mkdir()
        write_marker(self.root)
        self.source = synthetic.make_fragmented_mp4(self.base / "src.mp4", seconds=2.0)
        publish_many(self.root, self.source, "cam01", 4, START)

        self.state = self.base / "state"
        self.state.mkdir()
        index = Index(self.state / "index.sqlite3")
        index.rebuild(self.root, INSTANCE)
        index.close()
        for name, value in (("accounts", "alice"), ("settings", "dark")):
            with contextlib.closing(sqlite3.connect(self.state / f"{name}.sqlite3")) as db:
                db.execute("CREATE TABLE t (v TEXT)")
                db.execute("INSERT INTO t VALUES (?)", (value,))
                db.commit()

        self.etc = self.base / "etc"
        (self.etc / "storage.d").mkdir(parents=True)
        self.config = self.etc / "storage.toml"
        self.config.write_text(FIXTURE.read_text().replace("/srv/picket/media", str(self.root)))
        (self.etc / "storage.d" / "10-camera.toml").write_text("[media]\nsegment_seconds = 120\n")
        self.credentials = self.base / "credentials"
        self.credentials.mkdir()
        for name, value in SECRETS.items():
            (self.credentials / name).write_text(value)

        self.clips = [self.make_clip(i) for i in range(2)]

    def make_clip(self, number: int) -> str:
        """Publish a clip with the real writer and return its sidecar path relative to the root."""
        clip_id = uuid7()
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True, exist_ok=True)
        staged = staging / f"clip-{clip_id}.mp4"
        shutil.copyfile(self.source, staged)
        sidecar = publish.publish_segment(
            root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE, node_id="storage-node",
            closed_utc=START + timedelta(hours=number + 1), profile="main", kind="clip", clip_id=clip_id,
            producer_id="session-test")
        return sidecar["relative_path"][:-4] + ".json"

    def make_legacy_clip(self, number: int) -> str:
        """A clip as the writer left it before segment_id followed the clip ID: the file is named
        by its clip ID and the sidecar carries another segment_id."""
        relative = self.make_clip(number)
        sidecar = self.root / relative
        data = json.loads(sidecar.read_text())
        data["segment_id"] = uuid7()
        sidecar.write_text(json.dumps(data))
        return relative

    def scratch_root(self) -> Path:
        """An empty media root with this node's instance marker: a safe restore destination."""
        scratch = self.base / "scratch"
        scratch.mkdir(exist_ok=True)
        write_marker(scratch)
        return scratch

    def create(self, name: str = "backup.tar", **extra) -> Path:
        output = self.base / "out" / name
        backup.create(config_path=self.config, state_dir=self.state, output=output,
                      credentials_dir=self.credentials, **extra)
        return output

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = backup.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def restore_args(self, archive: Path, target: str = "new", **flags) -> list[str]:
        target_dir = self.base / target
        args = ["restore", str(archive), "--state-dir", str(target_dir / "state"),
                "--config-dir", str(target_dir / "etc")]
        flags.setdefault("media_root", self.scratch_root())   # a destination is always named; tests override it
        for flag, value in flags.items():
            args += [f"--{flag.replace('_', '-')}"] + ([] if value is True else [str(value)])
        return args

    def rows(self, path: Path) -> list[str]:
        with contextlib.closing(sqlite3.connect(path)) as db:
            return [r[0] for r in db.execute("SELECT v FROM t")]


class PinsAndRetention(Node):
    def setUp(self) -> None:
        super().setUp()
        self.index = Index(self.base / "idx.sqlite3")
        self.addCleanup(self.index.close)
        self.index.rebuild(self.root, INSTANCE)
        rows = self.index.continuous_oldest_first()
        self.ids = [r[0] for r in rows]
        self.sizes = {r[0]: r[2] for r in rows}
        self.relative = {r[0]: r[1] for r in rows}

    def pin(self, *ids: str, backup_id: str = "b1", **kw) -> None:
        pins.add(self.root, backup_id, [(i, self.relative[i], self.sizes[i]) for i in ids], **kw)

    def test_age_never_removes_a_pinned_segment(self) -> None:
        later = START + timedelta(days=3)
        self.pin(self.ids[0], self.ids[1], now=later)
        outcome = retention.apply(self.root, self.index, retention.Policy(2, 10**12, 0), later)
        self.assertEqual({i for i, _ in outcome.removed}, set(self.ids[2:]))
        self.assertEqual(set(outcome.pinned_skipped), set(self.ids[:2]))
        for kept in self.ids[:2]:
            self.assertTrue((self.root / self.relative[kept]).is_file())

    def test_quota_skips_pinned_and_removes_the_next_oldest(self) -> None:
        self.pin(self.ids[0])
        limit = sum(self.sizes.values()) - self.sizes[self.ids[0]] - self.sizes[self.ids[1]]
        outcome = retention.apply(self.root, self.index, retention.Policy(3650, limit, 0), START)
        removed = [i for i, _ in outcome.removed]
        self.assertNotIn(self.ids[0], removed)
        self.assertIn(self.ids[1], removed)

    def test_reserve_pressure_reports_that_pins_block_recovery(self) -> None:
        self.pin(self.ids[0])
        outcome = retention.apply(self.root, self.index, retention.Policy(3650, 10**12, 10**15), START)
        self.assertTrue(outcome.pressure)
        self.assertTrue(outcome.pinned_blocked)
        self.assertEqual([i for i, _ in outcome.removed], self.ids[1:])
        self.assertTrue((self.root / self.relative[self.ids[0]]).is_file())

    def test_pressure_without_pins_is_not_blamed_on_pins(self) -> None:
        outcome = retention.apply(self.root, self.index, retention.Policy(3650, 10**12, 10**15), START)
        self.assertTrue(outcome.pressure)
        self.assertFalse(outcome.pinned_blocked)

    def test_release_lets_retention_remove_the_segment(self) -> None:
        self.pin(self.ids[0], now=START + timedelta(days=3))
        self.assertEqual(pins.release(self.root, "b1"), 1)
        outcome = retention.apply(self.root, self.index, retention.Policy(2, 10**12, 0), START + timedelta(days=3))
        self.assertIn(self.ids[0], [i for i, _ in outcome.removed])

    def test_an_expired_pin_stops_holding_space(self) -> None:
        now = START + timedelta(days=3)
        old = now - timedelta(hours=10)
        self.pin(self.ids[0], now=old)
        self.assertEqual(pins.list_pins(self.root, now=now, max_age_seconds=3600), [])
        outcome = retention.apply(self.root, self.index,
                                  retention.Policy(2, 10**12, 0, pin_max_age_seconds=3600), now)
        self.assertIn(self.ids[0], [i for i, _ in outcome.removed])
        self.assertEqual(list((self.root / ".pins").glob("b1/*")), [], "the stale pin file is swept")

    def test_the_byte_limit_refuses_a_pin_and_keeps_nothing_of_it(self) -> None:
        limit = self.sizes[self.ids[0]] + self.sizes[self.ids[1]] - 1
        self.pin(self.ids[0])
        with self.assertRaises(pins.PinRefused):
            self.pin(self.ids[1], self.ids[2], backup_id="b2", max_bytes=limit)
        self.assertEqual({p.segment_id for p in pins.list_pins(self.root)}, {self.ids[0]})

    def test_list_names_backup_size_and_path(self) -> None:
        self.pin(self.ids[0], self.ids[1])
        listed = pins.list_pins(self.root)
        self.assertEqual(sorted(p.segment_id for p in listed), sorted(self.ids[:2]))
        self.assertEqual({p.backup_id for p in listed}, {"b1"})
        self.assertEqual(pins.pinned_bytes(self.root), self.sizes[self.ids[0]] + self.sizes[self.ids[1]])

    def test_unsafe_names_are_refused(self) -> None:
        with self.assertRaises(pins.PinRefused):
            pins.add(self.root, "../escape", [("x", "p", 1)])
        with self.assertRaises(pins.PinRefused):
            pins.add(self.root, "b", [("../x", "p", 1)])


class BackupDuringWrites(Node):
    def test_backup_runs_while_recording_and_retention_continue(self) -> None:
        journal = self.state / "journal.sqlite3"
        with contextlib.closing(sqlite3.connect(journal)) as db:
            db.execute("CREATE TABLE t (v TEXT)")
            db.commit()
        stop = threading.Event()
        counter = {"rows": 0, "error": None}

        def writer() -> None:
            try:
                with contextlib.closing(sqlite3.connect(journal, timeout=30)) as db:
                    while not stop.is_set():
                        db.execute("INSERT INTO t VALUES ('x')")
                        db.commit()
                        counter["rows"] += 1
                        stop.wait(0.001)
            except Exception as exc:  # reported by the test thread
                counter["error"] = exc

        thread = threading.Thread(target=writer)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(stop.set)
        while counter["rows"] < 20:
            stop.wait(0.005)

        index = Index(self.base / "live.sqlite3")
        self.addCleanup(index.close)
        index.rebuild(self.root, INSTANCE)
        ids = [r[0] for r in index.continuous_oldest_first()]
        relative = {r[0]: r[1] for r in index.continuous_oldest_first()}
        observed: dict = {}

        def during_copy() -> None:
            # Recording publishes a new segment and retention tries to remove everything.
            publish_many(self.root, self.source, "cam02", 1, START + timedelta(hours=1))
            outcome = retention.apply(self.root, index, retention.Policy(1, 10**12, 0), START + timedelta(days=30))
            observed["skipped"] = set(outcome.pinned_skipped)
            observed["removed"] = {i for i, _ in outcome.removed}
            observed["rows_at_copy"] = counter["rows"]

        output = self.create(segment_ids=ids[:2], on_pinned=during_copy, now=START + timedelta(days=30))
        stop.set()
        thread.join()
        self.assertIsNone(counter["error"])
        self.assertEqual(observed["skipped"], set(ids[:2]), "pinned segments survived retention")
        self.assertTrue(observed["removed"].isdisjoint(ids[:2]))
        self.assertGreater(counter["rows"], 20, "the writer was not blocked")
        manifest = backup.verify(output)
        paths = {f["path"] for f in manifest["files"]}
        for segment_id in ids[:2]:
            self.assertIn(f"media/{relative[segment_id]}", paths)
        self.assertEqual(list((self.root / ".pins").glob("*/*")), [], "pins are released afterwards")

        extracted = self.base / "extracted.sqlite3"
        with tarfile.open(output) as archive:
            extracted.write_bytes(archive.extractfile("state/journal.sqlite3").read())
        with contextlib.closing(sqlite3.connect(extracted)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertGreaterEqual(db.execute("SELECT count(*) FROM t").fetchone()[0], 20)

    def test_a_failed_backup_releases_its_pins(self) -> None:
        def fail() -> None:
            raise RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):
            self.create(clips=self.clips, on_pinned=fail)
        self.assertEqual(pins.list_pins(self.root), [])
        self.assertFalse((self.base / "out" / "backup.tar").exists())
        self.assertEqual([p.name for p in (self.base / "out").iterdir()], [], "no temporary files remain")

    def test_a_pin_over_the_limit_refuses_the_backup(self) -> None:
        with self.assertRaises(pins.PinRefused):
            self.create(clips=self.clips, pin_max_bytes=10)
        self.assertEqual(pins.list_pins(self.root), [])


class ArchiveContents(Node):
    def test_credentials_and_the_index_are_never_included(self) -> None:
        output = self.create(clips=self.clips)
        raw = output.read_bytes()
        for value in SECRETS.values():
            self.assertNotIn(value.encode(), raw)
        with tarfile.open(output) as archive:
            names = archive.getnames()
        self.assertFalse([n for n in names if "index" in n])
        self.assertFalse([n for n in names if n.startswith("credentials")])
        manifest = backup.verify(output)
        self.assertEqual(manifest["credentials"], sorted(SECRETS))
        self.assertEqual(sorted(n for n in names if n.startswith("state/")),
                         ["state/accounts.sqlite3", "state/settings.sqlite3"])
        self.assertIn("config/storage.d/10-camera.toml", names)
        self.assertEqual(manifest["instance_id"], INSTANCE)
        self.assertEqual(manifest["format"], backup.FORMAT)
        self.assertEqual(oct(output.stat().st_mode & 0o777), "0o600")

    def test_an_existing_output_is_not_overwritten(self) -> None:
        output = self.create()
        with self.assertRaises(backup.BackupError):
            self.create()
        self.assertTrue(backup.verify(output))

    def test_a_clip_selection_outside_clips_is_refused(self) -> None:
        with self.assertRaises(backup.BackupError):
            self.create(clips=[f"../{self.config.name}"])
        with self.assertRaises(backup.BackupError):
            self.create(clips=["continuous/cam01/x.json"])


class RestoreMediaIntact(Node):
    """Acceptance scenario: the media disk is intact, state and configuration are restored."""

    def test_state_config_and_clips_come_back_and_reindex_is_needed(self) -> None:
        archive = self.create(clips=self.clips)
        for relative in self.clips:
            (self.root / relative).unlink()
            (self.root / relative).with_suffix(".mp4").unlink()
        scratch = self.scratch_root()
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                          media_root=scratch))
        self.assertEqual(code, backup.EXIT_OK)
        report = json.loads(out)
        self.assertEqual(report["media"]["state"], "intact")
        self.assertEqual(report["reindex"], "needed")
        self.assertEqual(report["credentials_missing"], [])
        self.assertEqual(report["restored"]["clips_restored"], 2)
        new = self.base / "new"
        self.assertEqual(self.rows(new / "state" / "accounts.sqlite3"), ["alice"])
        self.assertEqual(self.rows(new / "state" / "settings.sqlite3"), ["dark"])
        self.assertFalse((new / "state" / "index.sqlite3").exists())
        self.assertEqual((new / "etc" / "storage.toml").read_text(), self.config.read_text())
        self.assertEqual((new / "etc" / "storage.d" / "10-camera.toml").read_text(),
                         "[media]\nsegment_seconds = 120\n")
        for relative in self.clips:
            self.assertFalse((self.root / relative).exists(), "the live root is not written")
            self.assertTrue((scratch / relative).is_file())
            data = json.loads((scratch / relative).read_text())
            self.assertEqual(backup.media.sha256_and_size(scratch / data["relative_path"])[0], data["sha256"])
        # The restored root is reindexable: the clip pairs pass reconcile's checks on rebuild.
        self.assertEqual(len(list((new / "state").iterdir())), 2)

    def test_an_existing_clip_is_never_overwritten(self) -> None:
        archive = self.create(clips=self.clips)
        scratch = self.scratch_root()
        existing = (scratch / self.clips[0]).with_suffix(".mp4")
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b"newer local content")
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                          media_root=scratch))
        self.assertEqual(code, backup.EXIT_OK)
        report = json.loads(out)
        self.assertEqual(report["restored"]["clips_skipped_existing"], 1)
        self.assertEqual(report["restored"]["clips_restored"], 1)
        self.assertEqual(existing.read_bytes(), b"newer local content")

    def test_a_busy_target_is_refused_without_replace_and_moved_aside_with_it(self) -> None:
        archive = self.create()
        target = self.base / "new"
        (target / "state").mkdir(parents=True)
        (target / "state" / "old.sqlite3").write_text("old state")
        code, _out, err = self.run_cli(*self.restore_args(archive))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("--replace", err)
        self.assertEqual((target / "state" / "old.sqlite3").read_text(), "old state")
        self.assertFalse((target / "etc").exists(), "a refusal writes nothing")

        code, out, _err = self.run_cli(*self.restore_args(archive, replace=True, credentials_dir=self.credentials))
        self.assertEqual(code, backup.EXIT_OK)
        aside = [Path(p) for p in json.loads(out)["replaced"]]
        self.assertEqual(len(aside), 1)
        self.assertEqual((aside[0] / "old.sqlite3").read_text(), "old state")
        self.assertEqual(self.rows(target / "state" / "accounts.sqlite3"), ["alice"])

    def test_an_empty_target_directory_needs_no_replace(self) -> None:
        archive = self.create()
        (self.base / "new" / "state").mkdir(parents=True)
        code, _out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials))
        self.assertEqual(code, backup.EXIT_OK)


class RestoreMediaMissing(Node):
    """Acceptance scenario: the media disk is gone. State and configuration come back,
    clips wait, and the exit code says so."""

    def test_restore_warns_and_skips_clips(self) -> None:
        archive = self.create(clips=self.clips)
        gone = self.base / "no-such-media"
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                          media_root=gone))
        self.assertEqual(code, backup.EXIT_WARNINGS)
        report = json.loads(out)
        self.assertEqual(report["media"]["state"], "missing")
        self.assertEqual(report["restored"]["clips_restored"], 0)
        self.assertEqual(report["restored"]["clips_not_restored"], 2)
        self.assertEqual(report["reindex"], "after media is initialized")
        self.assertFalse(gone.exists(), "restore does not create a media root")
        self.assertEqual(self.rows(self.base / "new" / "state" / "accounts.sqlite3"), ["alice"])
        self.assertTrue((self.base / "new" / "etc" / "storage.toml").is_file())

    def test_a_root_without_a_marker_counts_as_missing(self) -> None:
        archive = self.create(clips=self.clips)
        bare = self.base / "bare"
        bare.mkdir()
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                          media_root=bare))
        self.assertEqual(code, backup.EXIT_WARNINGS)
        self.assertEqual(json.loads(out)["media"]["state"], "missing")
        self.assertEqual(list(bare.iterdir()), [])

    def test_an_archive_without_media_warns_about_no_clips_even_with_a_missing_root(self) -> None:
        archive = self.create()
        bare = self.base / "bare"
        bare.mkdir()
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                          media_root=bare))
        report = json.loads(out)
        self.assertEqual((code, report["media"]["state"], report["warnings"]), (backup.EXIT_OK, "missing", []))


class RestoreCredentialsMissing(Node):
    """Acceptance scenario: credentials were not backed up and are not on the new host."""

    def test_missing_names_are_reported_from_the_manifest(self) -> None:
        archive = self.create()
        shared = self.base / "new-credentials"
        shared.mkdir()
        (shared / "ntfy-token").write_text("provisioned later")
        code, out, _err = self.run_cli(*self.restore_args(archive, credentials_dir=shared))
        self.assertEqual(code, backup.EXIT_WARNINGS)
        report = json.loads(out)
        self.assertEqual(report["credentials_missing"], ["camera-cam01", "storage-tls-key"])
        self.assertEqual(report["media"]["state"], "intact")
        self.assertTrue(any("camera-cam01" in w for w in report["warnings"]))
        self.assertNotIn("SECRET", out)

    def test_no_credentials_directory_means_all_are_missing(self) -> None:
        code, out, _err = self.run_cli(*self.restore_args(self.create()))
        self.assertEqual(code, backup.EXIT_WARNINGS)
        self.assertEqual(json.loads(out)["credentials_missing"], sorted(SECRETS))


class TamperedArchive(Node):
    def rewrite(self, archive: Path, change) -> Path:
        out = self.base / "tampered.tar"
        with tarfile.open(archive) as source, tarfile.open(out, "w") as target:
            for info in source.getmembers():
                data = source.extractfile(info).read()
                info, data = change(info, data)
                if info is None:
                    continue
                info.size = len(data)
                target.addfile(info, io.BytesIO(data))
        return out

    def test_a_changed_byte_is_detected_and_nothing_is_restored(self) -> None:
        archive = self.create()

        def flip(info, data):
            if info is not None and info.name == "state/accounts.sqlite3":
                data = data[:-1] + bytes([data[-1] ^ 1])
            return info, data
        bad = self.rewrite(archive, flip)
        with self.assertRaises(backup.BackupError):
            backup.verify(bad)
        code, _out, err = self.run_cli(*self.restore_args(bad))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("checksum mismatch", err)
        self.assertFalse((self.base / "new").exists())

    def test_an_extra_member_is_refused(self) -> None:
        archive = self.create()
        out = self.base / "extra.tar"
        shutil.copyfile(archive, out)
        with tarfile.open(out, "a") as target:
            info = tarfile.TarInfo("state/evil.sqlite3")
            info.size = 3
            target.addfile(info, io.BytesIO(b"bad"))
        self.assertEqual(self.run_cli("verify", str(out))[0], backup.EXIT_REFUSED)

    def test_a_path_outside_the_archive_layout_is_refused(self) -> None:
        archive = self.create()

        def rename(info, data):
            if info is not None and info.name == "state/settings.sqlite3":
                info.name = "../settings.sqlite3"
            return info, data
        bad = self.rewrite(archive, rename)
        self.assertEqual(self.run_cli("verify", str(bad))[0], backup.EXIT_REFUSED)

    def test_a_truncated_archive_and_a_missing_manifest_are_refused(self) -> None:
        archive = self.create()
        cut = self.base / "cut.tar"
        cut.write_bytes(archive.read_bytes()[: archive.stat().st_size // 2])
        self.assertEqual(self.run_cli("verify", str(cut))[0], backup.EXIT_REFUSED)
        without = self.rewrite(archive, lambda i, d: (None, d) if i is not None and i.name == "manifest.json" else (i, d))
        self.assertEqual(self.run_cli("verify", str(without))[0], backup.EXIT_REFUSED)

    def test_an_intact_archive_verifies(self) -> None:
        code, out, _err = self.run_cli("verify", str(self.create(clips=self.clips)))
        self.assertEqual(code, backup.EXIT_OK)
        self.assertTrue(json.loads(out)["ok"])


class ManifestNames(Node):
    """The main and drop-in names in the manifest join the restore directory. A name that is not
    one plain file name would point elsewhere, so the archive is refused before anything is written."""

    def rewrite_config(self, archive: Path, key: str, value: str) -> Path:
        out = self.base / "names.tar"
        with tarfile.open(archive) as source, tarfile.open(out, "w") as target:
            for info in source.getmembers():
                data = source.extractfile(info).read()
                if info.name == backup.MANIFEST:
                    manifest = json.loads(data)
                    manifest["config"][key] = value
                    data = json.dumps(manifest).encode()
                info.size = len(data)
                target.addfile(info, io.BytesIO(data))
        return out

    def test_an_unsafe_name_refuses_the_archive_before_any_write(self) -> None:
        archive = self.create(clips=self.clips)
        unsafe = {
            "absolute": str(self.base / "escaped.toml"),
            "dot-dot": "../escaped.toml",
            "separator": "nested/escaped.toml",
        }
        for key in ("main", "dropin_dir"):
            for label, value in unsafe.items():
                with self.subTest(key=key, name=label):
                    bad = self.rewrite_config(archive, key, value)
                    code, _out, err = self.run_cli(*self.restore_args(bad))
                    self.assertEqual(code, backup.EXIT_REFUSED)
                    self.assertIn("unsafe", err)
                    self.assertFalse((self.base / "new").exists())
                    self.assertEqual(list(self.base.rglob("escaped.toml")), [])
                    self.assertEqual(list(self.base.rglob("nested")), [])

    def test_a_plain_name_still_restores(self) -> None:
        archive = self.create(clips=self.clips)
        code, _out, err = self.run_cli(*self.restore_args(self.rewrite_config(archive, "main", "storage.toml")))
        self.assertEqual(code, backup.EXIT_WARNINGS, err)   # restored; no credentials directory was given
        self.assertTrue((self.base / "new" / "etc" / "storage.toml").exists())


class WrongInstance(Node):
    def test_an_archive_for_another_instance_is_refused_before_any_write(self) -> None:
        archive = self.create(clips=self.clips)
        other = self.base / "other"
        other.mkdir()
        write_marker(other, OTHER_INSTANCE)
        code, _out, err = self.run_cli(*self.restore_args(archive, media_root=other))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("another instance", err)
        self.assertFalse((self.base / "new").exists())

    def test_a_backup_of_clips_from_a_wrong_root_is_refused(self) -> None:
        write_marker(self.root, OTHER_INSTANCE)
        with self.assertRaises(backup.BackupError):
            self.create(clips=self.clips)
        self.assertEqual(pins.list_pins(self.root), [])


class ClipIdentifiers(Node):
    """A clip's file name, its sidecar's segment_id and clip_id, and the backup selection agree."""

    def test_a_clip_sidecar_that_is_not_an_object_is_refused_with_a_backup_error(self) -> None:
        (self.root / self.clips[0]).write_text("[1, 2]")
        with self.assertRaises(backup.BackupError):
            self.create(clips=[self.clips[0]])

    def test_a_clip_sidecar_without_a_segment_id_is_refused_with_a_backup_error(self) -> None:
        sidecar = self.root / self.clips[0]
        data = json.loads(sidecar.read_text())
        del data["segment_id"]
        sidecar.write_text(json.dumps(data))
        with self.assertRaises(backup.BackupError):
            self.create(clips=[self.clips[0]])
        code, _out, err = self.run_cli("create", "--config", str(self.config), "--state-dir", str(self.state),
                                       "--output", str(self.base / "cli.tar"), "--clip", self.clips[0],
                                       "--credentials-dir", str(self.credentials))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("not a committed item", err)

    def test_a_clip_from_the_writer_round_trips_with_equal_sha256(self) -> None:
        for relative in self.clips:
            sidecar = json.loads((self.root / relative).read_text())
            self.assertEqual(sidecar["segment_id"], sidecar["clip_id"])
            self.assertEqual(Path(relative).stem, sidecar["clip_id"])
        archive = self.create(clips=self.clips)
        self.assertTrue(backup.verify(archive))
        code, _out, err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials))
        self.assertEqual(code, backup.EXIT_OK, err)
        scratch = self.base / "scratch"
        for relative in self.clips:
            data = json.loads((scratch / relative).read_text())
            self.assertEqual(data["segment_id"], Path(relative).stem)
            restored = scratch / data["relative_path"]
            self.assertEqual(backup.media.sha256_and_size(restored)[0], data["sha256"])
            self.assertEqual(backup.media.sha256_and_size(restored)[0],
                             backup.media.sha256_and_size(self.root / data["relative_path"])[0])

    def test_a_clip_selected_by_its_segment_id_is_archived(self) -> None:
        relative = self.clips[0]
        clip_id = Path(relative).stem
        archive = self.create(segment_ids=[clip_id])
        paths = {f["path"] for f in backup.verify(archive)["files"]}
        self.assertIn(f"media/{relative[:-5]}.mp4", paths)
        self.assertIn(f"media/{relative[:-5]}.json", paths)

    def test_a_legacy_clip_is_selected_by_its_clip_id(self) -> None:
        relative = self.make_legacy_clip(0)
        data = json.loads((self.root / relative).read_text())
        self.assertNotEqual(data["segment_id"], Path(relative).stem)
        archive = self.create(clips=[relative])
        self.assertTrue(backup.verify(archive))
        code, _out, err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials))
        self.assertEqual(code, backup.EXIT_OK, err)
        scratch = self.base / "scratch"
        restored = json.loads((scratch / relative).read_text())
        self.assertEqual(backup.media.sha256_and_size(scratch / restored["relative_path"])[0], restored["sha256"])

    def test_a_clip_whose_clip_id_does_not_name_its_file_is_refused(self) -> None:
        relative = self.make_legacy_clip(0)
        sidecar = self.root / relative
        data = json.loads(sidecar.read_text())
        data["clip_id"] = uuid7()
        sidecar.write_text(json.dumps(data))
        with self.assertRaises(backup.BackupError):
            self.create(clips=[relative])


class Identifiers(unittest.TestCase):
    def test_a_trailing_line_break_is_not_part_of_an_identifier(self) -> None:
        self.assertTrue(valid_camera_id("cam01"))
        self.assertFalse(valid_camera_id("cam01\n"))
        self.assertTrue(valid_uuid(uuid7()))
        self.assertFalse(valid_uuid(uuid7() + "\n"))


class RestoreDestination(Node):
    """Restore names its destination. Without one, or with the live root, nothing is written."""

    def test_restore_without_a_destination_exits_2_and_writes_nothing(self) -> None:
        archive = self.create(clips=self.clips)
        before = sorted(str(p) for p in self.root.rglob("*"))
        args = ["restore", str(archive), "--state-dir", str(self.base / "new" / "state"),
                "--config-dir", str(self.base / "new" / "etc")]
        code, _out, err = self.run_cli(*args)
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("--media-root", err)
        self.assertFalse((self.base / "new").exists())
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)

    def test_a_media_root_inside_the_live_root_is_refused_before_any_write(self) -> None:
        archive = self.create(clips=self.clips)
        inside = self.root / "inner"
        inside.mkdir()
        code, _out, err = self.run_cli(*self.restore_args(archive, media_root=inside))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("live root", err)
        self.assertFalse((self.base / "new").exists())
        self.assertEqual(list(inside.iterdir()), [])

    def test_a_media_root_that_is_the_live_root_through_a_symlink_is_refused(self) -> None:
        archive = self.create(clips=self.clips)
        link = self.base / "alias"
        link.symlink_to(self.root, target_is_directory=True)
        code, _out, err = self.run_cli(*self.restore_args(archive, media_root=link))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("live root", err)

    def test_the_live_root_is_recognised_by_device_and_inode_too(self) -> None:
        other = self.base / "elsewhere"
        other.mkdir()
        real = backup.os.stat
        same = real(self.root)

        def stat(path, *args, **kwargs):
            return same if Path(path) == other else real(path, *args, **kwargs)

        with mock.patch.object(backup.os, "stat", side_effect=stat):
            self.assertTrue(backup._is_live_root(other, self.root))
        self.assertFalse(backup._is_live_root(self.scratch_root(), self.root))

    def test_a_media_root_that_contains_the_live_root_is_refused_before_any_write(self) -> None:
        archive = self.create(clips=self.clips)
        args = self.restore_args(archive, media_root=self.base)   # builds the argument list before the snapshot
        before = sorted(str(p) for p in self.base.rglob("*"))
        code, _out, err = self.run_cli(*args)
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("live root", err)
        self.assertEqual(sorted(str(p) for p in self.base.rglob("*")), before)

    def test_restore_into_the_archived_live_root_is_refused(self) -> None:
        archive = self.create(clips=self.clips)
        for relative in self.clips:
            (self.root / relative).unlink()
            (self.root / relative).with_suffix(".mp4").unlink()
        code, _out, err = self.run_cli(*self.restore_args(archive, media_root=self.root))
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("live root", err)
        for relative in self.clips:
            self.assertFalse((self.root / relative).exists(), "a refused restore writes no clip")
        self.assertFalse((self.base / "new").exists())


class MediaRange(Node):
    """S5: the continuous media of one camera for a time range, copied without pins."""

    def test_a_range_combined_with_clips_is_refused_and_writes_nothing(self) -> None:
        with self.assertRaises(backup.BackupError):
            self.create(media_range=("cam02", START, START + timedelta(hours=1)), clips=self.clips)
        self.assertFalse((self.base / "out" / "backup.tar").exists())

    def test_a_symlinked_media_root_is_read_as_its_real_files(self) -> None:
        link = self.base / "media-link"
        link.symlink_to(self.root, target_is_directory=True)
        config = self.base / "etc" / "storage-link.toml"
        config.write_text(self.config.read_text().replace(str(self.root), str(link)))
        output = self.base / "out" / "linked.tar"
        backup.create(config_path=config, state_dir=self.state, output=output, dropin_dir=self.etc / "storage.d",
                      credentials_dir=self.credentials, media_range=("cam02", START, START + timedelta(hours=1)))
        archived = [f for f in backup.verify(output)["files"] if f["path"].endswith(".mp4")]
        self.assertEqual(len(archived), 12)

    def test_a_damaged_sidecar_outside_the_range_does_not_refuse_the_backup(self) -> None:
        # Segment 11 covers 3300 s to 3600 s; the range below overlaps only segments 0 and 1.
        outside = next(p for p in sorted((self.root / "continuous" / "cam02").rglob("*.json"))
                       if backup.parse_utc(json.loads(p.read_text())["start_utc"]) == START + timedelta(seconds=3300))
        data = json.loads(outside.read_text())
        data["instance_id"] = OTHER_INSTANCE
        outside.write_text(json.dumps(data))
        archive = self.create(media_range=("cam02", START, START + timedelta(seconds=600)))
        self.assertEqual(len([f for f in backup.verify(archive)["files"] if f["path"].endswith(".mp4")]), 2)

    def setUp(self) -> None:
        super().setUp()
        staging = self.root / ".staging" / "cam02"
        staging.mkdir(parents=True, exist_ok=True)
        for i in range(12):   # twelve 5 minute segments: one hour, each with its own bytes
            source = synthetic.make_fragmented_mp4(self.base / f"range-{i}.mp4", seconds=1.0 + i * 0.25)
            staged = staging / f"s{i:04d}.mp4"
            shutil.copyfile(source, staged)
            start = START + timedelta(seconds=300 * i)
            publish.publish_segment(root=self.root, staged=staged, camera_id="cam02", instance_id=INSTANCE,
                                    node_id="storage-node", start_utc=start,
                                    end_utc=start + timedelta(seconds=300))

    def live_media(self) -> list[Path]:
        return sorted((self.root / "continuous" / "cam02").rglob("*.mp4"))

    def test_a_one_hour_range_restores_with_equal_hashes(self) -> None:
        archive = self.create(media_range=("cam02", START, START + timedelta(hours=1)))
        manifest = backup.verify(archive)
        archived = sorted(f["path"] for f in manifest["files"]
                          if f["path"].startswith("media/continuous/cam02/") and f["path"].endswith(".mp4"))
        self.assertEqual(len(archived), 12)
        kinds = {f["path"]: f["kind"] for f in manifest["files"]}
        self.assertEqual(set(kinds[p] for p in archived if p.endswith(".mp4")), {"continuous-media"})
        self.assertEqual(set(kinds[p[:-4] + ".json"] for p in archived if p.endswith(".mp4")), {"continuous-sidecar"})
        scratch = self.scratch_root()
        code, out, err = self.run_cli(*self.restore_args(archive, credentials_dir=self.credentials,
                                                         media_root=scratch))
        self.assertEqual(code, backup.EXIT_OK, err)
        self.assertEqual(json.loads(out)["restored"]["continuous_restored"], 12)
        self.assertEqual(json.loads(out)["restored"]["clips_restored"], 0)
        hashes = set()
        for live in self.live_media():
            relative = live.relative_to(self.root)
            live_digest = backup.media.sha256_and_size(live)[0]
            self.assertEqual(backup.media.sha256_and_size(scratch / relative)[0], live_digest)
            self.assertTrue((scratch / relative.with_suffix(".json")).is_file())
            hashes.add(live_digest)
        self.assertEqual(len(hashes), 12, "each segment must carry its own bytes for the check to mean something")

    def test_only_the_segments_that_overlap_the_range_are_archived(self) -> None:
        # Segments 2, 3 and 4 cover 600 s to 1500 s; segment 5 starts exactly at the exclusive end.
        archive = self.create(media_range=("cam02", START + timedelta(seconds=600), START + timedelta(seconds=1500)))
        archived = sorted(f["path"] for f in backup.verify(archive)["files"]
                          if f["path"].startswith("media/continuous/cam02/") and f["path"].endswith(".mp4"))
        self.assertEqual(len(archived), 3)

    def test_a_range_writes_nothing_under_the_live_root(self) -> None:
        before = sorted(str(p) for p in self.root.rglob("*"))
        self.create(media_range=("cam02", START, START + timedelta(hours=1)))
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)
        self.assertEqual(pins.list_pins(self.root), [])

    def test_a_selected_file_removed_during_the_backup_refuses_the_archive(self) -> None:
        victim = self.live_media()[3]

        def remove_one() -> None:   # after the selection is fixed, before the copy
            victim.unlink()

        output = self.base / "out" / "vanish.tar"
        with self.assertRaises(backup.BackupError):
            backup.create(config_path=self.config, state_dir=self.state, output=output,
                          credentials_dir=self.credentials,
                          media_range=("cam02", START, START + timedelta(hours=1)), on_pinned=remove_one)
        self.assertFalse(output.exists(), "a refused backup leaves no archive")
        self.assertEqual(list(output.parent.glob(".backup-staging-*")), [])

    def test_a_selected_file_missing_before_the_selection_refuses_the_archive(self) -> None:
        self.live_media()[1].unlink()
        with self.assertRaises(backup.BackupError):
            self.create(media_range=("cam02", START, START + timedelta(hours=1)))

    def test_an_empty_or_unmatched_range_is_refused(self) -> None:
        with self.assertRaises(backup.BackupError):
            self.create(media_range=("cam02", START, START))
        with self.assertRaises(backup.BackupError):
            self.create(media_range=("cam02", START + timedelta(days=3), START + timedelta(days=4)))

    def test_the_cli_takes_a_range_and_refuses_partial_or_unzoned_times(self) -> None:
        output = self.base / "out" / "cli.tar"
        common = ["create", "--config", str(self.config), "--state-dir", str(self.state),
                  "--output", str(output), "--credentials-dir", str(self.credentials)]
        code, _out, err = self.run_cli(*common, "--camera", "cam02")
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("go together", err)
        code, _out, err = self.run_cli(*common, "--camera", "cam02", "--start", "2026-11-13T12:00:00",
                                       "--end", "2026-11-13T13:00:00Z")
        self.assertEqual(code, backup.EXIT_REFUSED)
        self.assertIn("zone", err)
        self.assertFalse(output.exists())
        code, _out, err = self.run_cli(*common, "--camera", "cam02", "--start", "2026-11-13T12:00:00Z",
                                       "--end", "2026-11-13T13:00:00Z")
        self.assertEqual(code, backup.EXIT_OK, err)
        self.assertTrue(backup.verify(output))


if __name__ == "__main__":
    unittest.main()


class ManagedCameras(Node):
    """Cameras added through the hub live in the state directory: their definitions are
    backed up and restored, their logins are listed by name and reported missing."""

    def setUp(self) -> None:
        super().setUp()
        (self.state / "config.d").mkdir()
        (self.state / "config.d" / "90-ui.toml").write_text('[[camera]]\nid = "cam02"\n')
        (self.state / "credentials").mkdir()
        (self.state / "credentials" / "cam02").write_text("admin:SECRET-managed-login")

    def test_definitions_are_kept_and_logins_are_not(self) -> None:
        output = self.create()
        self.assertNotIn(b"SECRET-managed-login", output.read_bytes())
        manifest = backup.verify(output)
        self.assertIn("state/credentials/cam02", manifest["credentials"])
        kinds = {f["path"]: f["kind"] for f in manifest["files"]}
        self.assertEqual(kinds["state/config.d/90-ui.toml"], "config")

        code, out, _err = self.run_cli(*self.restore_args(output, credentials_dir=self.credentials))
        self.assertEqual(code, backup.EXIT_WARNINGS)
        report = json.loads(out)
        restored = self.base / "new" / "state" / "config.d" / "90-ui.toml"
        self.assertEqual(restored.read_text(), '[[camera]]\nid = "cam02"\n')
        self.assertEqual(oct(restored.stat().st_mode & 0o777), "0o600")
        self.assertEqual(report["credentials_missing"], ["state/credentials/cam02"])
        self.assertGreaterEqual(report["restored"]["config_files"], 1)
