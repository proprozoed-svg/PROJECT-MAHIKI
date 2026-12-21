"""Test helper: most approval tests check the approval logic, not the second factor, so they import this to
let Users.check_key say yes. The key check is switched back on, with ENFORCE, in tests/test_attack_plan.py,
which proves a token alone cannot approve a tier-3 action."""
from mahiki.users import Users

ENFORCE = {"on": False}
_real_check_key = Users.check_key


def _check_key(self, user_id, key):
    if ENFORCE["on"]:
        return _real_check_key(self, user_id, key)
    return True


Users.check_key = _check_key
