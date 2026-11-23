"""A throwaway certificate authority for tests, made with the openssl command line.

Tests that need it call require_openssl(). A missing openssl skips the test, unless
WATCHPOST_REQUIRE_OPENSSL=1 is set (CI sets it), in which case it fails.
Certificates are P-256, like the ones the deploy tool will issue (ADR-0005); the subject
carries the role in OU and the node ID in CN.
"""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import unittest
from pathlib import Path


def require_openssl(test: unittest.TestCase) -> None:
    if shutil.which("openssl") is not None:
        return
    if os.environ.get("WATCHPOST_REQUIRE_OPENSSL") == "1":
        test.fail("openssl is required here (WATCHPOST_REQUIRE_OPENSSL=1)")
    test.skipTest("openssl is not installed; the mutual TLS tests need it")


def _run(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=cwd, timeout=60)


class Authority:
    def __init__(self, directory: Path, name: str = "test-ca") -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.key = directory / f"{name}.key"
        self.certificate = directory / f"{name}.crt"
        _run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", str(self.key), "-out", str(self.certificate), "-days", "2", "-subj", f"/CN={name}",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             "-addext", "subjectKeyIdentifier=hash")
        self._serial = 0

    def issue(self, name: str, subject: str, *, usage: str = "clientAuth", san: str | None = None,
              days: int = 1) -> tuple[Path, Path]:
        """Sign a new key. ``subject`` is an openssl -subj string, for example /OU=vision/CN=vision-01."""
        self._serial += 1
        key = self.directory / f"{name}.key"
        request = self.directory / f"{name}.csr"
        certificate = self.directory / f"{name}.crt"
        extensions = self.directory / f"{name}.ext"
        lines = ["basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature",
                 f"extendedKeyUsage={usage}",
                 "authorityKeyIdentifier=keyid"]   # strict verifiers (Python 3.13+) require it
        if san:
            lines.append(f"subjectAltName={san}")
        extensions.write_text("\n".join(lines) + "\n")
        _run("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", str(key), "-out", str(request), "-subj", subject)
        _run("x509", "-req", "-in", str(request), "-CA", str(self.certificate), "-CAkey", str(self.key),
             "-set_serial", str(1000 + self._serial), "-days", str(days), "-extfile", str(extensions),
             "-out", str(certificate))
        os.chmod(key, 0o600)
        return certificate, key


def client_context(authority_certificate: Path, client: tuple[Path, Path] | None) -> ssl.SSLContext:
    """A client context that trusts one CA and optionally presents a certificate."""
    context = ssl.create_default_context(cafile=str(authority_certificate))
    context.check_hostname = False
    if client is not None:
        context.load_cert_chain(str(client[0]), str(client[1]))
    return context
