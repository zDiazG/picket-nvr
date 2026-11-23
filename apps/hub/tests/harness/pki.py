"""A throwaway certificate authority made with the openssl command line.

Certificates are P-256 and carry the identity the way the deploy tool issues it: subject
OU=<role>, CN=<node_id>, and the SAN URI urn:watchpost:node:<role>:<node_id>.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def openssl_available() -> bool:
    return shutil.which("openssl") is not None


def _run(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True, timeout=60)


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

    def issue(self, role: str, node_id: str, *, usage: str, extra_san: str = "") -> tuple[Path, Path]:
        """Returns (certificate, key). `usage` is serverAuth or clientAuth."""
        self._serial += 1
        stem = f"{role}-{node_id}-{self._serial}"
        key, request = self.directory / f"{stem}.key", self.directory / f"{stem}.csr"
        certificate, extensions = self.directory / f"{stem}.crt", self.directory / f"{stem}.ext"
        san = f"URI:urn:watchpost:node:{role}:{node_id}" + (f",{extra_san}" if extra_san else "")
        extensions.write_text("\n".join([
            "basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature",
            f"extendedKeyUsage={usage}", "authorityKeyIdentifier=keyid", f"subjectAltName={san}"]) + "\n")
        _run("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", str(key), "-out", str(request), "-subj", f"/O=Watchpost/OU={role}/CN={node_id}")
        _run("x509", "-req", "-in", str(request), "-CA", str(self.certificate), "-CAkey", str(self.key),
             "-set_serial", str(1000 + self._serial), "-days", "1", "-extfile", str(extensions),
             "-out", str(certificate))
        os.chmod(key, 0o600)
        return certificate, key
