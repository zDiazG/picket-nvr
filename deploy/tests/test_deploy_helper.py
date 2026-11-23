"""Argument validation and path-escape tests for watchpost-root-helper.

The helper runs against a temporary root with chown and subprocess calls recorded, so
nothing here needs root or touches the real system.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from watchpost_deploy import unit
from watchpost_deploy.host import tree_digest

MEDIA = "/srv/media"


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "root"
        self.outside = base / "outside"
        for path in ("etc/watchpost", "opt/watchpost", "var/lib/watchpost", "srv/media", "etc/systemd/system"):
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
        self.refused("create-user", "watchpost-a", "extra")
        self.refused("make-dir", "/etc/watchpost/x", "root", "root")

    # install-file
    def install(self, dest: str, content: str = "x\n", owner="root", group="root", mode="0644", *flags: str) -> str:
        return self.helper.dispatch(["install-file", dest, self.staged(content), owner, group, mode, *flags])

    def test_install_file_inside_layout(self) -> None:
        self.assertEqual(self.install("/etc/watchpost/storage.toml"), "written")
        self.assertEqual((self.root / "etc/watchpost/storage.toml").read_text(), "x\n")
        self.assertEqual(oct((self.root / "etc/watchpost/storage.toml").stat().st_mode & 0o777), "0o644")
        self.assertEqual(self.chowns[-1][1:], ("root", "root"))

    def test_path_escape_attempts(self) -> None:
        attempts = ["/etc/passwd", "/etc/watchpost/../passwd", "/etc/watchpost/./x", "/etc/watchpost//x",
                    "/etc/watchpostevil/x", "relative/x", "/opt/watchpost/../../etc/x", "/etc/watchpost/x\x00y",
                    "/etc/watchpost/a b", "/", "", "/etc/watchpost/x\n", "/var/lib/watchpost/x/../../../tmp/y"]
        for path in attempts:
            with self.subTest(path=path):
                self.refused("install-file", path, self.staged("x"), "root", "root", "0644")

    def test_symlink_escapes(self) -> None:
        (self.root / "opt/watchpost/evil").symlink_to(self.outside)
        self.refused("install-file", "/opt/watchpost/evil/x", self.staged("x"), "root", "root", "0644")
        self.refused("make-dir", "/opt/watchpost/evil/new", "root", "root", "0755")
        (self.root / "etc/watchpost/link").symlink_to(self.outside / "target")
        (self.outside / "target").write_text("keep")
        self.refused("install-file", "/etc/watchpost/link", self.staged("x"), "root", "root", "0644")
        self.refused("set-owner-mode", "/etc/watchpost/link", "root", "root", "0755")
        self.assertEqual((self.outside / "target").read_text(), "keep")
        self.assertEqual(list(self.outside.iterdir()), [self.outside / "target"])

    def test_symlinked_parent_inside_the_prefix_is_fine(self) -> None:
        (self.root / "opt/watchpost/real").mkdir()
        (self.root / "opt/watchpost/alias").symlink_to(self.root / "opt/watchpost/real")
        self.assertEqual(self.install("/opt/watchpost/alias/f"), "written")
        self.assertTrue((self.root / "opt/watchpost/real/f").exists())

    def test_owner_group_and_mode_validation(self) -> None:
        for owner in ("nobody", "root;id", "watchpost-", "Watchpost-x", "0", "watchpost-x y"):
            with self.subTest(owner=owner):
                self.refused("install-file", "/etc/watchpost/a", self.staged("x"), owner, "root", "0644")
        for mode in ("4755", "0666", "644x", "99", "2750", "12345", "-1"):
            with self.subTest(mode=mode):
                self.refused("install-file", "/etc/watchpost/a", self.staged("x"), "root", "root", mode)
        self.refused("install-file", "/etc/watchpost/a", self.staged("x"), "root", "root", "0644", "--force")

    def test_setgid_is_for_directories_only(self) -> None:
        self.register_media()
        self.assertEqual(self.helper.dispatch(["set-owner-mode", MEDIA, "watchpost-storage", "watchpost-read", "2750"]), "done")
        self.refused("make-dir", "/etc/watchpost/sub", "root", "root", "4750")
        self.refused("make-dir", "/etc/watchpost/sub", "root", "root", "0777")

    def test_source_must_be_a_trusted_regular_file(self) -> None:
        self.refused("install-file", "/etc/watchpost/a", str(self.stage / "missing"), "root", "root", "0644")
        link = self.stage / "link"
        link.symlink_to(self.stage)
        self.refused("install-file", "/etc/watchpost/a", str(link), "root", "root", "0644")
        self.refused("install-file", "/etc/watchpost/a", str(self.stage), "root", "root", "0644")
        strict = self.module.Helper(root=self.root, trusted_uids={0} - {os.getuid()}, chown=lambda *a: None,
                                    run=lambda a: None)
        with self.assertRaises(self.module.Refused):
            strict.dispatch(["install-file", "/etc/watchpost/a", self.staged("x"), "root", "root", "0644"])
        big = self.staged("x" * (64 * 1024 + 1), "big")
        self.refused("install-file", "/etc/watchpost/a", big, "root", "root", "0644")

    def test_create_only_keeps_an_existing_file(self) -> None:
        self.install("/etc/watchpost/storage.toml", "operator\n")
        self.assertIn("kept", self.install("/etc/watchpost/storage.toml", "new\n", "root", "root", "0644", "--create-only"))
        self.assertEqual((self.root / "etc/watchpost/storage.toml").read_text(), "operator\n")
        self.assertEqual([p.name for p in (self.root / "etc/watchpost").iterdir()], ["storage.toml"])

    def test_helper_config_cannot_be_written_through_install_file(self) -> None:
        self.refused("install-file", "/etc/watchpost/root-helper.toml", self.staged('media_roots = ["/home"]'),
                     "root", "root", "0644")

    # media root
    def test_media_root_registration_rules(self) -> None:
        for path in ("/", "/etc", "/usr/share", "/var/lib/watchpost/m", "/opt/watchpost", "/srv", "/etc/watchpost",
                     "/srv/media/../x", "relative", "/home"):
            with self.subTest(path=path):
                self.refused("register-media-root", path)
        self.refused("register-media-root", "/srv/notamount")  # not a mount point
        (self.root / "srv/link").symlink_to(self.root / "srv/media")
        self.refused("register-media-root", "/srv/link")

    def test_unregistered_media_root_is_untouchable(self) -> None:
        self.refused("set-owner-mode", MEDIA, "root", "root", "0755")
        self.refused("install-file", f"{MEDIA}/.watchpost-media.toml", self.staged("x"), "root", "root", "0644")

    def test_media_root_only_allows_root_and_marker(self) -> None:
        self.register_media()
        self.assertEqual(self.install(f"{MEDIA}/.watchpost-media.toml", "m\n", "watchpost-storage", "watchpost-storage",
                                      "0640", "--create-only"), "written")
        self.refused("install-file", f"{MEDIA}/other.txt", self.staged("x"), "root", "root", "0644")
        self.refused("make-dir", f"{MEDIA}/continuous", "root", "root", "0755")
        (self.root / "srv/media/escape").symlink_to(self.outside)
        self.refused("set-owner-mode", f"{MEDIA}/escape", "root", "root", "0755")

    def test_registration_is_idempotent_and_recorded(self) -> None:
        self.register_media()
        self.register_media()
        text = (self.root / "etc/watchpost/root-helper.toml").read_text()
        self.assertEqual(text.count(MEDIA), 1)
        self.assertEqual(self.helper.media_roots(), [MEDIA])

    # symlink verb
    def test_set_symlink(self) -> None:
        (self.root / "opt/watchpost/storage/1.0").mkdir(parents=True)
        (self.root / "opt/watchpost/storage/2.0").mkdir()
        self.helper.dispatch(["set-symlink", "/opt/watchpost/storage/current", "/opt/watchpost/storage/1.0"])
        self.helper.dispatch(["set-symlink", "/opt/watchpost/storage/current", "/opt/watchpost/storage/2.0"])
        self.assertEqual(os.readlink(self.root / "opt/watchpost/storage/current"), "/opt/watchpost/storage/2.0")
        self.refused("set-symlink", "/opt/watchpost/storage/other", "/opt/watchpost/storage/1.0")
        self.refused("set-symlink", "/opt/watchpost/storage/current", "/etc/watchpost")
        self.refused("set-symlink", "/opt/watchpost/storage/current", "/opt/watchpost/storage/missing")
        self.refused("set-symlink", "/etc/watchpost/current", "/etc/watchpost")
        self.refused("set-symlink", "/opt/watchpost/storage/current", "/opt/watchpost/other/1.0")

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
        (self.root / "opt/watchpost/storage").mkdir()
        self.assertEqual(self.helper.dispatch(["install-tree", "/work/src", "/opt/watchpost/storage/1.0"]), "installed")
        dest = self.root / "opt/watchpost/storage/1.0"
        self.assertEqual((dest / "pkg/mod.py").read_text(), "x = 1\n")
        self.assertFalse((dest / "pkg/__pycache__").exists())
        self.assertEqual((dest / ".tree-sha256").read_text().strip(), tree_digest(src))
        self.assertEqual(self.helper.dispatch(["install-tree", "/work/src", "/opt/watchpost/storage/1.0"]),
                         "kept existing tree")
        self.assertEqual([p.name for p in (self.root / "opt/watchpost/storage").iterdir()], ["1.0"])

    def test_install_tree_refusals(self) -> None:
        src = self.make_tree()
        (self.root / "opt/watchpost/storage").mkdir()
        self.refused("install-tree", "/work/src", "/etc/watchpost/tree")
        self.refused("install-tree", "/work/src", "/opt/watchpost")
        self.refused("install-tree", "/work/missing", "/opt/watchpost/storage/1.0")
        (src / "pkg/leak").symlink_to("/etc/passwd")
        self.refused("install-tree", "/work/src", "/opt/watchpost/storage/1.0")
        self.assertFalse((self.root / "opt/watchpost/storage/1.0").exists())
        self.assertEqual(list((self.root / "opt/watchpost/storage").iterdir()), [])

    # units, tmpfiles, accounts, packages, systemctl
    def good_unit(self) -> str:
        return unit.render_unit(fakes.make_descriptor())

    def test_rendered_unit_is_accepted(self) -> None:
        self.register_media_for_unit()
        self.assertEqual(self.helper.dispatch(["write-unit", "watchpost-storage.service", self.staged(self.good_unit())]),
                         "written")
        self.assertTrue((self.root / "etc/systemd/system/watchpost-storage.service").exists())

    def register_media_for_unit(self) -> None:
        self.module_media = fakes.MEDIA
        helper = self.helper
        helper._ismount = lambda p: True
        (self.root / fakes.MEDIA.lstrip("/")).mkdir(parents=True)
        helper.dispatch(["register-media-root", fakes.MEDIA])

    def test_unit_may_run_as_the_bare_watchpost_account(self) -> None:
        self.register_media_for_unit()
        good = self.good_unit().replace("User=watchpost-storage", "User=watchpost").replace(
            "Group=watchpost-storage", "Group=watchpost")
        self.assertEqual(self.helper.dispatch(["write-unit", "watchpost-storage.service", self.staged(good)]), "written")
        for bad in ("User=watchpostx", "User=watchpost-", "User=root"):
            with self.subTest(bad=bad):
                self.refused("write-unit", "watchpost-storage.service",
                             self.staged(self.good_unit().replace("User=watchpost-storage", bad)))
        line = "d /var/lib/watchpost/storage 0750 watchpost watchpost -\n"
        self.assertEqual(self.helper.dispatch(["write-tmpfiles", "watchpost-storage", self.staged(line)]), "done")

    def test_unit_validation(self) -> None:
        self.register_media_for_unit()
        good = self.good_unit()
        bad_units = {
            "root user": good.replace("User=watchpost-storage", "User=root"),
            "no user": good.replace("User=watchpost-storage\n", ""),
            "pre hook": good.replace("[Service]\n", "[Service]\nExecStartPre=/usr/bin/id\n"),
            "post hook": good.replace("[Service]\n", "[Service]\nExecStartPost=/usr/bin/id\n"),
            "privileged prefix": good.replace("ExecStart=/usr/bin/python3", "ExecStart=+/usr/bin/python3"),
            "relative exec": good.replace("ExecStart=/usr/bin/python3", "ExecStart=python3"),
            "home exec": good.replace("ExecStart=/usr/bin/python3", "ExecStart=/home/x/run"),
            "caps": good.replace("[Service]\n", "[Service]\nAmbientCapabilities=CAP_SYS_ADMIN\n"),
            "unknown section": good + "\n[Mount]\nWhat=/dev/x\n",
            "preload": good.replace("PYTHONDONTWRITEBYTECODE=1", "LD_PRELOAD=/tmp/x.so"),
            "credential path": good.replace("LoadCredential=storage-tls-key:/etc/watchpost/credentials/storage-tls-key",
                                            "LoadCredential=k:/etc/shadow"),
            "writable path": good.replace("ReadWritePaths=/srv/watchpost-media", "ReadWritePaths=/etc"),
            "stray line": good + "garbage\n",
        }
        for label, text in bad_units.items():
            with self.subTest(label):
                self.refused("write-unit", "watchpost-storage.service", self.staged(text))
        self.refused("write-unit", "ssh.service", self.staged(good))
        self.refused("write-unit", "../watchpost-storage.service", self.staged(good))
        self.refused("write-unit", "watchpost-storage.service.d", self.staged(good))

    def test_tmpfiles_validation(self) -> None:
        line = "d /var/lib/watchpost/storage 0750 watchpost-storage watchpost-storage -\n"
        self.assertEqual(self.helper.dispatch(["write-tmpfiles", "watchpost-storage", self.staged(line)]), "done")
        self.assertEqual(self.runs[-1][:2], ["systemd-tmpfiles", "--create"])
        for text in ("d /etc 0750 root root -\n", "R /var/lib/watchpost - - - -\n",
                     "d /var/lib/watchpost/x 4750 root root -\n", "d /var/lib/watchpost/../x 0750 root root -\n",
                     "d /var/lib/watchpost/x 0750 nobody root -\n", "L /var/lib/watchpost/x - - - - /etc/shadow\n", "\n"):
            with self.subTest(text=text):
                self.refused("write-tmpfiles", "watchpost-storage", self.staged(text))
        self.refused("write-tmpfiles", "evil", self.staged(line))

    def test_accounts(self) -> None:
        self.helper.dispatch(["create-user", "watchpost-storage"])
        self.assertEqual((self.root / "etc/sysusers.d/watchpost-storage.conf").read_text(),
                         'u watchpost-storage - "Watchpost storage service" /var/lib/watchpost/storage\n')
        self.assertEqual(self.runs[-1][0], "systemd-sysusers")
        self.helper.dispatch(["create-group", "watchpost-read"])
        self.assertEqual((self.root / "etc/sysusers.d/watchpost-read.conf").read_text(), "g watchpost-read -\n")
        for name in ("root", "watchpost", "watchpost-", "watchpost-X", "watchpost-a\nu root", "bin", "watchpost-a b",
                     "watchpost-../x"):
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
        self.helper.dispatch(["systemctl", "enable", "watchpost-storage.service"])
        self.assertEqual(self.runs[-1], ["systemctl", "enable", "watchpost-storage.service"])
        for argv in (["daemon-reload", "x"], ["enable"], ["mask", "watchpost-storage.service"],
                     ["start", "sshd.service"], ["start", "watchpost-storage.service;reboot"],
                     ["start", "--user"], ["edit", "watchpost-hub.service"], ["start", "watchpost-evil.service"],
                     ["poweroff"], ["isolate", "rescue.target"]):
            with self.subTest(argv=argv):
                self.refused("systemctl", *argv)

    def test_main_refuses_without_root(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("running as root")
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.module.main(["create-user", "watchpost-x"]), 2)


if __name__ == "__main__":
    unittest.main()


class ReadStateFileTests(unittest.TestCase):
    """read-state-file answers the modification time and text of a component's FORMAT or status.json,
    read as root, and nothing else."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        state = self.root / "var/lib/watchpost/storage"
        state.mkdir(parents=True)
        (state / "FORMAT").write_text("2\n")
        (state / "status.json").write_text('{"ok": true}')
        (state / "data.txt").write_text("private")
        other = self.root / "var/lib/watchpost/other"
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
        marker = self.answer("/var/lib/watchpost/storage/FORMAT")
        self.assertEqual(marker["text"], "2\n")
        self.assertIsInstance(marker["mtime"], float)
        self.assertEqual(self.answer("/var/lib/watchpost/storage/status.json")["text"], '{"ok": true}')

    def test_absent_file_is_null(self) -> None:
        self.assertEqual(self.answer("/var/lib/watchpost/missing/FORMAT"), {"mtime": None, "text": None})

    def test_only_format_and_status_of_a_component_are_read(self) -> None:
        self.refused("/var/lib/watchpost/storage/data.txt")
        self.refused("/etc/shadow")
        self.refused("/var/lib/watchpost/FORMAT")
        self.refused("/var/lib/watchpost/storage/FORMAT/extra")
        self.refused("/var/lib/watchpost/storage/../storage/FORMAT")
        self.refused("/var/lib/watchpost/Storage/FORMAT")

    def test_a_link_is_refused_not_followed(self) -> None:
        self.refused("/var/lib/watchpost/other/FORMAT")

    def test_an_oversized_file_is_refused(self) -> None:
        (self.root / "var/lib/watchpost/storage/status.json").write_text("2" * (64 * 1024 + 1))
        self.refused("/var/lib/watchpost/storage/status.json")
