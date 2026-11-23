"""Internal CA with the real openssl CLI in a temporary directory. No system path is touched."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import deploy_fakes as fakes
from watchpost_deploy import cli
from watchpost_deploy.host import Host
from watchpost_deploy.pki import Pki, PkiError, san_uri
from watchpost_deploy.runner import RootRunner

OPENSSL = shutil.which("openssl")


class Collect(RootRunner):
    def __init__(self) -> None:
        self.steps = []

    def run(self, step):
        self.steps.append(step)
        return ""


def openssl(*args: str) -> str:
    return subprocess.run([OPENSSL, *args], capture_output=True, text=True, check=True).stdout


@unittest.skipUnless(OPENSSL, "openssl is not installed; PKI tests skipped")
class PkiBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.admin_root = self.base / "admin-root"
        self.admin_root.mkdir()
        self.pki = Pki(Host(self.admin_root))
        self.ca = self.base / "ca"
        self.node = self.base / "node-pki"
        self.pki.init(self.ca)

    def request_and_sign(self, role="storage", node="storage-01", days=365, node_dir=None):
        key, csr = self.pki.request(node_dir or self.node, role, node)
        return key, csr, self.pki.sign(self.ca, csr, days=days)


class InitTests(PkiBase):
    def test_ca_files_and_modes(self) -> None:
        self.assertEqual(oct((self.ca / "ca.key").stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(self.ca.stat().st_mode & 0o777), "0o700")
        text = openssl("x509", "-in", str(self.ca / "ca.crt"), "-noout", "-text")
        self.assertIn("CA:TRUE", text)
        self.assertIn("prime256v1", openssl("pkey", "-in", str(self.ca / "ca.key"), "-text", "-noout"))
        self.assertEqual((self.ca / "serial").read_text().strip(), "1")

    def test_init_never_replaces_a_key(self) -> None:
        before = (self.ca / "ca.key").read_bytes()
        with self.assertRaisesRegex(PkiError, "already exists"):
            self.pki.init(self.ca)
        self.assertEqual(before, (self.ca / "ca.key").read_bytes())

    def test_init_refuses_layout_and_git_work_tree(self) -> None:
        with self.assertRaisesRegex(PkiError, "outside the Watchpost layout"):
            self.pki.init(Path("/etc/watchpost/ca"))
        repo = self.base / "repo"
        (repo / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(PkiError, "git work tree"):
            self.pki.init(repo / "ca")
        self.assertFalse((repo / "ca").exists())

    def test_ca_validity_bound(self) -> None:
        with self.assertRaises(PkiError):
            self.pki.init(self.base / "ca2", days=0)
        with self.assertRaises(PkiError):
            self.pki.init(self.base / "ca2", days=4000)


class RequestTests(PkiBase):
    def test_key_stays_private_and_request_carries_the_identity(self) -> None:
        key, csr = self.pki.request(self.node, "storage", "storage-01")
        self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
        text = openssl("req", "-in", str(csr), "-noout", "-text")
        self.assertIn("URI:urn:watchpost:node:storage:storage-01", text)
        self.assertIn("OU=storage", text.replace(" = ", "="))
        self.assertNotIn("PRIVATE KEY", csr.read_text())
        self.assertEqual(list(self.ca.glob("*storage-01*")), [])

    def test_request_refuses_to_replace_a_key_and_bad_names(self) -> None:
        self.pki.request(self.node, "storage", "storage-01")
        with self.assertRaisesRegex(PkiError, "already exists"):
            self.pki.request(self.node, "storage", "storage-01")
        for role, node in (("cameras", "n1"), ("storage", "Bad Name"), ("storage", "a/b"), ("storage", "")):
            with self.assertRaises(PkiError):
                self.pki.request(self.node, role, node)


class DnsNameTests(PkiBase):
    HOST = "storage-01.tail1234.ts.net"

    def test_dns_names_are_carried_into_the_certificate_and_recorded(self) -> None:
        key, csr = self.pki.request(self.node, "storage", "storage-01", (self.HOST, "storage-01.alt.example.invalid", self.HOST))
        cert = self.pki.sign(self.ca, csr)
        text = openssl("x509", "-in", str(cert), "-noout", "-ext", "subjectAltName")
        self.assertIn("URI:urn:watchpost:node:storage:storage-01", text)
        self.assertIn(f"DNS:{self.HOST}", text)
        self.assertEqual(text.count(f"DNS:{self.HOST}"), 1, "duplicates collapse")
        self.assertEqual(json.loads((self.ca / "index.json").read_text())["issued"][0]["dns"],
                         [self.HOST, "storage-01.alt.example.invalid"])
        self.assertEqual(self.pki.check_certificate(self.node, cert, self.ca / "ca.crt", None)[:2], ("storage", "storage-01"))

    def test_no_dns_option_keeps_the_uri_only_certificate(self) -> None:
        _, _, cert = self.request_and_sign()
        self.assertNotIn("DNS:", openssl("x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"))

    def test_bad_names_are_refused_before_a_key_is_made(self) -> None:
        for bad in ("*.example.invalid", "Host.Example", "host.example.", "192.0.2.1", "a..b", "-a.example", "x" * 64 + ".example", ""):
            with self.subTest(bad), self.assertRaises(PkiError):
                self.pki.request(self.node, "storage", "storage-01", (bad,))
        self.assertFalse((self.node / "storage-storage-01.key").exists())

    def test_cli_option_is_repeatable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = Host(Path(tmp))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["pki", "request", "--role", "storage", "--node-id", "s1", "--pki-dir", str(Path(tmp) / "p"),
                                 "--dns", "a.example.invalid", "--dns", "b.example.invalid"], host=host)
            self.assertEqual(code, 0, err.getvalue())
            self.assertIn("DNS:a.example.invalid", openssl("req", "-in", str(Path(tmp) / "p/storage-s1.csr"), "-noout", "-text"))

    def test_client_checks_chain_host_name_and_the_exact_uri(self) -> None:
        """Real pki output on both ends: host name checking can stay on, and identity is the URI."""
        import socket
        import ssl
        import threading
        key, csr = self.pki.request(self.node, "storage", "storage-01", (self.HOST,))
        cert = self.pki.sign(self.ca, csr)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(str(cert), str(key))
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(10)
        self.addCleanup(listener.close)

        def serve() -> None:
            while True:
                try:
                    raw, _ = listener.accept()
                except OSError:
                    return
                try:
                    with server.wrap_socket(raw, server_side=True):
                        pass
                except (ssl.SSLError, OSError):
                    raw.close()
        threading.Thread(target=serve, daemon=True).start()

        def connect(name: str):
            client = ssl.create_default_context(cafile=str(self.ca / "ca.crt"))
            self.assertTrue(client.check_hostname)
            with socket.create_connection(listener.getsockname(), timeout=10) as raw:
                with client.wrap_socket(raw, server_hostname=name) as tls:
                    return tls.getpeercert()["subjectAltName"]

        sans = connect(self.HOST)
        self.assertIn(("URI", san_uri("storage", "storage-01")), sans)
        self.assertEqual([v for k, v in sans if k == "URI"], ["urn:watchpost:node:storage:storage-01"])
        with self.assertRaises(ssl.SSLCertVerificationError):
            connect("other-host.tail1234.ts.net")


class SignTests(PkiBase):
    def test_certificate_content_and_chain(self) -> None:
        _, _, cert = self.request_and_sign()
        text = openssl("x509", "-in", str(cert), "-noout", "-text")
        self.assertIn("URI:urn:watchpost:node:storage:storage-01", text)
        self.assertIn("CA:FALSE", text)
        self.assertIn("TLS Web Server Authentication", text)
        self.assertIn("TLS Web Client Authentication", text)
        self.assertIn("OK", openssl("verify", "-CAfile", str(self.ca / "ca.crt"), str(cert)))

    def test_serials_increase_and_are_recorded(self) -> None:
        self.request_and_sign("storage", "storage-01")
        self.request_and_sign("vision", "vision-01")
        index = json.loads((self.ca / "index.json").read_text())["issued"]
        self.assertEqual([e["serial"] for e in index], [1, 2])
        self.assertEqual(index[1]["role"], "vision")
        self.assertEqual((self.ca / "serial").read_text().strip(), "3")

    def test_validity_bounds(self) -> None:
        _, csr = self.pki.request(self.node, "hub", "hub-01")
        for days in (0, 398, -5):
            with self.assertRaisesRegex(PkiError, "validity"):
                self.pki.sign(self.ca, csr, days=days)
        short = self.base / "short-ca"
        pki = Pki(Host(self.admin_root))
        pki.init(short, days=30)
        with self.assertRaisesRegex(PkiError, "outlive the CA"):
            pki.sign(short, csr, days=60)
        self.assertEqual((self.ca / "serial").read_text().strip(), "1")

    def test_ca_key_mode_is_enforced(self) -> None:
        _, csr = self.pki.request(self.node, "hub", "hub-01")
        os.chmod(self.ca / "ca.key", 0o644)
        with self.assertRaisesRegex(PkiError, "mode 0600"):
            self.pki.sign(self.ca, csr)

    def test_refuses_on_a_node(self) -> None:
        _, csr = self.pki.request(self.node, "hub", "hub-01")
        for prepare, what in ((lambda r: (r / "etc/watchpost").mkdir(parents=True), "/etc/watchpost"),
                              (lambda r: (r / "etc/systemd/system").mkdir(parents=True) or
                               (r / "etc/systemd/system/watchpost-storage.service").write_text(""), "unit")):
            root = Path(tempfile.mkdtemp(dir=self.base))
            prepare(root)
            with self.assertRaisesRegex(PkiError, "refusing to sign on a node"):
                Pki(Host(root)).sign(self.ca, csr)
        with self.assertRaisesRegex(PkiError, "node key request"):
            self.pki.sign(self.ca, csr, node_markers=(self.node / "node.marker",))
        self.assertEqual((self.ca / "serial").read_text().strip(), "1")

    def test_refuses_unusual_requests(self) -> None:
        def make(name, subject, san, algorithm=("EC", "-pkeyopt", "ec_paramgen_curve:P-256")):
            key, csr = self.base / f"{name}.key", self.base / f"{name}.csr"
            openssl("genpkey", "-algorithm", algorithm[0], *algorithm[1:], "-out", str(key))
            args = ["req", "-new", "-key", str(key), "-subj", subject, "-out", str(csr)]
            if san:
                args += ["-addext", f"subjectAltName={san}"]
            openssl(*args)
            return csr
        cases = {
            "mismatch": make("a", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:watchpost:node:hub:n1"),
            "two": make("b", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:watchpost:node:storage:n1,URI:urn:watchpost:node:storage:n2"),
            "ip": make("g", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:watchpost:node:storage:n1,IP:192.0.2.1"),
            "wildcard": make("h", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:watchpost:node:storage:n1,DNS:*.example.invalid"),
            "no-san": make("c", "/O=Watchpost/OU=storage/CN=n1", None),
            "wrong-urn": make("d", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:other:storage:n1"),
            "rsa": make("e", "/O=Watchpost/OU=storage/CN=n1", "URI:urn:watchpost:node:storage:n1",
                        ("RSA", "-pkeyopt", "rsa_keygen_bits:2048")),
            "extra-field": make("f", "/O=Watchpost/OU=storage/CN=n1/L=elsewhere", "URI:urn:watchpost:node:storage:n1"),
        }
        for name, csr in cases.items():
            with self.assertRaises(PkiError, msg=name):
                self.pki.sign(self.ca, csr)
        self.assertEqual(json.loads((self.ca / "index.json").read_text())["issued"], [])

    def test_never_overwrites_the_output(self) -> None:
        _, csr, cert = self.request_and_sign()
        with self.assertRaisesRegex(PkiError, "already exists"):
            self.pki.sign(self.ca, csr, out=cert)


class RevokeTests(PkiBase):
    def test_revoke_by_serial_and_node(self) -> None:
        self.request_and_sign("storage", "storage-01")
        self.request_and_sign("vision", "vision-01")
        self.assertEqual(self.pki.revoke(self.ca, serial=1, reason="lost"), [1])
        self.assertEqual(self.pki.revoke(self.ca, serial=1), [])
        self.assertEqual(self.pki.revoke(self.ca, role="vision", node_id="vision-01"), [2])
        listed = json.loads((self.ca / "revoked.json").read_text())["revoked"]
        self.assertEqual([e["serial"] for e in listed], [1, 2])
        self.assertEqual(listed[0]["reason"], "lost")
        with self.assertRaisesRegex(PkiError, "no issued certificate"):
            self.pki.revoke(self.ca, serial=99)
        with self.assertRaises(PkiError):
            self.pki.revoke(self.ca)


class InstallTests(PkiBase):
    def test_install_sends_key_certificate_and_ca_through_the_helper_steps(self) -> None:
        key, _, cert = self.request_and_sign()
        runner = Collect()
        role, node = self.pki.install(runner, self.node, cert, self.ca / "ca.crt")
        self.assertEqual((role, node), ("storage", "storage-01"))
        destinations = [s.args[0] for s in runner.steps if s.verb == "install-file"]
        self.assertEqual(destinations, ["/etc/watchpost/tls/storage.crt", "/etc/watchpost/pki/ca.crt",
                                        "/etc/watchpost/credentials/storage-tls-key"])
        key_step = runner.steps[-1]
        self.assertEqual(key_step.args[1].content, key.read_text())
        self.assertEqual(key_step.args[4], "0600")
        self.assertNotIn("PRIVATE", "".join(a.content for s in runner.steps[:-1] for a in s.args if hasattr(a, "content")))
        self.assertNotIn((self.ca / "ca.key").read_text(),
                         "".join(a.content for s in runner.steps for a in s.args if hasattr(a, "content")))

    def test_install_through_the_real_helper_in_a_temporary_root(self) -> None:
        sb = fakes.Sandbox()
        self.addCleanup(sb.close)
        (sb.root / "etc/watchpost").mkdir()
        _, _, cert = self.request_and_sign()
        self.pki.install(sb.runner(), self.node, cert, self.ca / "ca.crt")
        self.assertEqual((sb.root / "etc/watchpost/tls/storage.crt").read_text(), cert.read_text())
        key_file = sb.root / "etc/watchpost/credentials/storage-tls-key"
        self.assertEqual(oct(key_file.stat().st_mode & 0o777), "0o600")
        self.assertEqual(key_file.read_text(), (self.node / "storage-storage-01.key").read_text())
        self.assertEqual(list((sb.state / "staging").glob("*")), [])

    def test_refuses_foreign_key_other_ca_and_revoked(self) -> None:
        _, _, cert = self.request_and_sign("storage", "storage-01")
        other_node = self.base / "other-node"
        self.pki.request(other_node, "storage", "storage-01")
        with self.assertRaisesRegex(PkiError, "does not belong"):
            self.pki.install(Collect(), other_node, cert, self.ca / "ca.crt")
        rogue = self.base / "rogue-ca"
        Pki(Host(self.admin_root)).init(rogue)
        with self.assertRaises(PkiError):
            self.pki.install(Collect(), self.node, cert, rogue / "ca.crt")
        self.pki.revoke(self.ca, serial=1)
        runner = Collect()
        with self.assertRaisesRegex(PkiError, "revocation list"):
            self.pki.install(runner, self.node, cert, self.ca / "ca.crt", self.ca / "revoked.json")
        self.assertEqual(runner.steps, [])

    def test_refuses_when_the_request_was_made_elsewhere(self) -> None:
        _, _, cert = self.request_and_sign()
        with self.assertRaisesRegex(PkiError, "node key"):
            self.pki.install(Collect(), self.base / "empty", cert, self.ca / "ca.crt")

    def test_expiry_days(self) -> None:
        _, _, cert = self.request_and_sign(days=90)
        target = self.admin_root / "etc/watchpost/tls"
        target.mkdir(parents=True)
        shutil.copy(cert, target / "storage.crt")
        days = self.pki.expiry_days("/etc/watchpost/tls/storage.crt")
        self.assertIn(days, (89, 90))
        self.assertIsNone(self.pki.expiry_days("/etc/watchpost/tls/missing.crt"))


@unittest.skipUnless(OPENSSL, "openssl is not installed; PKI tests skipped")
class CliTests(unittest.TestCase):
    def test_init_request_sign_revoke_through_the_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host = Host(base / "root")
            (base / "root").mkdir()
            ca, node = base / "ca", base / "pki"

            def call(*argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main(["pki", *argv], host=host)
                return code, out.getvalue(), err.getvalue()

            self.assertEqual(call("init", "--ca-dir", str(ca))[0], 0)
            code, out, _ = call("request", "--role", "vision", "--node-id", "vision-01", "--pki-dir", str(node))
            self.assertEqual(code, 0)
            self.assertNotIn("PRIVATE", out)
            csr = node / "vision-vision-01.csr"
            self.assertEqual(call("sign", "--csr", str(csr), "--ca-dir", str(ca))[0], 0)
            self.assertEqual(call("revoke", "--ca-dir", str(ca), "--serial", "1")[0], 0)
            code, _, err = call("sign", "--csr", str(csr), "--ca-dir", str(ca))
            self.assertEqual(code, 2)
            self.assertIn("already exists", err)
            self.assertEqual(san_uri("hub", "h1"), "urn:watchpost:node:hub:h1")


if __name__ == "__main__":
    unittest.main()
