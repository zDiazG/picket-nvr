"""The identity signing key is read from systemd's credential directory and must not be world-readable."""

import os

import pytest

from picket_hub import identity_sync

KEY = b"k" * 64


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    return tmp_path


def _write(directory, mode):
    path = directory / identity_sync.KEY_NAME
    path.write_bytes(KEY + b"\n")
    os.chmod(path, mode)
    return path


@pytest.mark.parametrize("mode", [0o400, 0o440, 0o600])
def test_key_is_accepted_when_other_users_cannot_read_it(credentials, mode):
    _write(credentials, mode)
    assert identity_sync._key() == KEY


@pytest.mark.parametrize("mode", [0o444, 0o404, 0o644])
def test_key_readable_by_other_users_is_refused(credentials, mode):
    _write(credentials, mode)
    with pytest.raises(OSError, match="readable by other users"):
        identity_sync._key()


def test_missing_credential_directory_is_refused(monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    with pytest.raises(OSError, match="not configured"):
        identity_sync._key()
