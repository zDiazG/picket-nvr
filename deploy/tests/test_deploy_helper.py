"""Argument validation and path-escape tests for picket-root-helper.

The helper runs against a temporary root with chown and subprocess calls recorded, so
nothing here needs root or touches the real system.
"""

from __future__ import annotations

import json
import os
from unittest import mock
import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from picket_deploy import unit
from picket_deploy.host import tree_digest

MEDIA = "/srv/media"


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "root"
        self.outside = base / "outside"
        for path in ("etc/picket", "opt/picket", "var/lib/picket", "srv/media", "etc/systemd/system"):
            (self.root / path).mkdir(parents=True)
        self.outside.mkdir()
        self.stage = base / "stage"
        self.stage.mkdir()
        self.module = fakes.load_helper_module()
        self.chowns: list[tuple[str, str, str]] = []
        self.runs: list[list[str]] = []
        self.helper = self.module.Helper(
            root=self.root, trusted_uids={os.getuid()},
            chown=lambda p, o, g: self.chowns.append((str(p), o, g)), run=self.runs.append,
            ismount=lambda p: p == MEDIA)

    def staged(self, text: str, name: str = "file") -> str:
        path = self.stage / name
        path.write_text(text)
        return str(path)

    def refused(self, *argv: str) -> None:
        with self.assertRaises(self.module.Refused):
            self.helper.dispatch(list(argv))

    def register_media(self) -> None:
        self.helper.dispatch(["register-media-root", MEDIA])

    # verbs and arity
    def test_unknown_verb_and_wrong_arity(self) -> None:
        self.refused()
        self.refused("rm", "-rf", "/")
        self.refused("shell", "ls")
        self.refused("create-user")
        self.refused("create-user", "picket-a", "extra")
        self.refused("make-dir", "/etc/picket/x", "root", "root")

    # install-file
    def install(self, dest: str, content: str = "x\n", owner="root", group="root", mode="0644", *flags: str) -> str:
        return self.helper.dispatch(["install-file", dest, self.staged(content), owner, group, mode, *flags])

    def test_install_file_inside_layout(self) -> None:
        self.assertEqual(self.install("/etc/picket/storage.toml"), "written")
        self.assertEqual((self.root / "etc/picket/storage.toml").read_text(), "x\n")
        self.assertEqual(oct((self.root / "etc/picket/storage.toml").stat().st_mode & 0o777), "0o644")
        self.assertEqual(self.chowns[-1][1:], ("root", "root"))

    def test_path_escape_attempts(self) -> None:
        attempts = ["/etc/passwd", "/etc/picket/../passwd", "/etc/picket/./x", "/etc/picket//x",
                    "/etc/picketevil/x", "relative/x", "/opt/picket/../../etc/x", "/etc/picket/x\x00y",
                    "/etc/picket/a b", "/", "", "/etc/picket/x\n", "/var/lib/picket/x/../../../tmp/y"]
        for path in attempts:
            with self.subTest(path=path):
                self.refused("install-file", path, self.staged("x"), "root", "root", "0644")

    def test_symlink_escapes(self) -> None:
        (self.root / "opt/picket/evil").symlink_to(self.outside)
        self.refused("install-file", "/opt/picket/evil/x", self.staged("x"), "root", "root", "0644")
        self.refused("make-dir", "/opt/picket/evil/new", "root", "root", "0755")
        (self.root / "etc/picket/link").symlink_to(self.outside / "target")
        (self.outside / "target").write_text("keep")
        self.refused("install-file", "/etc/picket/link", self.staged("x"), "root", "root", "0644")
        self.refused("set-owner-mode", "/etc/picket/link", "root", "root", "0755")
        self.assertEqual((self.outside / "target").read_text(), "keep")
        self.assertEqual(list(self.outside.iterdir()), [self.outside / "target"])

    def test_symlinked_parent_inside_the_prefix_is_fine(self) -> None:
        (self.root / "opt/picket/real").mkdir()
        (self.root / "opt/picket/alias").symlink_to(self.root / "opt/picket/real")
        self.assertEqual(self.install("/opt/picket/alias/f"), "written")
        self.assertTrue((self.root / "opt/picket/real/f").exists())

    def test_owner_group_and_mode_validation(self) -> None:
        for owner in ("nobody", "root;id", "picket-", "Picket-x", "0", "picket-x y"):
            with self.subTest(owner=owner):
                self.refused("install-file", "/etc/picket/a", self.staged("x"), owner, "root", "0644")
        for mode in ("4755", "0666", "644x", "99", "2750", "12345", "-1"):
            with self.subTest(mode=mode):
                self.refused("install-file", "/etc/picket/a", self.staged("x"), "root", "root", mode)
        self.refused("install-file", "/etc/picket/a", self.staged("x"), "root", "root", "0644", "--force")

    def test_setgid_is_for_directories_only(self) -> None:
        self.register_media()
        self.assertEqual(self.helper.dispatch(["set-owner-mode", MEDIA, "picket-storage", "picket-read", "2750"]), "done")
        self.refused("make-dir", "/etc/picket/sub", "root", "root", "4750")
        self.refused("make-dir", "/etc/picket/sub", "root", "root", "0777")

    def test_source_must_be_a_trusted_regular_file(self) -> None:
        self.refused("install-file", "/etc/picket/a", str(self.stage / "missing"), "root", "root", "0644")
        link = self.stage / "link"
        link.symlink_to(self.stage)
        self.refused("install-file", "/etc/picket/a", str(link), "root", "root", "0644")
        self.refused("install-file", "/etc/picket/a", str(self.stage), "root", "root", "0644")
        strict = self.module.Helper(root=self.root, trusted_uids={0} - {os.getuid()}, chown=lambda *a: None,
                                    run=lambda a: None)
        with self.assertRaises(self.module.Refused):
            strict.dispatch(["install-file", "/etc/picket/a", self.staged("x"), "root", "root", "0644"])
        big = self.staged("x" * (64 * 1024 + 1), "big")
        self.refused("install-file", "/etc/picket/a", big, "root", "root", "0644")

    def test_create_only_keeps_an_existing_file(self) -> None:
        self.install("/etc/picket/storage.toml", "operator\n")
        self.assertIn("kept", self.install("/etc/picket/storage.toml", "new\n", "root", "root", "0644", "--create-only"))
        self.assertEqual((self.root / "etc/picket/storage.toml").read_text(), "operator\n")
        self.assertEqual([p.name for p in (self.root / "etc/picket").iterdir()], ["storage.toml"])

    def test_helper_config_cannot_be_written_through_install_file(self) -> None:
        self.refused("install-file", "/etc/picket/root-helper.toml", self.staged('media_roots = ["/home"]'),
                     "root", "root", "0644")

    # media root
    def test_media_root_registration_rules(self) -> None:
        for path in ("/", "/etc", "/usr/share", "/var/lib/picket/m", "/opt/picket", "/srv", "/etc/picket",
                     "/srv/media/../x", "relative", "/home"):
            with self.subTest(path=path):
                self.refused("register-media-root", path)
        self.refused("register-media-root", "/srv/notamount")  # not a mount point
        (self.root / "srv/link").symlink_to(self.root / "srv/media")
        self.refused("register-media-root", "/srv/link")

    def test_unregistered_media_root_is_untouchable(self) -> None:
        self.refused("set-owner-mode", MEDIA, "root", "root", "0755")
        self.refused("install-file", f"{MEDIA}/.picket-media.toml", self.staged("x"), "root", "root", "0644")

    def test_media_root_only_allows_root_and_marker(self) -> None:
        self.register_media()
        self.assertEqual(self.install(f"{MEDIA}/.picket-media.toml", "m\n", "picket-storage", "picket-storage",
                                      "0640", "--create-only"), "written")
        self.refused("install-file", f"{MEDIA}/other.txt", self.staged("x"), "root", "root", "0644")
        self.refused("make-dir", f"{MEDIA}/continuous", "root", "root", "0755")
        (self.root / "srv/media/escape").symlink_to(self.outside)
        self.refused("set-owner-mode", f"{MEDIA}/escape", "root", "root", "0755")

    def test_registration_is_idempotent_and_recorded(self) -> None:
        self.register_media()
        self.register_media()
        text = (self.root / "etc/picket/root-helper.toml").read_text()
        self.assertEqual(text.count(MEDIA), 1)
        self.assertEqual(self.helper.media_roots(), [MEDIA])

    # symlink verb
    def test_copy_out_links_the_result_by_path(self) -> None:
        # Linking through /proc/self/fd fails with EXDEV on some hosts, so the copy must link the
        # temporary file by its path. The fake refuses the /proc form the way the host does.
        stage = self.root / "var/lib/picket/.picket-run-x"
        (stage / "out").mkdir(parents=True)
        (stage / "out" / "backup.tar").write_bytes(b"archive")
        backups = self.root / "var/lib/picket/deploy/backups"
        backups.mkdir(parents=True)
        dest = backups / "pre-upgrade.tar"
        real_link = os.link

        def link(src, dst, **kwargs):
            if str(src).startswith("/proc/self/fd/"):
                raise OSError(18, "Invalid cross-device link", str(src))
            return real_link(src, dst, **kwargs)

        with mock.patch("os.link", side_effect=link):
            self.helper._copy_out(stage, ("out", "backup.tar"), dest, "root", "root", 0o600)
        self.assertEqual(dest.read_bytes(), b"archive")
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in backups.iterdir()], ["pre-upgrade.tar"])

    def test_set_symlink(self) -> None:
        (self.root / "opt/picket/storage/1.0").mkdir(parents=True)
        (self.root / "opt/picket/storage/2.0").mkdir()
        self.helper.dispatch(["set-symlink", "/opt/picket/storage/current", "/opt/picket/storage/1.0"])
        self.helper.dispatch(["set-symlink", "/opt/picket/storage/current", "/opt/picket/storage/2.0"])
        self.assertEqual(os.readlink(self.root / "opt/picket/storage/current"), "/opt/picket/storage/2.0")
        self.refused("set-symlink", "/opt/picket/storage/other", "/opt/picket/storage/1.0")
        self.refused("set-symlink", "/opt/picket/storage/current", "/etc/picket")
        self.refused("set-symlink", "/opt/picket/storage/current", "/opt/picket/storage/missing")
        self.refused("set-symlink", "/etc/picket/current", "/etc/picket")
        self.refused("set-symlink", "/opt/picket/storage/current", "/opt/picket/other/1.0")

    # install-tree
    def make_tree(self) -> Path:
        src = self.root / "work/src"
        (src / "pkg").mkdir(parents=True)
        (src / "pkg/mod.py").write_text("x = 1\n")
        (src / "pkg/__pycache__").mkdir()
        (src / "pkg/__pycache__/mod.pyc").write_bytes(b"\0")
        return src

    def test_install_tree_copies_and_records_digest(self) -> None:
        src = self.make_tree()
        (self.root / "opt/picket/storage").mkdir()
        self.assertEqual(self.helper.dispatch(["install-tree", "/work/src", "/opt/picket/storage/1.0"]), "installed")
        dest = self.root / "opt/picket/storage/1.0"
        self.assertEqual((dest / "pkg/mod.py").read_text(), "x = 1\n")
        self.assertFalse((dest / "pkg/__pycache__").exists())
        self.assertEqual((dest / ".tree-sha256").read_text().strip(), tree_digest(src))
        self.assertEqual(self.helper.dispatch(["install-tree", "/work/src", "/opt/picket/storage/1.0"]),
                         "kept existing tree")
        self.assertEqual([p.name for p in (self.root / "opt/picket/storage").iterdir()], ["1.0"])

    def test_install_tree_refusals(self) -> None:
        src = self.make_tree()
        (self.root / "opt/picket/storage").mkdir()
        self.refused("install-tree", "/work/src", "/etc/picket/tree")
        self.refused("install-tree", "/work/src", "/opt/picket")
        self.refused("install-tree", "/work/missing", "/opt/picket/storage/1.0")
        (src / "pkg/leak").symlink_to("/etc/passwd")
        self.refused("install-tree", "/work/src", "/opt/picket/storage/1.0")
        self.assertFalse((self.root / "opt/picket/storage/1.0").exists())
        self.assertEqual(list((self.root / "opt/picket/storage").iterdir()), [])

    def test_install_tree_refuses_an_existing_tree_that_differs_from_its_record(self) -> None:
        self.make_tree()
        (self.root / "opt/picket/storage").mkdir()
        self.helper.dispatch(["install-tree", "/work/src", "/opt/picket/storage/1.0"])
        dest = self.root / "opt/picket/storage/1.0"
        (dest / "pkg/mod.py").write_text("x = 2\n")
        self.refused("install-tree", "/work/src", "/opt/picket/storage/1.0")
        self.assertEqual((dest / "pkg/mod.py").read_text(), "x = 2\n", "the refused tree is left as it is")

    def test_install_tree_refuses_an_existing_directory_without_a_record_or_with_a_link(self) -> None:
        self.make_tree()
        (self.root / "opt/picket/storage/1.0/pkg").mkdir(parents=True)
        self.refused("install-tree", "/work/src", "/opt/picket/storage/1.0")   # no .tree-sha256 at all
        self.helper.dispatch(["install-tree", "/work/src", "/opt/picket/storage/2.0"])
        (self.root / "opt/picket/storage/2.0/pkg/extra").symlink_to(self.outside)
        self.refused("install-tree", "/work/src", "/opt/picket/storage/2.0")

    def test_install_tree_sweeps_only_the_helpers_own_stage_directories(self) -> None:
        self.make_tree()
        parent = self.root / "opt/picket/storage"
        parent.mkdir()
        own = parent / ".picket-tree-abcd1234"          # what a crashed install leaves
        own.mkdir()
        (own / "half.py").write_text("partial")
        (parent / ".picket-tree-keep").mkdir()           # wrong length: not the helper's name
        (parent / ".picket-tree-ABCD1234").mkdir()        # upper case: not the helper's name
        (parent / "picket-tree-abcd1234").mkdir()         # no leading dot
        (parent / ".picket-tree-abcdefgh").write_text("a file, not a stage")
        outside_dir = self.outside / "precious"
        outside_dir.mkdir()
        (outside_dir / "keep.txt").write_text("keep")
        (parent / ".picket-tree-zz99zz99").symlink_to(outside_dir)   # a link with the right name
        self.assertEqual(self.helper.dispatch(["install-tree", "/work/src", "/opt/picket/storage/1.0"]), "installed")
        names = sorted(p.name for p in parent.iterdir())
        self.assertEqual(names, [".picket-tree-ABCD1234", ".picket-tree-abcdefgh", ".picket-tree-keep",
                                 ".picket-tree-zz99zz99", "1.0", "picket-tree-abcd1234"])
        self.assertEqual((outside_dir / "keep.txt").read_text(), "keep", "a link is never followed")

    # units, tmpfiles, accounts, packages, systemctl
    def good_unit(self) -> str:
        return unit.render_unit(fakes.make_descriptor())

    def test_rendered_unit_is_accepted(self) -> None:
        self.register_media_for_unit()
        self.assertEqual(self.helper.dispatch(["write-unit", "picket-storage.service", self.staged(self.good_unit())]),
                         "written")
        self.assertTrue((self.root / "etc/systemd/system/picket-storage.service").exists())

    def register_media_for_unit(self) -> None:
        self.module_media = fakes.MEDIA
        helper = self.helper
        helper._ismount = lambda p: True
        (self.root / fakes.MEDIA.lstrip("/")).mkdir(parents=True)
        helper.dispatch(["register-media-root", fakes.MEDIA])

    def test_unit_may_run_as_the_bare_picket_account(self) -> None:
        self.register_media_for_unit()
        good = self.good_unit().replace("User=picket-storage", "User=picket").replace(
            "Group=picket-storage", "Group=picket")
        self.assertEqual(self.helper.dispatch(["write-unit", "picket-storage.service", self.staged(good)]), "written")
        for bad in ("User=picketx", "User=picket-", "User=root"):
            with self.subTest(bad=bad):
                self.refused("write-unit", "picket-storage.service",
                             self.staged(self.good_unit().replace("User=picket-storage", bad)))
        line = "d /var/lib/picket/storage 0750 picket picket -\n"
        self.assertEqual(self.helper.dispatch(["write-tmpfiles", "picket-storage", self.staged(line)]), "done")

    def test_unit_validation(self) -> None:
        self.register_media_for_unit()
        good = self.good_unit()
        bad_units = {
            "root user": good.replace("User=picket-storage", "User=root"),
            "no user": good.replace("User=picket-storage\n", ""),
            "pre hook": good.replace("[Service]\n", "[Service]\nExecStartPre=/usr/bin/id\n"),
            "post hook": good.replace("[Service]\n", "[Service]\nExecStartPost=/usr/bin/id\n"),
            "privileged prefix": good.replace("ExecStart=/usr/bin/python3", "ExecStart=+/usr/bin/python3"),
            "relative exec": good.replace("ExecStart=/usr/bin/python3", "ExecStart=python3"),
            "home exec": good.replace("ExecStart=/usr/bin/python3", "ExecStart=/home/x/run"),
            "caps": good.replace("[Service]\n", "[Service]\nAmbientCapabilities=CAP_SYS_ADMIN\n"),
            "unknown section": good + "\n[Mount]\nWhat=/dev/x\n",
            "preload": good.replace("PYTHONDONTWRITEBYTECODE=1", "LD_PRELOAD=/tmp/x.so"),
            "credential path": good.replace("LoadCredential=storage-tls-key:/etc/picket/credentials/storage-tls-key",
                                            "LoadCredential=k:/etc/shadow"),
            "writable path": good.replace("ReadWritePaths=/srv/picket-media", "ReadWritePaths=/etc"),
            "stray line": good + "garbage\n",
            "kill only the main process": good.replace("[Service]\n", "[Service]\nKillMode=process\n"),
            "kill nothing": good.replace("[Service]\n", "[Service]\nKillMode=none\n"),
            "endless stop": good.replace("[Service]\n", "[Service]\nTimeoutStopSec=infinity\n"),
            "long stop": good.replace("[Service]\n", "[Service]\nTimeoutStopSec=601\n"),
        }
        for label, text in bad_units.items():
            with self.subTest(label):
                self.refused("write-unit", "picket-storage.service", self.staged(text))
        self.refused("write-unit", "ssh.service", self.staged(good))
        self.refused("write-unit", "../picket-storage.service", self.staged(good))
        self.refused("write-unit", "picket-storage.service.d", self.staged(good))

    def test_sudo_caller_is_the_only_trusted_source(self) -> None:
        # Root-owned files are never trusted as input when the helper runs under sudo.
        caller = os.getuid() + 1
        with mock.patch.dict(os.environ, {"SUDO_UID": str(caller)}):
            self.assertEqual(self.module.Helper(root=self.root).trusted_uids, {caller})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SUDO_UID", None)
            self.assertEqual(self.module.Helper(root=self.root).trusted_uids, {0})

    def test_a_fixed_layout_root_keeps_its_owner_and_mode(self) -> None:
        self.refused("set-owner-mode", "/etc/picket", "root", "root", "0755")
        self.refused("set-owner-mode", "/var/lib/picket", "picket-storage", "picket-storage", "0750")
        self.refused("make-dir", "/etc/picket", "picket-storage", "root", "0755")
        self.refused("make-dir", "/opt/picket", "root", "root", "0775")
        self.assertEqual(self.chowns, [])

    def test_restore_cannot_replace_the_helper_configuration(self) -> None:
        (self.stage / "config").mkdir()
        (self.stage / "config" / "root-helper.toml").write_text("schema = 1\n")
        with self.assertRaises(self.module.Refused):
            self.helper._install_restored(self.stage, "picket-storage", "/var/lib/picket/storage",
                                          "/etc/picket", True)
        self.assertFalse((self.root / "etc/picket/root-helper.toml").exists())

    def component_helper(self):
        """A helper whose component commands are recorded instead of run. A fake component writes the
        archive a backup asks for and the state directory a restore fills, as the real one does."""
        calls: list[list[str]] = []

        def capture(argv):
            calls.append(argv)
            if "--output" in argv:
                Path(argv[argv.index("--output") + 1]).write_bytes(b"archive")
            if "--state-dir" in argv and "restore" in argv:
                Path(argv[argv.index("--state-dir") + 1]).mkdir(parents=True, exist_ok=True)
            return 0, '{"ok": true}', ""

        helper = self.module.Helper(root=self.root, trusted_uids={os.getuid()},
                                    chown=lambda p, o, g: None, run=self.runs.append,
                                    ismount=lambda p: p == MEDIA, capture=capture)
        return helper, calls

    def test_run_component_picks_the_module_of_the_release_role(self) -> None:
        for role in ("hub", "vision", "storage"):
            (self.root / f"opt/picket/{role}/1.0").mkdir(parents=True)
        (self.root / "var/lib/picket/hub").mkdir(parents=True)
        (self.root / "var/lib/picket/hub/b.tar").write_text("archive")
        helper, calls = self.component_helper()
        helper.dispatch(["run-component", "verify", "/opt/picket/hub/1.0", "/var/lib/picket/hub/b.tar", "picket-hub"])
        self.assertIn("picket_hub.backup", calls[-1])
        self.assertIn("PYTHONPATH=/opt/picket/hub/1.0", calls[-1])
        helper.dispatch(["run-component", "verify", "/opt/picket/vision/1.0", "/var/lib/picket/hub/b.tar", "picket-vision"])
        self.assertIn("picket_vision.backup", calls[-1])

    def test_hub_restore_takes_no_media_root(self) -> None:
        (self.root / "opt/picket/hub/1.0").mkdir(parents=True)
        (self.root / "var/lib/picket/hub").mkdir(parents=True)
        (self.root / "var/lib/picket/hub/b.tar").write_text("archive")
        helper, calls = self.component_helper()
        helper.dispatch(["run-component", "restore", "/opt/picket/hub/1.0", "/var/lib/picket/hub/b.tar",
                         "/var/lib/picket/hub-new", "/etc/picket", "/etc/picket/credentials", "picket-hub"])
        self.assertNotIn("--media-root", calls[-1])
        self.assertIn("picket_hub.backup", calls[-1])
        # The storage form, with a media root, has one argument too many for the hub.
        with self.assertRaises(self.module.Refused):
            helper.dispatch(["run-component", "restore", "/opt/picket/hub/1.0", "/var/lib/picket/hub/b.tar",
                             "/var/lib/picket/hub-new", "/etc/picket", MEDIA, "/etc/picket/credentials",
                             "picket-hub", "--replace"])

    def test_storage_restore_gets_an_empty_scratch_media_root_inside_the_stage(self) -> None:
        (self.root / "opt/picket/storage/1.0").mkdir(parents=True)
        (self.root / "var/lib/picket/storage").mkdir(parents=True)
        (self.root / "var/lib/picket/storage/b.tar").write_text("archive")
        (self.root / "etc/picket/credentials").mkdir(parents=True)
        helper, calls = self.component_helper()
        helper.dispatch(["run-component", "restore", "/opt/picket/storage/1.0", "/var/lib/picket/storage/b.tar",
                         "/var/lib/picket/storage-new", "/etc/picket", "/etc/picket/credentials", "picket-storage"])
        argv = calls[-1]
        self.assertIn("picket_storage.backup", argv)
        self.assertNotIn(MEDIA, argv, "the live media root is not handed to the restore")
        scratch = argv[argv.index("--media-root") + 1]
        self.assertTrue(scratch.endswith("/media"), scratch)
        self.assertNotIn(MEDIA, scratch)
        self.assertNotIn("/srv/media", scratch)
        self.assertIn("picket-run-", scratch, "the scratch root is inside the private stage")

    def test_storage_restore_with_a_media_root_argument_is_refused(self) -> None:
        (self.root / "opt/picket/storage/1.0").mkdir(parents=True)
        (self.root / "var/lib/picket/storage").mkdir(parents=True)
        (self.root / "var/lib/picket/storage/b.tar").write_text("archive")
        (self.root / "etc/picket/credentials").mkdir(parents=True)
        self.register_media()
        helper, calls = self.component_helper()
        with self.assertRaises(self.module.Refused):
            helper.dispatch(["run-component", "restore", "/opt/picket/storage/1.0", "/var/lib/picket/storage/b.tar",
                             "/var/lib/picket/storage-new", "/etc/picket", MEDIA, "/etc/picket/credentials",
                             "picket-storage"])
        self.assertEqual(calls, [])

    def storage_backup_arguments(self) -> list[str]:
        (self.root / "opt/picket/storage/1.0").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/picket/storage.d").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/picket/storage.toml").write_text("x = 1\n")
        (self.root / "etc/picket/credentials").mkdir(parents=True, exist_ok=True)
        (self.root / "var/lib/picket/storage").mkdir(parents=True, exist_ok=True)
        return ["run-component", "backup", "/opt/picket/storage/1.0", "/etc/picket/storage.toml",
                "/etc/picket/storage.d", "/var/lib/picket/storage", "/var/lib/picket/storage/out.tar",
                "/etc/picket/credentials", "picket-storage"]

    def test_storage_backup_takes_a_media_range_as_ten_arguments(self) -> None:
        helper, calls = self.component_helper()
        helper.dispatch(self.storage_backup_arguments() + ["cam01", "2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z"])
        argv = calls[-1]
        self.assertEqual(argv[argv.index("--camera") + 1:argv.index("--camera") + 6],
                         ["cam01", "--start", "2026-12-05T10:00:00Z", "--end", "2026-12-05T11:00:00Z"])
        self.assertTrue((self.root / "var/lib/picket/storage/out.tar").is_file())

    def test_storage_backup_without_a_range_takes_seven_arguments(self) -> None:
        helper, calls = self.component_helper()
        helper.dispatch(self.storage_backup_arguments())
        self.assertNotIn("--camera", calls[-1])

    def test_a_backup_with_eight_or_nine_arguments_is_refused_before_anything_runs(self) -> None:
        helper, calls = self.component_helper()
        base = self.storage_backup_arguments()
        for extra in (["cam01"], ["cam01", "2026-12-05T10:00:00Z"]):
            with self.subTest(extra=extra), self.assertRaises(self.module.Refused):
                helper.dispatch(base + extra)
        self.assertEqual(calls, [], "nothing ran")

    def test_a_media_range_is_refused_for_the_hub_and_the_vision_role(self) -> None:
        for role, user in (("hub", "picket-hub"), ("vision", "picket-vision")):
            (self.root / f"opt/picket/{role}/1.0").mkdir(parents=True, exist_ok=True)
            (self.root / f"etc/picket/{role}.toml").write_text("x = 1\n")
            (self.root / f"etc/picket/{role}.d").mkdir(parents=True, exist_ok=True)
            (self.root / "etc/picket/credentials").mkdir(parents=True, exist_ok=True)
            (self.root / f"var/lib/picket/{role}").mkdir(parents=True, exist_ok=True)
        helper, calls = self.component_helper()
        for role, user in (("hub", "picket-hub"), ("vision", "picket-vision")):
            argv = ["run-component", "backup", f"/opt/picket/{role}/1.0", f"/etc/picket/{role}.toml",
                    f"/etc/picket/{role}.d", f"/var/lib/picket/{role}", f"/var/lib/picket/{role}/out.tar",
                    "/etc/picket/credentials", user, "cam01", "2026-12-05T10:00:00Z", "2026-12-05T11:00:00Z"]
            with self.subTest(role=role), self.assertRaises(self.module.Refused):
                helper.dispatch(argv)
        self.assertEqual(calls, [], "nothing ran")

    def test_run_component_refusals(self) -> None:
        (self.root / "opt/picket/hub/1.0").mkdir(parents=True)
        (self.root / "opt/picket/other/1.0").mkdir(parents=True)
        (self.root / "etc/picket/hub.toml").write_text("x = 1\n")
        (self.root / "var/lib/picket/hub").mkdir(parents=True)
        helper, calls = self.component_helper()
        for argv in (
            ["run-component", "migrate", "/opt/picket/hub/1.0", "/etc/picket/hub.toml", "/var/lib/picket/hub", "picket-hub"],
            ["run-component", "verify", "/opt/picket/other/1.0", "/var/lib/picket/x.tar", "picket-hub"],
            ["run-component", "verify", "/opt/picket/hub", "/var/lib/picket/x.tar", "picket-hub"],
            ["run-component", "verify", "/opt/picket/hub/1.0/..", "/var/lib/picket/x.tar", "picket-hub"],
            ["run-component", "verify", "/opt/picket/hub/1.0", "/var/lib/picket/x.tar", "root"],
            ["run-component", "backup", "/opt/picket/hub/1.0", "/etc/picket/hub.toml", "/etc/picket/hub.d",
             "/var/lib/picket/hub", "/tmp/out.tar", "/etc/picket/credentials", "picket-hub"],
        ):
            with self.subTest(argv=argv), self.assertRaises(self.module.Refused):
                helper.dispatch(argv)
        self.assertEqual(calls, [], "nothing ran")

    def test_tmpfiles_validation(self) -> None:
        line = "d /var/lib/picket/storage 0750 picket-storage picket-storage -\n"
        self.assertEqual(self.helper.dispatch(["write-tmpfiles", "picket-storage", self.staged(line)]), "done")
        self.assertEqual(self.runs[-1][:2], ["systemd-tmpfiles", "--create"])
        for text in ("d /etc 0750 root root -\n", "R /var/lib/picket - - - -\n",
                     "d /opt/picket 0755 root root -\n", "d /var/lib/picket 0750 picket-storage picket-storage -\n",
                     "d /var/lib/picket/x 4750 root root -\n", "d /var/lib/picket/../x 0750 root root -\n",
                     "d /var/lib/picket/x 0750 nobody root -\n", "L /var/lib/picket/x - - - - /etc/shadow\n", "\n"):
            with self.subTest(text=text):
                self.refused("write-tmpfiles", "picket-storage", self.staged(text))
        self.refused("write-tmpfiles", "evil", self.staged(line))

    def test_an_account_file_replaces_a_planted_link_without_following_it(self) -> None:
        folder = self.root / "etc/sysusers.d"
        folder.mkdir(parents=True, exist_ok=True)
        target = self.root / "outside.txt"
        target.write_text("keep\n")
        (folder / "picket-storage.conf").symlink_to(target)
        self.helper.dispatch(["create-user", "picket-storage"])
        conf = folder / "picket-storage.conf"
        self.assertFalse(conf.is_symlink())
        self.assertTrue(conf.read_text().startswith("u picket-storage "))
        self.assertEqual(target.read_text(), "keep\n")

    def test_accounts(self) -> None:
        self.helper.dispatch(["create-user", "picket-storage"])
        self.assertEqual((self.root / "etc/sysusers.d/picket-storage.conf").read_text(),
                         'u picket-storage - "Picket storage service" /var/lib/picket/storage\n')
        self.assertEqual(self.runs[-1][0], "systemd-sysusers")
        self.helper.dispatch(["create-group", "picket-read"])
        self.assertEqual((self.root / "etc/sysusers.d/picket-read.conf").read_text(), "g picket-read -\n")
        for name in ("root", "picket", "picket-", "picket-X", "picket-a\nu root", "bin", "picket-a b",
                     "picket-../x"):
            with self.subTest(name=name):
                self.refused("create-user", name)
                self.refused("create-group", name)

    def test_packages(self) -> None:
        (self.root / "etc/os-release").write_text("ID=ubuntu\nID_LIKE=debian\n")
        self.helper.dispatch(["install-packages", "ffmpeg", "python3"])
        self.assertEqual(self.runs[-1], ["apt-get", "install", "-y", "--no-install-recommends", "ffmpeg", "python3"])
        for names in (["bash"], ["ffmpeg", "openssh-server"], ["--allow-unauthenticated"], ["python"], ["../x"]):
            with self.subTest(names=names):
                self.refused("install-packages", *names)
        (self.root / "etc/os-release").write_text("ID=arch\n")
        self.helper.dispatch(["install-packages", "python", "openssl"])
        self.assertEqual(self.runs[-1], ["pacman", "-S", "--needed", "--noconfirm", "openssl", "python"])
        (self.root / "etc/os-release").write_text("ID=alpine\n")
        self.refused("install-packages", "ffmpeg")

    def test_systemctl(self) -> None:
        self.helper.dispatch(["systemctl", "daemon-reload"])
        self.helper.dispatch(["systemctl", "enable", "picket-storage.service"])
        self.assertEqual(self.runs[-1], ["systemctl", "enable", "picket-storage.service"])
        for argv in (["daemon-reload", "x"], ["enable"], ["mask", "picket-storage.service"],
                     ["start", "sshd.service"], ["start", "picket-storage.service;reboot"],
                     ["start", "--user"], ["edit", "picket-hub.service"], ["start", "picket-evil.service"],
                     ["poweroff"], ["isolate", "rescue.target"]):
            with self.subTest(argv=argv):
                self.refused("systemctl", *argv)

    def test_main_refuses_without_root(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("running as root")
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.module.main(["create-user", "picket-x"]), 2)


class MakeVenvTests(unittest.TestCase):
    """make-venv and the venv paths of the helper. Every command is recorded, never run: the capture
    fake creates the venv directory tree the real module would, and returns scripted exit codes."""

    USER = "picket-hub"
    RELEASE = "/opt/picket/hub/1.0"
    PIP_ARGS = ["-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--require-hashes",
                "--only-binary", ":all:", "--no-deps", "-r", "/opt/picket/hub/1.0/requirements.lock"]
    DROP = ["setpriv", "--reuid=picket-hub", "--regid=picket-hub", "--clear-groups", "--no-new-privs",
            "--inh-caps=-all", "--bounding-set=-all", "--"]
    HUB_VENV = fakes.HUB_TEXT + 'python = "venv"\n'
    VISION_VENV = fakes.VISION_TEXT + 'python = "venv"\n'

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "root"
        self.outside = base / "outside-file"
        self.outside.write_text("keep\n")
        self.outside.chmod(0o600)
        for path in ("etc/picket", "opt/picket/hub/1.0", "opt/picket/vision/1.0", "opt/picket/storage/1.0",
                     "var/lib/picket/hub", "var/lib/picket/storage", "work"):
            (self.root / path).mkdir(parents=True)
        self.lock = (Path(__file__).resolve().parents[2] / "apps/hub/requirements.lock").read_text()
        (self.root / "opt/picket/hub/1.0/requirements.lock").write_text(self.lock)
        self.module = fakes.load_helper_module()
        self.calls: list[list[str]] = []
        self.chowns: list[tuple[str, str, str]] = []
        self.owners_at_pip: list[tuple[str, str, str]] = []
        self.results: dict[str, tuple[int, str, str]] = {}
        self.venv_link_target: str | None = None
        self.plant = None
        self.helper = self.module.Helper(
            root=self.root, trusted_uids={os.getuid()}, chown=lambda p, o, g: self.chowns.append((str(p), o, g)),
            run=lambda argv: None, ismount=lambda p: True, capture=self.capture)

    def capture(self, argv):
        self.calls.append(argv)
        if argv[:3] == ["/usr/bin/python3", "-m", "venv"]:
            venv = self.root / argv[3].lstrip("/")
            (venv / "bin").mkdir(parents=True)
            (venv / "lib/python3/site-packages").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
            target = self.venv_link_target or "/usr/bin/python3"
            (venv / "bin/python").symlink_to(target)
            return self.results.get("venv", (0, "", ""))
        if "pip" in argv:
            self.owners_at_pip = list(self.chowns)
            python = argv[argv.index("-m") - 1]  # <release>/venv/bin/python
            site = self.root / python.lstrip("/").removesuffix("/bin/python") / "lib/python3/site-packages"
            (site / "fastapi.py").write_text("")
            if self.plant is not None:
                self.plant(site)
            return self.results.get("pip", (0, "", ""))
        return self.results.get("import", (0, "", ""))

    def venv(self, release: str = RELEASE) -> Path:
        return self.root / release.lstrip("/") / "venv"

    def make(self, release: str = RELEASE, user: str = USER):
        return self.helper.dispatch(["make-venv", release, user])

    def refused(self, *argv: str) -> None:
        with self.assertRaises(self.module.Refused):
            self.helper.dispatch(list(argv))

    def assert_no_venv_left(self) -> None:
        self.assertFalse(os.path.lexists(self.venv()))
        self.assertEqual([p for p in (self.root / "var/lib/picket").iterdir() if p.name.startswith(".picket-run-")], [])

    def test_builds_the_venv_with_exactly_these_commands(self) -> None:
        self.assertEqual(self.make(), "created")
        self.assertEqual(self.calls[0], ["/usr/bin/python3", "-m", "venv", "/opt/picket/hub/1.0/venv"])
        pip = self.calls[1]
        self.assertEqual(pip[:8], self.DROP)
        self.assertEqual(pip[8], "env")
        self.assertEqual(pip[-(len(self.PIP_ARGS) + 1):], ["/opt/picket/hub/1.0/venv/bin/python"] + self.PIP_ARGS)
        env = pip[9:pip.index("/opt/picket/hub/1.0/venv/bin/python")]
        self.assertEqual(env[:2], ["-i", "PATH=/usr/bin:/bin"])
        self.assertIn("PIP_CONFIG_FILE=/dev/null", env)
        self.assertIn("PIP_NO_CACHE_DIR=1", env)
        self.assertIn("HOME=/nonexistent", env)
        self.assertTrue(any(v.startswith("TMPDIR=") and "/.picket-run-" in v for v in env))
        imports = self.calls[2]
        self.assertEqual(imports[:8], self.DROP)
        self.assertEqual(imports[-3:], ["/opt/picket/hub/1.0/venv/bin/python", "-c",
                                       "import fastapi, uvicorn, argon2"])
        self.assertEqual(len(self.calls), 3)

    def test_the_venv_is_root_owned_and_read_only_after_the_build(self) -> None:
        self.make()
        venv = str(self.venv())
        self.assertIn((venv, self.USER, self.USER), self.owners_at_pip)
        self.assertEqual(self.chowns[-1][1:], ("root", "root"))
        self.assertEqual(len([c for c in self.chowns if c[1:] == ("root", "root")]), len(list(self.venv().rglob("*"))) + 1)
        self.assertEqual(oct(os.stat(self.venv()).st_mode & 0o777), "0o755")
        site = self.venv() / "lib/python3/site-packages/fastapi.py"
        self.assertEqual(oct(os.stat(site).st_mode & 0o777), "0o644")

    def test_a_fifo_or_hard_link_in_the_venv_fails_the_build_and_removes_it(self) -> None:
        for label, plant in (
            ("fifo", lambda site: os.mkfifo(site / "evil")),
            ("hard link", lambda site: os.link(self.outside, site / "linked")),
        ):
            with self.subTest(label):
                self.calls.clear()
                self.plant = plant
                with self.assertRaises(self.module.Failed):
                    self.make()
                self.assert_no_venv_left()
                self.assertEqual(oct(os.stat(self.outside).st_mode & 0o777), "0o600")
        self.plant = None

    def test_a_link_inside_the_venv_is_not_followed_when_sealed(self) -> None:
        self.venv_link_target = str(self.outside)
        self.make()
        self.assertEqual(oct(os.stat(self.outside).st_mode & 0o777), "0o600")
        self.assertTrue((self.venv() / "bin/python").is_symlink())
        self.assertIn((str(self.venv() / "bin/python"), "root", "root"), self.chowns)

    def test_vision_builds_without_the_import_check(self) -> None:
        (self.root / "opt/picket/vision/1.0/requirements.lock").write_text(self.lock)
        self.make("/opt/picket/vision/1.0", "picket-vision")
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("-c", self.calls[1])

    def test_storage_and_bad_paths_are_refused_before_any_command(self) -> None:
        (self.root / "opt/picket/storage/1.0/requirements.lock").write_text(self.lock)
        for argv in (
            ["make-venv", "/opt/picket/storage/1.0", "picket-storage"],
            ["make-venv", "/opt/picket/hub", "picket-hub"],
            ["make-venv", "/opt/picket/hub/1.0/..", "picket-hub"],
            ["make-venv", "/opt/picket/other/1.0", "picket-hub"],
            ["make-venv", "/etc/picket/hub", "picket-hub"],
            ["make-venv", "/opt/picket/hub/9.9", "picket-hub"],
            ["make-venv", self.RELEASE, "root"],
            ["make-venv", self.RELEASE, "mallory"],
            ["make-venv", self.RELEASE, "picket-"],
            ["make-venv", self.RELEASE, "picket-hub;rm"],
        ):
            with self.subTest(argv=argv):
                self.refused(*argv)
        self.refused("make-venv", self.RELEASE)
        self.refused("make-venv", self.RELEASE, self.USER, "extra")
        self.assertEqual(self.calls, [])

    def test_missing_or_linked_lock_is_refused(self) -> None:
        (self.root / "opt/picket/hub/1.0/requirements.lock").unlink()
        self.refused("make-venv", self.RELEASE, self.USER)
        (self.root / "work/real.lock").write_text(self.lock)
        (self.root / "opt/picket/hub/1.0/requirements.lock").symlink_to(self.root / "work/real.lock")
        self.refused("make-venv", self.RELEASE, self.USER)
        self.assertEqual(self.calls, [])

    def test_an_existing_venv_is_never_replaced(self) -> None:
        (self.venv() / "bin").mkdir(parents=True)
        self.refused("make-venv", self.RELEASE, self.USER)
        self.assertEqual(self.calls, [])
        self.assertTrue((self.venv() / "bin").is_dir())

    def test_unpinned_or_unhashed_or_option_lines_are_refused(self) -> None:
        good = self.lock
        digest = "a" * 64
        bad = {
            "range": "fastapi>=0.100 --hash=sha256:" + digest + "\n",
            "no hash": "fastapi==0.163.0\n",
            "short hash": "fastapi==0.163.0 --hash=sha256:abc\n",
            "index option": "--index-url https://example.invalid/simple\n" + good,
            "direct url": "pkg @ https://example.invalid/pkg.whl --hash=sha256:" + digest + "\n",
            "editable": "-e ./src\n",
            "nothing pinned": "# only comments\n",
            "nested file": "fastapi==0.163.0 --hash=sha256:" + digest + "\n-r other.txt\n",
        }
        for label, text in bad.items():
            with self.subTest(label):
                (self.root / "opt/picket/hub/1.0/requirements.lock").write_text(text)
                self.refused("make-venv", self.RELEASE, self.USER)
        self.assertEqual(self.calls, [])

    def test_check_lock_accepts_the_repository_lock_and_comments(self) -> None:
        self.module.check_lock(self.lock)
        self.module.check_lock("fastapi==0.163.0 \\\n    --hash=sha256:" + "b" * 64 + "\n    # via picket-hub\n")
        with self.assertRaises(self.module.Refused):
            self.module.check_lock("   \n# nothing\n")

    def test_a_failed_step_removes_the_partial_venv(self) -> None:
        for label, key in (("venv", "venv"), ("pip", "pip"), ("import", "import")):
            with self.subTest(label):
                self.calls.clear()
                self.results = {key: (1, "", "boom\nlast error line\n")}
                with self.assertRaises(self.module.Failed) as ctx:
                    self.make()
                self.assertIn("last error line", str(ctx.exception))
                self.assert_no_venv_left()
                self.assertEqual(self.outside.read_text(), "keep\n")

    def test_output_is_capped_and_only_the_last_line_is_reported(self) -> None:
        self.results = {"pip": (1, "", "x" * 300_000 + "\nthe end\n")}
        with self.assertRaises(self.module.Failed) as ctx:
            self.make()
        self.assertIn("the end", str(ctx.exception))
        self.assertLess(len(str(ctx.exception)), 1024)

    def test_install_packages_allows_the_debian_venv_package(self) -> None:
        (self.root / "etc/os-release").write_text("ID=debian\nVERSION_ID=13\n")
        self.assertEqual(self.helper.dispatch(["install-packages", "python3-venv"]), "installed")
        self.refused("install-packages", "python3-venv-evil")

    def test_install_tree_refuses_a_source_that_carries_a_venv(self) -> None:
        (self.root / "work/src/picket_hub").mkdir(parents=True)
        (self.root / "work/src/picket_hub/__init__.py").write_text("")
        (self.root / "work/src/venv/bin").mkdir(parents=True)
        self.refused("install-tree", "/work/src", "/opt/picket/hub/2.0")
        self.assertFalse((self.root / "opt/picket/hub/2.0").exists())

    def test_unit_exec_accepts_only_the_roles_own_venv_interpreter(self) -> None:
        hub = unit.render_unit(fakes.make_descriptor(self.HUB_VENV))
        self.helper.validate_unit(hub, "hub")
        vision = unit.render_unit(fakes.make_descriptor(self.VISION_VENV))
        self.helper.validate_unit(vision, "vision")
        for role, text in (("storage", hub), ("vision", hub), (None, hub)):
            with self.subTest(role=role):
                with self.assertRaises(self.module.Refused):
                    self.helper.validate_unit(text, role)
        for path in ("/opt/picket/hub/2.0/venv/bin/python", "/opt/picket/hub/current/venv/bin/python3",
                     "/opt/picket/hub/current/bin/restreamer",
                     "/opt/picket/hub/current/venv/bin/../python", "/opt/picket/hub/current/venv/bin/python2"):
            with self.subTest(path=path):
                bad = hub.replace("/opt/picket/hub/current/venv/bin/python -m", path + " -m", 1)
                with self.assertRaises(self.module.Refused):
                    self.helper.validate_unit(bad, "hub")
        system = hub.replace("/opt/picket/hub/current/venv/bin/python -m", "/usr/bin/python3 -m", 1)
        self.helper.validate_unit(system, "hub")

    def test_run_component_uses_the_venv_when_present_and_the_system_otherwise(self) -> None:
        (self.root / "var/lib/picket/hub/b.tar").write_text("archive")
        (self.root / "opt/picket/storage/1.0/venv/bin").mkdir(parents=True)
        (self.root / "opt/picket/storage/1.0/venv/bin/python").symlink_to("/usr/bin/python3")
        self.venv_link_target = None
        self.make()
        self.calls.clear()
        self.helper.dispatch(["run-component", "verify", self.RELEASE, "/var/lib/picket/hub/b.tar", self.USER])
        run = self.calls[-1]
        self.assertIn("/opt/picket/hub/1.0/venv/bin/python", run)
        self.assertNotIn("/usr/bin/python3", run)
        (self.root / "opt/picket/hub/2.0").mkdir()
        self.calls.clear()
        self.helper.dispatch(["run-component", "verify", "/opt/picket/hub/2.0", "/var/lib/picket/hub/b.tar", self.USER])
        self.assertIn("/usr/bin/python3", self.calls[-1])
        self.assertNotIn("/opt/picket/hub/2.0/venv/bin/python", self.calls[-1])
        (self.root / "var/lib/picket/storage/b.tar").write_text("archive")
        self.calls.clear()
        self.helper.dispatch(["run-component", "verify", "/opt/picket/storage/1.0", "/var/lib/picket/storage/b.tar", "picket-storage"])
        self.assertIn("/usr/bin/python3", self.calls[-1])
        self.assertNotIn("/opt/picket/storage/1.0/venv/bin/python", self.calls[-1])


if __name__ == "__main__":
    unittest.main()


class ReadStateFileTests(unittest.TestCase):
    """read-state-file answers the modification time and text of a component's FORMAT or status.json,
    read as root, and nothing else."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        state = self.root / "var/lib/picket/storage"
        state.mkdir(parents=True)
        (state / "FORMAT").write_text("2\n")
        (state / "status.json").write_text('{"ok": true}')
        (state / "data.txt").write_text("private")
        other = self.root / "var/lib/picket/other"
        other.mkdir(parents=True)
        (other / "FORMAT").symlink_to(state / "data.txt")
        self.module = fakes.load_helper_module()
        self.helper = self.module.Helper(
            root=self.root, trusted_uids={os.getuid()},
            chown=lambda p, o, g: None, run=lambda argv: None, ismount=lambda p: False)

    def answer(self, path: str) -> dict:
        return json.loads(self.helper.dispatch(["read-state-file", path]))

    def refused(self, path: str) -> None:
        with self.assertRaises(self.module.Refused):
            self.helper.dispatch(["read-state-file", path])

    def test_returns_mtime_and_text_of_format_and_status(self) -> None:
        marker = self.answer("/var/lib/picket/storage/FORMAT")
        self.assertEqual(marker["text"], "2\n")
        self.assertIsInstance(marker["mtime"], float)
        self.assertEqual(self.answer("/var/lib/picket/storage/status.json")["text"], '{"ok": true}')

    def test_absent_file_is_null(self) -> None:
        self.assertEqual(self.answer("/var/lib/picket/missing/FORMAT"), {"mtime": None, "text": None})

    def test_only_format_and_status_of_a_component_are_read(self) -> None:
        self.refused("/var/lib/picket/storage/data.txt")
        self.refused("/etc/shadow")
        self.refused("/var/lib/picket/FORMAT")
        self.refused("/var/lib/picket/storage/FORMAT/extra")
        self.refused("/var/lib/picket/storage/../storage/FORMAT")
        self.refused("/var/lib/picket/Storage/FORMAT")

    def test_a_link_is_refused_not_followed(self) -> None:
        self.refused("/var/lib/picket/other/FORMAT")

    def test_an_oversized_file_is_refused(self) -> None:
        (self.root / "var/lib/picket/storage/status.json").write_text("2" * (64 * 1024 + 1))
        self.refused("/var/lib/picket/storage/status.json")
