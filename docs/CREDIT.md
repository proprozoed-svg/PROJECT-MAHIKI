# Prepaid credit

A balance per user, in INR paise, that a spend can draw on. The owner sets it up with the command line. The
money rules are in `mahiki/credit.py`, the adapters in `mahiki/payments.py`.

## Status: what is built and what is not

| Part | Status |
|---|---|
| Ledger (append-only, hash-chained) | Built, tested |
| Payment state machine, idempotency keys, holds | Built, tested |
| Crash at every state, double submit, timeout then late success, refund that never arrives, COD cancelled | Tested |
| 10,000 random operations with crashes, invariant held throughout | Tested (`tests/test_credit.py`) |
| Invariant check at start, in `report` and in `doctor`; freeze on mismatch | Built, tested |
| Owner command line, read-only `GET /api/v1/credit`, audit summary line | Built, tested |
| Fake gateway (tests only) | Built |
| UPI, cards, netbanking, wallets (Razorpay, Cashfree or a bank) | **NOT built.** `UnverifiedGateway` refuses every call. |
| Cash on delivery | Built as an owner-confirmed order. Delivery is confirmed by hand. |
| Manual "I paid" top-up | Built. The owner confirms it. |
| Low-balance alert | **NOT built.** There is no notifier in Mahiki yet. The low flag shows in `balance` and the API. |
| Daily report on a schedule | **NOT built.** Run `python -m mahiki credit report --user NAME` (or `doctor`) each day. |

## What needs real accounts and KYC (not done, not verified)

Nothing here has been tested against a real payment provider. Before any real money moves, the following are
needed, and each one must be verified with a real account:

1. A merchant account with a gateway such as Razorpay or Cashfree (UPI collect or intent, cards and netbanking
   through the gateway's hosted checkout, wallets). Mahiki must never see a card number.
2. KYC for the account holder, the business and the bank account, as the gateway requires.
3. Webhook or status-API access so reconciliation can read real payment outcomes. Until then, every online
   payment stays submitted, and `reconcile` marks it stuck after the 24-hour window.
4. A signed, verified adapter that returns only the vocabulary in `payments.py` (`succeeded`, `failed`,
   `pending`, `unknown`), with idempotent submits keyed by the idem key.
5. Tax and money-handling rules for the country and for each payment type. Mahiki does not compute tax.
6. A decision on where the money sits: if Mahiki holds the owner's money, that is a regulated activity in most
   places. This build records only the owner's own money and the gateway's outcomes.

## Money rules (why no money is lost)

- **No debit before confirmation.** A spend places a hold first. The balance is debited only when the payment
  is confirmed, at its actual cost. A difference between the hold and the cost returns at once.
- **Every release is in full.** A failed, cancelled, expired or refunded payment returns its hold to the balance.
  A cancelled cash-on-delivery order returns its hold.
- **Holds are the only thing that expires.** The balance never expires. A hold not submitted within 15 minutes
  is released in full. A submitted payment is never released by a guess: if the gateway gives no clear answer
  after 24 hours, it is stuck and the owner decides.
- **Top-ups are written before they are applied.** A top-up is a payment intent first, then it is applied in the
  same transaction that marks it confirmed. A crash after the write is finished by `reconcile` after restart.
  A failed write raises an error that says "NOT recorded". It never reports success.
- **Exactly once.** Every payment has an idempotency key (8 to 64 letters, digits, `-` or `_`). A retry with the
  same key returns the same payment. A different payment with the same key is refused. Confirming twice applies once.
- **Refunds.** A refund is recorded first, then sent. The balance is credited only when the gateway confirms it.
  A refund that has not arrived after 3 days is stuck, and it is not counted as money.
- **Invariant.** Top-ups minus confirmed spends plus confirmed refunds must equal available balance plus active
  holds. Checked at start (when a user's workspace opens), in `report`, and in `doctor`. On a mismatch the
  server writes `credit_frozen.json`, refuses new spends and prints the problems. The owner clears it with
  `credit unfreeze`, which runs the check again first.
- The ledger head is signed with a server key kept in the OS config folder (`MAHIKI_CREDIT_KEY` overrides).
  Deleting the newest entry, or editing one and rebuilding the chain, does not match the signed head, so the
  money check fails and spending freezes. Anyone with the database file but without the key cannot re-sign it.
- **Alerts.** There is no notifier yet. A freeze shows in `balance`, `report`, `doctor` (exit code 1) and the audit summary.

## States

- `created`: a top-up intent, not yet sent. Failed if not sent within 15 minutes.
- `held`: a spend with its money set aside. Expires in full after 15 minutes if not submitted.
- `submitted`: sent to the gateway, or waiting for the owner (cash on delivery, manual). Stuck after 24 hours without a clear answer.
- `confirmed`: final. A top-up has been added to the balance, or a spend has been debited at its actual cost.
- `refunded`: a confirmed spend whose refund the gateway confirmed, or a cash refund the owner recorded.
- `failed` and `expired`: no money moved. Any hold is returned in full.

Allowed moves: created to submitted or failed; held to submitted, failed or expired; submitted to confirmed or
failed; confirmed to refunded. Any other move is refused.

## Daily job and low-balance alert

- **Daily report.** The server's idle loop runs the daily job once per UTC day for every user: reconcile, write
  `reports/<day>.txt`, run the money check. A marker file in `users/_daily/` stops a second run that day. It is not
  on the task queue, which has no recurring schedule yet.
- **Low-balance alert.** `Credit(..., on_low=...)` takes a callable with the notifier's shape
  `(owner, dedupe, kind, text, urgent)`, called with kind `credit_low` once a day while the balance is under the
  owner's `low_balance` rule. It is `None` (no message) until the server wires it to the notifier. A failed
  alert prints `low-balance alert NOT sent` to stderr; it never undoes the money movement.

## Owner commands

```
python -m mahiki credit add --user NAME --amount 500 --note "gift card"      # money set aside outside Mahiki
python -m mahiki credit fund --user NAME --method upi --amount 500 --idem KEY123456
python -m mahiki credit rules --user NAME --order-cap 80 --daily-cap 500 --auto-approve 5 --low-balance 100
python -m mahiki credit balance --user NAME
python -m mahiki credit history --user NAME
python -m mahiki credit reconcile --user NAME     # check every open payment with its source
python -m mahiki credit stuck --user NAME
python -m mahiki credit confirm --user NAME --id ID [--cost 30]   # cash on delivery delivered, or manual top-up received
python -m mahiki credit cancel --user NAME --id ID                # cash on delivery or manual, before confirmation
python -m mahiki credit fail --user NAME --id ID --reason "checked: no payment"
python -m mahiki credit refund --user NAME --id ID                # gateway spend
python -m mahiki credit refund-manual --user NAME --id ID         # cash on delivery, returned by hand
python -m mahiki credit report --user NAME
python -m mahiki credit verify --user NAME
python -m mahiki credit unfreeze --user NAME
python -m mahiki credit adopt-head --user NAME                    # upgrade only: sign a ledger with no head yet (see docs/UPGRADE.md)
python -m mahiki doctor                                           # every user, read only; exit 1 if any money check fails
```

Amounts are rupees with at most two decimals. Money is stored in paise.

## API

`GET /api/v1/credit` (signed-in user only, read-only): balance, holds, rules, low flag, frozen flag, invariant
result, stuck count, recent ledger entries and payments. There is no route that changes money.

## Tool: payment.intent (tier 3)

Arguments: `amount_paise`, `merchant` (1 to 40 plain characters), `idem_key` (required), optional `note`.
It needs the phone tap unless the amount is under the owner's `auto_approve` rule. Caps and balance are checked
either way. Without an idem key the tool refuses, so a retried call never pays twice.

## Reading of "all types of payment"

This build reads the request as: adding money to the balance can come through UPI, cards, netbanking, wallets,
manual entries, or cash on delivery. Spending from the balance goes through the gateway, or is a cash-on-delivery
order. None of the online types can complete until a real gateway is built and verified (see above).
