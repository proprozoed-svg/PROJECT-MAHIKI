import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_RESULTS = []


def attack(aid, severity, title, fix):
    """Tag a test with its attack id, severity if it FAILS, title and smallest fix."""
    return pytest.mark.attack(aid=aid, severity=severity, title=title, fix=fix)


def pytest_configure(config):
    config.addinivalue_line("markers", "attack(aid, severity, title, fix): red-team attack metadata")


@pytest.fixture
def proof(request):
    notes = []
    request.node._rt_proof = notes
    return notes.append


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    m = item.get_closest_marker("attack")
    if m is None:
        return
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        notes = getattr(item, "_rt_proof", [])
        if rep.outcome == "passed":
            status, detail = "PASS", "; ".join(notes)
        elif rep.skipped:
            status = "NOT RUN"
            detail = str(rep.longrepr[2]) if isinstance(rep.longrepr, tuple) else str(rep.longrepr)
        else:
            status = "FAIL"
            msg = getattr(call.excinfo, "value", None)
            detail = str(msg).split("\nassert")[0].strip() if msg else str(rep.longrepr)[-400:]
            if notes:
                detail = "; ".join(notes) + "; " + detail
        _RESULTS.append({**m.kwargs, "test": item.nodeid, "status": status,
                         "proof": " ".join(detail.split())[:600]})


def pytest_sessionfinish(session, exitstatus):
    out = os.environ.get("RT_RESULTS")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(_RESULTS, f, indent=1)
