import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from watchpost_storage import accounts  # noqa: E402
from watchpost_storage.accounts import AccountError, AccountStore  # noqa: E402

PASSWORD = "correct horse battery"
FAST = 2**4


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clock = Clock()
        self.store = AccountStore(self.dir / "accounts.sqlite3", clock=self.clock, scrypt_n=FAST)
        self.store.create_account("ana", PASSWORD, "operator")

    def sign_in(self, password=PASSWORD, name="ana", source="192.0.2.5"):
        return self.store.authenticate(name, password, source)


class Hashing(Base):
    def test_hash_is_salted_per_user_and_stores_its_parameters(self) -> None:
        self.store.create_account("bo", PASSWORD, "viewer")
        db = sqlite3.connect(self.store.path)
        rows = dict((r[0], r[1:]) for r in db.execute("SELECT username,kdf,salt,hash FROM users"))
        db.close()
        self.assertTrue(rows["ana"][0].startswith("scrypt:16:8:1"))
        self.assertNotEqual(rows["ana"][1], rows["bo"][1])
        self.assertNotEqual(rows["ana"][2], rows["bo"][2])
        self.assertNotIn(PASSWORD.encode(), rows["ana"][2])

    def test_default_parameters_follow_the_design(self) -> None:
        store = AccountStore(self.dir / "default.sqlite3")
        self.assertEqual(store.kdf, "scrypt:32768:8:1")

    def test_short_and_invalid_passwords_are_refused(self) -> None:
        for bad in ("short", "x" * 300, "has\x00nul-char-here"):
            with self.assertRaises(AccountError):
                self.store.create_account("cy", bad, "viewer")

    def test_pbkdf2_hashes_verify_and_upgrade_to_the_current_parameters(self) -> None:
        salt = b"s" * 16
        digest = accounts._derive("pbkdf2-sha256:1000", PASSWORD.encode(), salt)
        db = sqlite3.connect(self.store.path)
        db.execute("UPDATE users SET kdf='pbkdf2-sha256:1000', salt=?, hash=? WHERE username='ana'", (salt, digest))
        db.commit()
        db.close()
        self.assertTrue(self.sign_in().ok)
        db = sqlite3.connect(self.store.path)
        self.assertTrue(db.execute("SELECT kdf FROM users").fetchone()[0].startswith("scrypt:"))
        db.close()
        self.assertTrue(self.sign_in().ok)

    def test_compare_is_constant_time_primitive(self) -> None:
        called = []
        real = accounts.hmac.compare_digest
        accounts.hmac.compare_digest = lambda a, b: called.append(1) or real(a, b)
        self.addCleanup(setattr, accounts.hmac, "compare_digest", real)
        self.assertTrue(self.sign_in().ok)
        self.assertTrue(called)

    def test_unknown_account_does_the_same_work(self) -> None:
        calls = []
        real = accounts._derive
        accounts._derive = lambda *a, **k: calls.append(1) or real(*a, **k)
        self.addCleanup(setattr, accounts, "_derive", real)
        self.assertFalse(self.sign_in(name="nobody").ok)
        self.assertFalse(self.sign_in(password="wrong password here").ok)
        self.assertEqual(len(calls), 2)

    def test_database_permissions_are_checked(self) -> None:
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.store.path.chmod(0o644)
        with self.assertRaises(AccountError):
            AccountStore(self.store.path, scrypt_n=FAST)


class Lockout(Base):
    def test_five_failures_lock_the_account_even_for_the_right_password(self) -> None:
        for _ in range(5):
            self.assertEqual(self.sign_in("wrong password 1").reason, "invalid")
        result = self.sign_in()
        self.assertEqual((result.ok, result.reason), (False, "locked"))
        self.assertGreater(result.retry_after, 0)
        self.clock.now += 31
        self.assertTrue(self.sign_in().ok)

    def test_lock_delay_doubles_up_to_the_cap(self) -> None:
        delays = []
        for _ in range(5):
            self.sign_in("wrong password 1")
        for _ in range(8):
            delays.append(self.sign_in().retry_after)
            self.clock.now += delays[-1] + 1
            self.sign_in("wrong password 1")
        self.assertEqual(delays[0], 30)
        self.assertEqual(delays[1], 60)
        self.assertEqual(delays[2], 120)
        self.assertEqual(max(delays), accounts.LOCK_MAX_SECONDS)

    def test_source_lock_covers_other_account_names(self) -> None:
        for index in range(5):
            self.sign_in("wrong password 1", name=f"ghost{index}", source="198.51.100.9")
        self.assertEqual(self.sign_in(source="198.51.100.9").reason, "locked")
        self.assertTrue(self.sign_in(source="192.0.2.6").ok)

    def test_a_lock_on_the_account_does_not_reach_other_sources(self) -> None:
        for _ in range(5):
            self.assertEqual(self.sign_in("wrong password 1", source="198.51.100.9").reason, "invalid")
        self.assertEqual(self.sign_in(source="198.51.100.9").reason, "locked")
        # Someone else guessing from another device cannot keep the account locked for its owner.
        self.assertTrue(self.sign_in(source="192.0.2.6").ok)

    def test_failures_from_many_sources_stop_at_the_global_limit(self) -> None:
        for index in range(accounts.GLOBAL_LOCK_AFTER):
            self.assertEqual(self.sign_in("wrong password 1", name=f"ghost{index}",
                                          source=f"10.7.{index // 200}.{index % 200}").reason, "invalid")
        result = self.sign_in(source="192.0.2.6")
        self.assertEqual((result.ok, result.reason), (False, "locked"))
        self.clock.now += accounts.GLOBAL_LOCK_SECONDS + 1
        self.assertTrue(self.sign_in(source="192.0.2.6").ok)

    def test_global_failures_expire_when_spread_over_time(self) -> None:
        for index in range(accounts.GLOBAL_LOCK_AFTER * 2):
            self.sign_in("wrong password 1", name=f"ghost{index}", source=f"10.8.{index // 200}.{index % 200}")
            self.clock.now += accounts.GLOBAL_DECAY_SECONDS + 1
        self.assertTrue(self.sign_in(source="192.0.2.6").ok)

    def test_a_password_change_clears_the_pair_locks_of_that_account(self) -> None:
        for source in ("203.0.113.21", "203.0.113.22"):
            self.sign_in("wrong password 1", source=source)
        self.sign_in("wrong password 1", name="ghost", source="203.0.113.23")
        self.store.set_password("ana", "a brand new password 1")
        db = sqlite3.connect(self.store.path)
        keys = [row[0] for row in db.execute("SELECT key FROM throttle WHERE kind='pair'")]
        db.close()
        self.assertEqual(keys, ["ghost|203.0.113.23"])

    def test_success_clears_the_account_counter(self) -> None:
        for round_ in range(2):
            for index in range(4):
                self.sign_in("wrong password 1", source=f"10.4.{round_}.{index}")
            self.assertTrue(self.sign_in(source="203.0.113.19").ok)

    def test_unknown_names_are_tracked_without_unbounded_growth(self) -> None:
        old = accounts.MAX_THROTTLE_ROWS
        accounts.MAX_THROTTLE_ROWS = 20
        self.addCleanup(setattr, accounts, "MAX_THROTTLE_ROWS", old)
        for index in range(60):
            self.sign_in("wrong password 1", name=f"user{index}", source=f"10.3.0.{index}")
            self.clock.now += 1
        db = sqlite3.connect(self.store.path)
        self.assertLessEqual(db.execute("SELECT COUNT(*) FROM throttle").fetchone()[0], 20)
        db.close()

    def test_lockout_is_audited_once_at_the_moment_it_engages(self) -> None:
        for _ in range(8):
            self.sign_in("wrong password 1")
        events = [r["event"] for r in self.store.audit_rows()]
        self.assertEqual(events.count("lockout"), 1)
        self.assertEqual(events.count("signin_fail"), 5)

    def test_source_networks_restrict_sign_in(self) -> None:
        self.store.create_account("dee", PASSWORD, "viewer", networks=["192.0.2.0/24"])
        self.assertTrue(self.sign_in(name="dee", source="192.0.2.9").ok)
        self.assertFalse(self.sign_in(name="dee", source="198.51.100.9").ok)

    def test_disabled_account_cannot_sign_in(self) -> None:
        self.store.set_enabled("ana", False)
        self.assertFalse(self.sign_in().ok)


class Sessions(Base):
    def start(self, source="192.0.2.5", replace=None):
        self.assertTrue(self.sign_in(source=source).ok)
        return self.store.create_session("ana", source, replace)

    def test_only_the_digest_is_stored(self) -> None:
        session = self.start()
        db = sqlite3.connect(self.store.path)
        stored = db.execute("SELECT digest FROM sessions").fetchone()[0]
        db.close()
        self.assertNotEqual(stored, session.token)
        self.assertEqual(stored, accounts._hash_digest(session.token))
        self.assertGreaterEqual(len(session.token), 43)

    def test_idle_timeout(self) -> None:
        session = self.start()
        self.clock.now += accounts.IDLE_TIMEOUT - 1
        self.assertIsNotNone(self.store.lookup_session(session.token, "192.0.2.5"))
        self.clock.now += accounts.IDLE_TIMEOUT - 1  # activity moved the idle clock
        self.assertIsNotNone(self.store.lookup_session(session.token, "192.0.2.5"))
        self.clock.now += accounts.IDLE_TIMEOUT + 1
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.5"))

    def test_absolute_timeout_ends_an_active_session(self) -> None:
        session = self.start()
        while self.clock.now <= 1_000_000.0 + accounts.ABSOLUTE_TIMEOUT:
            self.assertIsNotNone(self.store.lookup_session(session.token, "192.0.2.5"))
            self.clock.now += 1200
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.5"))

    def test_fixation_a_presented_token_is_ended_and_never_adopted(self) -> None:
        planted = self.start()
        fresh = self.start(replace=planted.token)
        self.assertNotEqual(planted.token, fresh.token)
        self.assertIsNone(self.store.lookup_session(planted.token, "192.0.2.5"))
        self.assertIsNotNone(self.store.lookup_session(fresh.token, "192.0.2.5"))
        # A token the client invents is not a session either.
        self.assertIsNone(self.store.lookup_session("A" * 43, "192.0.2.5"))
        self.assertIsNone(self.store.lookup_session("../../etc/passwd", "192.0.2.5"))

    def test_csrf_token_is_per_session_and_compared(self) -> None:
        a, b = self.start(), self.start()
        self.assertNotEqual(a.csrf, b.csrf)
        session = self.store.lookup_session(a.token, "192.0.2.5")
        self.assertTrue(self.store.csrf_ok(session, a.csrf))
        self.assertFalse(self.store.csrf_ok(session, b.csrf))
        self.assertFalse(self.store.csrf_ok(session, None))
        self.assertFalse(self.store.csrf_ok(session, ""))

    def test_password_role_and_disable_changes_end_sessions(self) -> None:
        for change in (lambda: self.store.set_password("ana", "another long password"),
                       lambda: self.store.set_role("ana", "viewer"),
                       lambda: self.store.set_enabled("ana", False)):
            self.store.set_enabled("ana", True)
            session = self.store.create_session("ana", "192.0.2.5")
            change()
            self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.5"))

    def test_sign_out_ends_the_session_and_is_audited(self) -> None:
        session = self.start()
        self.store.end_session(session.token, "192.0.2.5")
        self.assertIsNone(self.store.lookup_session(session.token, "192.0.2.5"))
        self.assertIn("signout", [r["event"] for r in self.store.audit_rows()])

    def test_source_network_is_rechecked_on_every_request(self) -> None:
        self.store.create_account("dee", PASSWORD, "viewer", networks=["192.0.2.0/24"])
        session = self.store.create_session("dee", "192.0.2.4")
        self.assertIsNone(self.store.lookup_session(session.token, "198.51.100.4"))

    def test_session_count_per_account_is_bounded(self) -> None:
        tokens = []
        for _ in range(accounts.MAX_SESSIONS_PER_USER + 2):
            self.clock.now += 1
            tokens.append(self.store.create_session("ana", "192.0.2.5").token)
        alive = [t for t in tokens if self.store.lookup_session(t, "192.0.2.5")]
        self.assertEqual(len(alive), accounts.MAX_SESSIONS_PER_USER)
        self.assertNotIn(tokens[0], alive)


class Audit(Base):
    def test_sign_in_events_and_ptz_rows_are_recorded(self) -> None:
        self.sign_in("wrong password 1")
        self.sign_in()
        self.store.record("ptz", "ana", "192.0.2.5", "camera=cam01 stop")
        events = [r["event"] for r in self.store.audit_rows()]
        for expected in ("account_create", "signin_fail", "signin_ok", "ptz"):
            self.assertIn(expected, events)
        row = self.store.audit_rows(1)[0]
        self.assertEqual((row["username"], row["source"]), ("ana", "192.0.2.5"))

    def test_audit_is_bounded_and_keeps_the_newest_rows(self) -> None:
        old = accounts.MAX_AUDIT_ROWS
        accounts.MAX_AUDIT_ROWS = 10
        self.addCleanup(setattr, accounts, "MAX_AUDIT_ROWS", old)
        for index in range(40):
            self.store.record("ptz", "ana", "192.0.2.5", f"n={index}")
        rows = self.store.audit_rows(1000)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["detail"], "n=39")

    def test_no_password_reaches_the_audit_table(self) -> None:
        self.sign_in("wrong password 1")
        self.assertNotIn("wrong password", repr(self.store.audit_rows()))


class CommandLine(Base):
    def run_cli(self, *argv, stdin_text=""):
        out = io.StringIO()
        stdin = io.StringIO(stdin_text)
        stdin.isatty = lambda: False
        code = accounts.main(list(argv), stdin=stdin, stdout=out)
        return code, out.getvalue()

    def test_create_reads_the_password_from_stdin(self) -> None:
        state = self.dir / "state"
        code, out = self.run_cli("create", "--state-dir", str(state), "--username", "eli",
                                 "--role", "viewer", "--camera", "cam01", stdin_text="a long enough secret\n")
        self.assertEqual(code, 0)
        self.assertNotIn("secret", out)
        store = AccountStore(state / "accounts.sqlite3", scrypt_n=FAST)
        account = store.list_accounts()[0]
        self.assertEqual((account.username, account.cameras), ("eli", frozenset({"cam01"})))

    def test_password_file_must_be_private(self) -> None:
        pw = self.dir / "pw"
        pw.write_text("a long enough secret\n")
        pw.chmod(0o644)
        code, _ = self.run_cli("create", "--state-dir", str(self.dir / "s2"), "--username", "eli",
                               "--role", "viewer", "--password-file", str(pw))
        self.assertEqual(code, 1)
        pw.chmod(0o600)
        code, _ = self.run_cli("create", "--state-dir", str(self.dir / "s2"), "--username", "eli",
                               "--role", "viewer", "--password-file", str(pw))
        self.assertEqual(code, 0)

    def test_there_is_no_password_argument(self) -> None:
        with self.assertRaises(SystemExit):
            accounts.main(["create", "--state-dir", str(self.dir), "--username", "x", "--role", "viewer",
                           "--password", "hunter2hunter2"], stdout=io.StringIO())

    def test_duplicate_and_short_passwords_fail_cleanly(self) -> None:
        code, _ = self.run_cli("create", "--state-dir", str(self.dir), "--username", "ana",
                               "--role", "viewer", stdin_text="a long enough secret\n")
        self.assertEqual(code, 1)
        code, _ = self.run_cli("create", "--state-dir", str(self.dir), "--username", "new",
                               "--role", "viewer", stdin_text="short\n")
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
