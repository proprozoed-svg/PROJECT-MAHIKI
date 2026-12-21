# Merge order for the MAHIKI PR stack

Written from test merges in a scratch clone on the heads listed below. Nothing was merged or pushed to any PR except this file. Heads move, so re-check each one before you merge it.

## Heads checked

| PR | Branch | Base | Head |
|---|---|---|---|
| #7 | `claude/web-ui` | `claude/gap-fixes` | `af6ca664` |
| #11 | `claude/desktop-ui` | `claude/web-ui` | `00db64f0` |
| #12 | `claude/backend-users` | `claude/web-ui` | `e2571c0a` |
| #13 | `claude/backend-init` | `claude/backend-users` | `95e8ba05` |
| #14 | `claude/backend-users-tasks` | `claude/backend-users` | `01184b53` |
| #15 | `claude/tasks-screen` | `claude/desktop-ui` | `6312c7e8` |
| #16 | `claude/project-thread-ehthjd` | `claude/backend-users-tasks` | `a93ea493` (built on an older #14) |
| #17 | `claude/backup-export-task-queue` | `claude/backend-users-tasks` | this branch (built on an older #14) |

PRs #8, #9 and #10 (eval set and packaging) are not in the backend stack. They are not covered here.

## Diagram

```
claude/gap-fixes (base)
└── claude/web-ui            PR #7   (old web UI; see decision below)
    ├── claude/desktop-ui    PR #11  desktop app
    │   └── claude/tasks-screen          PR #15
    └── claude/backend-users PR #12  local API server, named users
        ├── claude/backend-init          PR #13  first run, users, disable/delete (sibling of #14)
        └── claude/backend-users-tasks   PR #14  kill switch, tasks, templates
            ├── claude/project-thread-ehthjd PR #16  egress, skills, audit
            └── claude/backup-export-task-queue PR #17  export, backup, restore
```

PR #13 and PR #14 both change the same core files, so they cannot both be merged as they are. PR #13 is a sibling of #14, not a parent.

## Recommended merge order

| Step | Merge | Clean at this head? | What conflicts, and the fix | Carried by |
|---|---|---|---|---|
| 1 | `claude/web-ui` (#7) into `claude/gap-fixes` | Yes (124 tests pass) | None | #7 |
| 2 | `claude/backend-users` (#12) | Yes (266 tests pass) | None | #12 |
| 3 | `claude/backend-users-tasks` (#14) | Yes (368 pass, 1 skipped) | None | #14 |
| 4 | `claude/backup-export-task-queue` (#17) | No: `mahiki/__main__.py`, usage docstring | Merge #14's head into #17 and keep both usage blocks. Tested in a scratch clone: 440 tests pass, 1 skipped | #17 |
| 5 | `claude/project-thread-ehthjd` (#16) | No: `mahiki/__main__.py`, `background.py`, `core.py` | Merge #14's head into #16 and resolve those three files. Not tested | #16 |
| 6 | `claude/desktop-ui` (#11) | Not tested after #14. Against #14's head the only conflict is `mahiki/__main__.py` | Merge #14's head into #11 and resolve the CLI file. Not tested | #11 |
| 7 | `claude/tasks-screen` (#15) | Not tested. Against #14's head the only conflict is `mahiki/__main__.py` | Merge #14's head into #15 after #11 | #15 |
| 8 | `claude/backend-init` (#13) | No. Eight files conflict against #14's head: `README.md`, `docs/API.md`, `mahiki/__main__.py`, `mahiki/api.py`, `mahiki/service.py`, `mahiki/users.py`, `mahiki/workspace.py`, `tests/test_second_review.py` | Largest fix. Merge #14's head into #13 and resolve all eight. Not tested. Option: rebase #13's own commits onto #14 instead | #13 |

Step 4 is the only merge verified end to end. The others were probed for conflicts (a merge test with no resolution) and only step 4 was then resolved and tested.

## Test after each step

From the repository root:

```
python3 -m unittest
```

Expect `OK`, with one test skipped when the optional `cryptography` package is missing. Then check the doc that lists commands:

```
python3 -m unittest tests.test_operations_doc
```

## Decisions for the owner

1. **PR #7 (old web UI).** PR #12 and every PR after it contain PR #7's commits, because #12 was built on `claude/web-ui`. You cannot merge the backend stack without #7 unless #12 is rebased onto `claude/gap-fixes`. Your earlier rule says no web UI, so either rebase #12 first, or merge #7 and remove the web UI in a later PR.
2. **PR #13 (sibling of #14).** It is the largest conflict. The simplest path is to merge #13 last, with its own resolution. Or ask its author to rebase it onto #14.

## Before each merge

- Re-check the head of every branch you are about to merge. #14 moved twice while this was written, which is why #16, #17, #13 and the desktop PRs are behind it.
- Merge the newest base into the branch you are about to merge, then run the test command.
- Do not force-push a PR branch. Add the fix as a merge commit on that PR's own branch.

## Flaky test seen once

One run of the suite on the scratch clone failed once with a single failure and then passed on two reruns (440 tests, 1 skipped). The failing test name was not captured. Treat this as a timing-sensitive test until it is identified.
