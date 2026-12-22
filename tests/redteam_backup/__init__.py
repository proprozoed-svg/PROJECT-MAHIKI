"""Red-team attacks on backup, export and restore (PR #17). Run with pytest, not unittest:

    python -m pytest tests/redteam_backup -q -rA

Each test asserts the SAFE behaviour. A failing test is a proven weakness; see
docs/review/backup_break_report.md. `python -m unittest` (CI) does not collect these.
"""


def load_tests(loader, standard_tests, pattern):
    """Keep `python -m unittest` discovery (CI) out of this folder: these attacks are meant to fail
    until each weakness is fixed, and they need pytest."""
    import unittest

    return unittest.TestSuite()
