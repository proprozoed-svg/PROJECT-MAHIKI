"""Test helper: the server signing key for backup tests.

Backup tests use one fixed key so they do not write key files. Each module calls
use_test_key() from its setUpModule and stop_test_key() from tearDownModule.
test_backup_key.py uses the real key file instead.
"""

from unittest import mock

import mahiki.backup as B

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
_patcher = None


def use_test_key(key: bytes = KEY) -> None:
    global _patcher
    _patcher = mock.patch.object(B, "load_key", lambda home=None, create=False: key)
    _patcher.start()


def stop_test_key() -> None:
    global _patcher
    if _patcher is not None:
        _patcher.stop()
        _patcher = None


def signed(manifest: dict) -> bytes:
    """Sign a hand-made manifest with the test key, so a test reaches the check it is about."""
    import json

    manifest = dict(manifest)
    manifest["mac"] = B._mac(KEY, manifest)
    return json.dumps(manifest).encode()


def key_env(folder) -> dict:
    """Write the test key to a file in `folder` and return the env that points the CLI at it."""
    from pathlib import Path

    path = Path(folder) / B.KEY_NAME
    path.write_bytes(KEY)
    return {"MAHIKI_BACKUP_KEY": str(path)}
