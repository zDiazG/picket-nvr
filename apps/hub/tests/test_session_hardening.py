"""A stream's background check does not extend an idle browser session."""

from tests.conftest import make_config, running


def last_seen(accounts, token: str) -> int:
    with accounts.db.connect() as db:
        return db.execute("SELECT last_seen FROM sessions WHERE token_hash=?",
                          (accounts._hash(token),)).fetchone()[0]


def test_a_background_check_does_not_extend_an_idle_session(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        token = admin.client.cookies[config.session.cookie_name]
        start, idle = 2_000_000_000, config.session.idle_seconds
        with accounts.db.connect() as db:
            db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (start, accounts._hash(token)))
        accounts.now = lambda: start + idle - 60

        # the stream's check, asked a minute before the idle limit, leaves the timer where the browser left it
        assert accounts.load_session(token, renew=False) is not None
        assert last_seen(accounts, token) == start

        # the same check after the limit ends the session
        accounts.now = lambda: start + idle + 1
        assert accounts.load_session(token, renew=False) is None
        with accounts.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM sessions WHERE token_hash=?",
                              (accounts._hash(token),)).fetchone()[0] == 0


def test_a_renewing_read_still_extends_the_session(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, admin):
        assert admin.setup(config).status_code == 201
        accounts = app.state.hub.accounts
        token = admin.client.cookies[config.session.cookie_name]
        start, idle = 2_000_000_000, config.session.idle_seconds
        with accounts.db.connect() as db:
            db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (start, accounts._hash(token)))
        accounts.now = lambda: start + idle - 60
        assert accounts.load_session(token) is not None
        assert last_seen(accounts, token) == start + idle - 60
        accounts.now = lambda: start + idle + 1
        assert accounts.load_session(token) is not None, "a renewed session is not idle yet"
