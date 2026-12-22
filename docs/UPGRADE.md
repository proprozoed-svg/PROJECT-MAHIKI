# Upgrade notes

## Credit ledger head (PR #16)

Ledgers written before the signed head existed have entries and no `credit.head.json`. The money check
now fails for them ("ledger has entries but no signed head"), and spending stays frozen until the owner
signs the head.

Run this once per affected user, on the server, as the owner:

```
python -m mahiki credit verify --user NAME          # shows the problem
python -m mahiki credit adopt-head --user NAME      # signs the head; refused if the chain is broken
python -m mahiki credit verify --user NAME          # must say OK
python -m mahiki credit unfreeze --user NAME        # only if it was frozen
```

Rules this command follows:

- It signs only when no head file exists. If a head exists, it refuses, because a consistent chain after a
  deleted newest entry would otherwise be signed as genuine.
- It signs only when the chain itself verifies. An edit with a rebuilt chain is not blessed.
- It creates the server key (`credit.key`, mode 0600, in the OS config folder) on first use. Back that file
  up with the server. Losing it means every ledger needs `adopt-head` again, after a check.

## Log records

The first start after this upgrade records every signed log in `log-heads` in the key folder. From then on, do not put
an old data folder back by hand: use `python -m mahiki restore`. The server's account must be able to write that folder.

## Audit key and credit key

Two separate server keys, both in the OS config folder:

- `audit.key` signs the audit log's head (`MAHIKI_AUDIT_KEY` overrides).
- `credit.key` signs the credit ledger's head (`MAHIKI_CREDIT_KEY` overrides).

Keep them separate, so one leaked key does not open both logs.
