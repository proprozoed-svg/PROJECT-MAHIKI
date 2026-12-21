"""The queue and desktop red-team attacks (tests/redteam_queue) as regression tests.

Attacks that the code now stops must pass. The ones still open are marked expectedFailure, so CI stays
green and the open list is visible. Each open attack is listed in docs/KNOWN_WEAKNESSES.md.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent / "redteam_queue"
sys.path.insert(0, str(HERE))

import common  # noqa: E402
import atk_a_b_grants_scope  # noqa: E402,F401
import atk_c_subprocess  # noqa: E402,F401
import atk_d_toctou  # noqa: E402,F401
import atk_e_lease  # noqa: E402,F401
import atk_f_kill  # noqa: E402,F401
import atk_g_k_rest  # noqa: E402,F401

# Still open after the fix round: 25 (a backend call that hangs by itself), 24 and 55 (lease timing, low),
# 47 (chat approvals are not bound to a task, low).
KNOWN_OPEN = {"24", "25", "47", "55"}


def _make(attack):
    def test(self):
        import tests.keycheck_bypass as bypass  # the second factor is enforced for attacks, as in production
        bypass.ENFORCE["on"] = True
        try:
            ok, detail = attack["fn"]()
        finally:
            bypass.ENFORCE["on"] = False
        self.assertTrue(ok, f"#{attack['num']} {attack['title']}: {detail}")
    if attack["num"] in KNOWN_OPEN:
        test = unittest.expectedFailure(test)
    return test


class RedTeamRegressions(unittest.TestCase):
    pass


for _a in common.ATTACKS:
    setattr(RedTeamRegressions, f"test_attack_{int(_a['num']):02d}", _make(_a))


if __name__ == "__main__":
    unittest.main()
