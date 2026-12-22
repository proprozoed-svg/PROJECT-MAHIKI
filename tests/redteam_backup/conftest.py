"""Collect each attack's outcome and PROOF lines into RT_RESULTS (JSON) for the report."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
_RESULTS: dict[str, dict] = {}


@pytest.fixture
def tmp(tmp_path):
    return tmp_path


@pytest.fixture(autouse=True)
def _server_key_outside_data(tmp_path, monkeypatch):
    # The signing key lives in the OS config folder; tests point it at their own folder.
    monkeypatch.setenv("MAHIKI_BACKUP_KEY", str(tmp_path / "cfg" / "backup.key"))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        out = rep.capstdout or ""
        proofs = [l[7:] for l in out.splitlines() if l.startswith("PROOF: ")]
        msg = ""
        if rep.failed:
            crash = getattr(rep.longrepr, "reprcrash", None)
            msg = crash.message if crash else str(rep.longrepr)[-400:]
        if rep.skipped:
            msg = rep.longrepr[2] if isinstance(rep.longrepr, tuple) else str(rep.longrepr)
        _RESULTS[item.nodeid] = {"outcome": rep.outcome, "proof": proofs, "message": msg.strip()}


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("RT_RESULTS")
    if path:
        Path(path).write_text(json.dumps(_RESULTS, indent=1))
