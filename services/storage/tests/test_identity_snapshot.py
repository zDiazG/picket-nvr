import base64
import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from watchpost_storage import identity_snapshot
from watchpost_storage.accounts import AccountError, AccountStore, IdentitySnapshotConflict


KEY = b"test-only-signing-key-that-is-long-enough"
PASSWORD = "correct horse battery"


class Clock:
    now = 1_800_000_000

    def __call__(self):
        return self.now


def verifier(password=PASSWORD):
    salt = b"s" * 16
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, dklen=32,
                            maxmem=128 * 2**15 * 8 * 2 + (1 << 20))
    enc = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
    return f"scrypt:32768:8:1:{enc(salt)}:{enc(digest)}"


def signed(generation=1, issued=1_800_000_000, expires=1_800_086_400, grants=None,
           user_id="5e11ef6c-2e5a-4ad0-a9f2-3dedb30e23fe", role="viewer"):
    payload = {"schema": 1, "generation": generation, "issued_at": issued,
               "expires_at": expires, "accounts": [{"user_id": user_id,
               "user_name": "diaz", "verifier": verifier(),
               "role": role, "grants": grants if grants is not None else [
                   {"camera_id": "front-door", "actions": ["view_live"]}]}]}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    payload["signature"] = hmac.new(KEY, canonical, hashlib.sha256).hexdigest()
    return payload


class IdentitySnapshot(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = Clock()
        self.store = AccountStore(Path(self.temp.name) / "accounts.sqlite3", clock=self.clock)

    def test_existing_local_database_gets_additive_federation_columns(self):
        path = Path(self.temp.name) / "legacy.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE users (username TEXT PRIMARY KEY, kdf TEXT NOT NULL, salt BLOB NOT NULL, "
                       "hash BLOB NOT NULL, role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, "
                       "session_version INTEGER NOT NULL DEFAULT 1, all_cameras INTEGER NOT NULL DEFAULT 1, "
                       "created REAL NOT NULL)")
        path.chmod(0o600)
        AccountStore(path, clock=self.clock)
        with sqlite3.connect(path) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        self.assertTrue({"federated", "federated_id"} <= columns)

    def test_signature_is_required_and_tampering_is_refused(self):
        payload = signed()
        self.assertEqual(identity_snapshot.validate_snapshot(payload, KEY, self.clock.now)["generation"], 1)
        payload["accounts"][0]["role"] = "admin"
        with self.assertRaisesRegex(ValueError, "signature mismatch"):
            identity_snapshot.validate_snapshot(payload, KEY, self.clock.now)

    def test_expired_and_overlong_snapshots_are_refused(self):
        with self.assertRaisesRegex(ValueError, "validity"):
            identity_snapshot.validate_snapshot(signed(expires=self.clock.now), KEY, self.clock.now)
        with self.assertRaisesRegex(ValueError, "validity"):
            identity_snapshot.validate_snapshot(signed(expires=self.clock.now + 86401), KEY, self.clock.now)
        with self.assertRaisesRegex(ValueError, "validity"):
            identity_snapshot.validate_snapshot(signed(issued=self.clock.now + 50,
                                                        expires=self.clock.now + 86450), KEY, self.clock.now)

    def test_snapshot_installs_password_and_exact_camera_actions(self):
        self.store.replace_federated_snapshot(signed())
        result = self.store.authenticate("diaz", PASSWORD, "192.0.2.1")
        self.assertTrue(result.ok)
        self.assertEqual(result.account.role, "viewer")
        self.assertTrue(result.account.may_view("front-door", "view_live"))
        self.assertFalse(result.account.may_view("front-door", "view_archive"))
        session = self.store.create_session("diaz", "192.0.2.1")
        found = self.store.lookup_session(session.token, "192.0.2.1")
        self.assertIsNotNone(found)
        self.assertFalse(found.may_ptz("front-door"))

    def test_snapshot_expiry_invalidates_login_and_existing_sessions(self):
        self.store.replace_federated_snapshot(signed(expires=self.clock.now + 10))
        session = self.store.create_session("diaz", "192.0.2.1")
        self.clock.now += 10
        self.assertFalse(self.store.authenticate("diaz", PASSWORD, "192.0.2.1").ok)
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.1"))

    def test_unchanged_refresh_preserves_sessions_but_changed_grants_revoke_them(self):
        self.store.replace_federated_snapshot(signed())
        session = self.store.create_session("diaz", "192.0.2.1")
        self.store.replace_federated_snapshot(signed(generation=2))
        self.assertIsNotNone(self.store.lookup_session(session.token, "192.0.2.1"))
        changed = signed(generation=3, grants=[{"camera_id": "front-door", "actions": ["view_archive"]}])
        self.store.replace_federated_snapshot(changed)
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.1"))

    def test_recreated_hub_user_invalidates_the_previous_session(self):
        self.store.replace_federated_snapshot(signed())
        session = self.store.create_session("diaz", "192.0.2.1")
        self.store.replace_federated_snapshot(signed(generation=2,
            user_id="27a2cfa8-82a0-4588-9e4e-424e47c3bc50"))
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.1"))

    def test_hub_admin_maps_to_storage_operator_capability(self):
        self.store.replace_federated_snapshot(signed(role="admin", grants=[
            {"camera_id": "front-door", "actions": ["view_live", "view_archive", "ptz"]}]))
        account = self.store.authenticate("diaz", PASSWORD, "192.0.2.1").account
        self.assertEqual(account.role, "operator")
        self.assertTrue(account.may_ptz("front-door"))

    def test_local_account_commands_stop_after_federation(self):
        self.store.replace_federated_snapshot(signed())
        with self.assertRaisesRegex(AccountError, "disabled while Hub"):
            self.store.create_account("second", PASSWORD, "viewer")

    def test_old_generation_and_existing_local_accounts_are_not_overwritten(self):
        self.store.replace_federated_snapshot(signed())
        with self.assertRaises(IdentitySnapshotConflict):
            self.store.replace_federated_snapshot(signed())
        other = AccountStore(Path(self.temp.name) / "local.sqlite3", clock=self.clock)
        other.create_account("local", PASSWORD, "admin")
        with self.assertRaises(IdentitySnapshotConflict):
            other.replace_federated_snapshot(signed())

    def test_failed_snapshot_keeps_previous_cache(self):
        self.store.replace_federated_snapshot(signed())
        bad = signed(generation=2, grants=[{"camera_id": "bad/id", "actions": ["view_live"]}])
        with self.assertRaises(AccountError):
            self.store.replace_federated_snapshot(bad)
        self.assertTrue(self.store.authenticate("diaz", PASSWORD, "192.0.2.1").ok)


if __name__ == "__main__":
    unittest.main()
