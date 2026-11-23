"""Internal certificate authority (ADR-0005) with the openssl command line.

The CA key lives only on the admin machine, mode 0600, and `sign` refuses to run on a node.
A node's key is generated on the node and never leaves it: `request` writes the key and a
signing request, `sign` turns the request into a certificate on the admin machine, and
`install` verifies the result and sends key and certificate through the root helper.

Identity of a node is carried twice, so either side can check it:
  subject      O=Watchpost, OU=<role>, CN=<node_id>          (ADR-0005: node ID and role in the subject)
  SAN URI      urn:watchpost:node:<role>:<node_id>           (machine-readable form for peers)
A server certificate may also carry DNS names (`request --dns`), normally the node's tailnet
device name, so a client can reach the node by name. DNS names locate a node; they never
identify it. Identity rule for every client: verify the chain to the Watchpost CA, then
require the URI name to equal urn:watchpost:node:<role>:<node_id> for the node it means to
talk to, by exact string comparison.
openssl is always called with an argument list, never through a shell. Private key bytes are
never printed or logged.
"""

from __future__ import annotations

import calendar
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .host import Host
from .runner import RootRunner, Stage, Step

ROLES = ("storage", "vision", "hub")
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\Z")
SAN_URI = re.compile(r"^urn:watchpost:node:(storage|vision|hub):([a-z0-9][a-z0-9-]{0,62})\Z")
DNS_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\Z")
MAX_DNS_NAMES = 8
CA_DAYS_DEFAULT, CA_DAYS_MAX = 3650, 3650
NODE_DAYS_DEFAULT, NODE_DAYS_MAX = 365, 397
LAYOUT_ROOTS = ("/etc/watchpost", "/opt/watchpost", "/var/lib/watchpost")
CA_FILES = ("ca.key", "ca.crt", "serial", "index.json", "revoked.json")


class PkiError(RuntimeError):
    """Refused or failed. The message never contains key material."""


def san_uri(role: str, node_id: str) -> str:
    return f"urn:watchpost:node:{role}:{node_id}"


def check_dns_name(name: str) -> str:
    """A plain lowercase host name: no wildcard, no trailing dot, not an IP address."""
    labels = name.split(".")
    if (not name or len(name) > 253 or not all(DNS_LABEL.match(label) for label in labels)
            or labels[-1].isdigit()):
        raise PkiError(f"{name!r} is not a plain lowercase DNS name (no wildcard, no trailing dot, not an address)")
    return name


def check_dns_names(names) -> list[str]:
    unique = list(dict.fromkeys(check_dns_name(n) for n in names))
    if len(unique) > MAX_DNS_NAMES:
        raise PkiError(f"at most {MAX_DNS_NAMES} DNS names")
    return unique


def san_value(role: str, node_id: str, dns: list[str]) -> str:
    return ",".join([f"URI:{san_uri(role, node_id)}"] + [f"DNS:{n}" for n in dns])


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def check_role_and_node(role: str, node_id: str) -> None:
    if role not in ROLES:
        raise PkiError(f"role must be one of: {', '.join(ROLES)}")
    if not NODE_ID.match(node_id):
        raise PkiError("node id must be lowercase letters, digits and dashes, up to 63 characters")


def _atomic_write(path: Path, text: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _end_time(enddate_line: str) -> float:
    """Seconds since the epoch of an `openssl x509 -enddate` line (GMT)."""
    return calendar.timegm(time.strptime(enddate_line.removeprefix("notAfter="), "%b %d %H:%M:%S %Y %Z"))


class Pki:
    def __init__(self, host: Host | None = None, openssl: str | None = None, now=time.time) -> None:
        self.host = host or Host()
        self.openssl = openssl or shutil.which("openssl")
        self.now = now

    # openssl plumbing
    def ssl(self, *args: str) -> str:
        if not self.openssl:
            raise PkiError("openssl was not found; install the openssl package")
        try:
            result = subprocess.run([self.openssl, *args], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PkiError(f"openssl could not run ({type(exc).__name__})") from None
        if result.returncode != 0:
            last = (result.stderr or "").strip().splitlines()[-1:] or ["no message"]
            raise PkiError(f"openssl {args[0]} failed: {last[0]}")
        return result.stdout

    def _new_key(self, path: Path) -> None:
        old = os.umask(0o077)
        try:
            self.ssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)

    # CA directory
    @staticmethod
    def _ca_files(ca_dir: Path) -> tuple[Path, Path]:
        return ca_dir / "ca.key", ca_dir / "ca.crt"

    def _check_ca_dir_location(self, ca_dir: Path) -> None:
        resolved = str(ca_dir.resolve())
        if any(_inside(resolved, root) for root in LAYOUT_ROOTS):
            raise PkiError("the CA directory must be outside the Watchpost layout")
        for parent in [ca_dir.resolve(), *ca_dir.resolve().parents]:
            if (parent / ".git").exists():
                raise PkiError("the CA directory must be outside every git work tree")

    def _use_ca(self, ca_dir: Path) -> None:
        key, crt = self._ca_files(ca_dir)
        if not key.is_file() or not crt.is_file():
            raise PkiError("no CA here; run pki init first")
        info = key.stat()
        if info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise PkiError("ca.key must be owned by you and mode 0600")

    def init(self, ca_dir: Path, days: int = CA_DAYS_DEFAULT) -> Path:
        if not 1 <= days <= CA_DAYS_MAX:
            raise PkiError(f"CA validity must be 1 to {CA_DAYS_MAX} days")
        self._check_ca_dir_location(ca_dir)
        if (ca_dir / "ca.key").exists():
            raise PkiError("a CA already exists in this directory; refusing to replace its key")
        ca_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(ca_dir, 0o700)
        key, crt = self._ca_files(ca_dir)
        self._new_key(key)
        old = os.umask(0o077)
        try:
            self.ssl("req", "-x509", "-new", "-key", str(key), "-sha256", "-days", str(days),
                     "-subj", "/O=Watchpost/CN=Watchpost internal CA",
                     "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                     "-addext", "subjectKeyIdentifier=hash", "-out", str(crt))
        finally:
            os.umask(old)
        os.chmod(crt, 0o644)
        _atomic_write(ca_dir / "serial", "1\n", 0o600)
        _atomic_write(ca_dir / "index.json", json.dumps({"schema": 1, "issued": []}, indent=1) + "\n", 0o600)
        _atomic_write(ca_dir / "revoked.json", json.dumps({"schema": 1, "revoked": []}, indent=1) + "\n", 0o644)
        return crt

    # node side
    def request(self, pki_dir: Path, role: str, node_id: str, dns: tuple[str, ...] = ()) -> tuple[Path, Path]:
        check_role_and_node(role, node_id)
        names = check_dns_names(dns)
        pki_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(pki_dir, 0o700)
        key, csr = pki_dir / f"{role}-{node_id}.key", pki_dir / f"{role}-{node_id}.csr"
        if key.exists():
            raise PkiError("a key for this node already exists; refusing to replace it")
        self._new_key(key)
        self.ssl("req", "-new", "-key", str(key), "-sha256", "-subj", f"/O=Watchpost/OU={role}/CN={node_id}",
                 "-addext", f"subjectAltName={san_value(role, node_id, names)}", "-out", str(csr))
        _atomic_write(pki_dir / "node.marker", json.dumps({"role": role, "node_id": node_id}) + "\n", 0o600)
        return key, csr

    # admin side
    def looks_like_node(self, extra_markers: tuple[Path, ...] = ()) -> str | None:
        for root in LAYOUT_ROOTS:
            if self.host.exists(root):
                return f"{root} exists"
        for unit in self.host.listdir("/etc/systemd/system"):
            if unit.startswith("watchpost-") and unit.endswith(".service"):
                return f"unit {unit} is installed"
        for marker in extra_markers:
            if marker.exists():
                return "a node key request was made here"
        return None

    def _csr_identity(self, csr: Path) -> tuple[str, str, list[str]]:
        text = self.ssl("req", "-in", str(csr), "-noout", "-text")
        self.ssl("req", "-in", str(csr), "-noout", "-verify")
        if "prime256v1" not in text:
            raise PkiError("the request key must be P-256")
        subject = self.ssl("req", "-in", str(csr), "-noout", "-subject", "-nameopt", "RFC2253").strip()
        fields = dict(part.split("=", 1) for part in subject.removeprefix("subject=").split(",") if "=" in part)
        if fields.get("O") != "Watchpost" or set(fields) != {"O", "OU", "CN"}:
            raise PkiError("the request subject must be O=Watchpost, OU=<role>, CN=<node id>")
        san = re.search(r"X509v3 Subject Alternative Name:\s*\n\s*(.+)", text)
        entries = [e.strip() for e in san.group(1).split(",")] if san else []
        uris = [e for e in entries if e.startswith("URI:")]
        dns = [e[4:] for e in entries if e.startswith("DNS:")]
        if len(uris) != 1 or len(uris) + len(dns) != len(entries):
            raise PkiError("the request must carry exactly one URI subject alternative name and may add DNS names only")
        dns = check_dns_names(dns)
        match = SAN_URI.match(uris[0][4:])
        if not match:
            raise PkiError("the subject alternative name is not urn:watchpost:node:<role>:<node id>")
        role, node_id = match.groups()
        if (fields["OU"], fields["CN"]) != (role, node_id):
            raise PkiError("the subject and the subject alternative name name different nodes")
        return role, node_id, dns

    def _locked(self, ca_dir: Path):
        @contextlib.contextmanager
        def lock():
            with open(ca_dir / ".lock", "a+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                yield
        return lock()

    def _ca_days_left(self, ca_crt: Path) -> int:
        text = self.ssl("x509", "-in", str(ca_crt), "-noout", "-enddate").strip()
        return int((_end_time(text) - self.now()) // 86400)

    def sign(self, ca_dir: Path, csr: Path, out: Path | None = None, days: int = NODE_DAYS_DEFAULT,
             node_markers: tuple[Path, ...] = ()) -> Path:
        reason = self.looks_like_node(node_markers)
        if reason:
            raise PkiError(f"refusing to sign on a node ({reason}); run sign on the admin machine")
        if not 1 <= days <= NODE_DAYS_MAX:
            raise PkiError(f"certificate validity must be 1 to {NODE_DAYS_MAX} days")
        self._use_ca(ca_dir)
        key, crt = self._ca_files(ca_dir)
        if days > self._ca_days_left(crt):
            raise PkiError("the certificate would outlive the CA certificate")
        role, node_id, dns = self._csr_identity(csr)
        out = out or csr.with_suffix(".crt")
        if out.exists():
            raise PkiError("the output file already exists")
        with self._locked(ca_dir):
            serial = int((ca_dir / "serial").read_text().strip())
            extensions = (f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                          f"extendedKeyUsage=serverAuth,clientAuth\nsubjectAltName={san_value(role, node_id, dns)}\n"
                          f"subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
            with tempfile.TemporaryDirectory(dir=ca_dir) as scratch:
                ext_file = Path(scratch) / "ext.cnf"
                ext_file.write_text(extensions)
                self.ssl("x509", "-req", "-in", str(csr), "-CA", str(crt), "-CAkey", str(key),
                         "-set_serial", str(serial), "-days", str(days), "-sha256", "-extfile", str(ext_file),
                         "-out", str(out))
            os.chmod(out, 0o644)
            fingerprint = self.ssl("x509", "-in", str(out), "-noout", "-fingerprint", "-sha256").strip().split("=", 1)[1]
            end = self.ssl("x509", "-in", str(out), "-noout", "-enddate").strip().removeprefix("notAfter=")
            index = json.loads((ca_dir / "index.json").read_text())
            index["issued"].append({"serial": serial, "role": role, "node_id": node_id, "dns": dns,
                                    "fingerprint": fingerprint, "not_after": end, "issued": time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                                                              time.localtime(self.now()))})
            _atomic_write(ca_dir / "index.json", json.dumps(index, indent=1) + "\n", 0o600)
            _atomic_write(ca_dir / "serial", f"{serial + 1}\n", 0o600)
        return out

    def revoke(self, ca_dir: Path, serial: int | None = None, role: str | None = None, node_id: str | None = None,
               reason: str = "unspecified") -> list[int]:
        self._use_ca(ca_dir)
        with self._locked(ca_dir):
            index = json.loads((ca_dir / "index.json").read_text())["issued"]
            if serial is not None:
                chosen = [e for e in index if e["serial"] == serial]
            elif role and node_id:
                check_role_and_node(role, node_id)
                chosen = [e for e in index if e["role"] == role and e["node_id"] == node_id]
            else:
                raise PkiError("give --serial, or --role and --node-id")
            if not chosen:
                raise PkiError("no issued certificate matches")
            current = json.loads((ca_dir / "revoked.json").read_text())
            known = {e["serial"] for e in current["revoked"]}
            added = []
            for entry in chosen:
                if entry["serial"] in known:
                    continue
                current["revoked"].append({"serial": entry["serial"], "role": entry["role"], "node_id": entry["node_id"],
                                           "fingerprint": entry["fingerprint"], "reason": reason[:200],
                                           "revoked": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.now()))})
                added.append(entry["serial"])
            _atomic_write(ca_dir / "revoked.json", json.dumps(current, indent=1) + "\n", 0o644)
        return added

    # node side again
    def check_certificate(self, pki_dir: Path, cert: Path, ca_cert: Path, revoked: Path | None) -> tuple[str, str, Path]:
        """Verify the certificate against the CA and the node's own key. Returns role, node id, key path."""
        self.ssl("verify", "-CAfile", str(ca_cert), "-purpose", "sslserver", str(cert))
        text = self.ssl("x509", "-in", str(cert), "-noout", "-ext", "subjectAltName")
        uris = re.findall(r"URI:([^\s,]+)", text)
        match = SAN_URI.match(uris[0]) if len(uris) == 1 else None
        if not match:
            raise PkiError("the certificate does not carry one urn:watchpost:node:<role>:<node id> name")
        role, node_id = match.groups()
        key = pki_dir / f"{role}-{node_id}.key"
        if not key.is_file():
            raise PkiError(f"the node key for {role}:{node_id} is not in {pki_dir}; the request was made elsewhere")
        if self.ssl("pkey", "-in", str(key), "-pubout") != self.ssl("x509", "-in", str(cert), "-noout", "-pubkey"):
            raise PkiError("the certificate does not belong to this node's key")
        if revoked is not None:
            serial = int(self.ssl("x509", "-in", str(cert), "-noout", "-serial").strip().split("=")[1], 16)
            try:
                listed = {e["serial"] for e in json.loads(revoked.read_text())["revoked"]}
            except (OSError, ValueError, KeyError, TypeError):
                raise PkiError("the revocation list cannot be read") from None
            if serial in listed:
                raise PkiError("this certificate is on the revocation list")
        return role, node_id, key

    def install(self, runner: RootRunner, pki_dir: Path, cert: Path, ca_cert: Path, revoked: Path | None = None,
                etc_dir: str = "/etc/watchpost") -> tuple[str, str]:
        role, node_id, key = self.check_certificate(pki_dir, cert, ca_cert, revoked)
        tls, pki, creds = f"{etc_dir}/tls", f"{etc_dir}/pki", f"{etc_dir}/credentials"
        steps = [Step(f"create {d}", "make-dir", (d, "root", "root", mode))
                 for d, mode in ((tls, "0755"), (pki, "0755"), (creds, "0700"))]
        steps += [
            Step(f"install certificate {role}.crt", "install-file",
                 (f"{tls}/{role}.crt", Stage(f"{role}.crt", cert.read_text()), "root", "root", "0644")),
            Step("install CA certificate", "install-file",
                 (f"{pki}/ca.crt", Stage("ca.crt", ca_cert.read_text()), "root", "root", "0644")),
            Step(f"install node key as credential {role}-tls-key", "install-file",
                 (f"{creds}/{role}-tls-key", Stage(f"{role}-tls-key", key.read_text()), "root", "root", "0600")),
        ]
        if revoked is not None:
            steps.append(Step("install revocation list", "install-file",
                              (f"{pki}/revoked.json", Stage("revoked.json", revoked.read_text()), "root", "root", "0644")))
        for step in steps:
            runner.run(step)
        runner.finish()
        return role, node_id

    def expiry_days(self, cert_path: str) -> int | None:
        """Days until a certificate on this host expires, or None when it is absent or unreadable."""
        real = self.host.real(cert_path)
        if not real.is_file():
            return None
        try:
            text = self.ssl("x509", "-in", str(real), "-noout", "-enddate").strip()
            ended = _end_time(text)
        except (PkiError, ValueError):
            return None
        return int((ended - self.now()) // 86400)
