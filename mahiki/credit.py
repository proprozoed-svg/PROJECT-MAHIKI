"""Prepaid credit for one user. Money is integer paise (INR). Mahiki never sees card or bank details.

Money rules (the point of this module: no money is lost):
- The ledger is append-only and hash-chained. Its entries move money: topup (+), debit (-, a spend
  confirmed at its actual cost), refund (+, a confirmed refund), event (0, a state change for the record).
- "balance" shown to the owner is available = ledger total minus active holds. Holds never debit the ledger.
- A spend places a hold first. The hold is released in full when the payment fails, is cancelled, or times
  out, and the difference is released when the real cost is lower than the hold. Only a confirmed payment
  debits the ledger.
- A top-up is written as a payment intent before any gateway call, and applied exactly once, in the same
  transaction that marks it confirmed. A restart finds the intent and finishes it.
- Every state change is a compare-and-set inside BEGIN IMMEDIATE, so a retry or a duplicate never applies twice.
- Balance never expires. Only holds expire, and an expired hold returns to the balance in full.
- The invariant (top-ups - confirmed spends + confirmed refunds == available + active holds) is checked at
  start, in the daily report and in doctor. A mismatch freezes spending until the owner clears it.

Payment kinds:
- spend: pay a merchant from the balance through the gateway ("gateway"), or cash on delivery ("cod").
  COD is an order held against the balance until the owner confirms delivery (debit) or cancels (release).
- fund: add to the balance through upi, card, netbanking or wallet (gateway), or manual (the owner confirms
  money set aside outside Mahiki).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from . import logregister
from .dbcheck import refuse_planted
from .payments import GatewayTimeout, RailError, UnverifiedGateway, ONLINE_METHODS
from .serverkey import load_key

CURRENCY = "INR"
DB_FILE = "credit.db"
RULES_FILE = "credit.json"
FREEZE_FILE = "credit_frozen.json"
HEAD_FILE = "credit.head.json"  # the last ledger row (seq, digest), signed with the server's credit key
KEY_NAME = "credit.key"
KEY_ENV = "MAHIKI_CREDIT_KEY"
LAG = "lag"  # a crash after a commit and before its head was written: the head is re-signed, not refused
REPORT_DIR = "reports"
HOLD_TTL_S = 900  # a hold not submitted within 15 minutes is released in full
SUBMIT_WINDOW_S = 86400  # a submitted payment is checked by reconciliation for a day, then it is stuck
REFUND_WINDOW_S = 3 * 86400
MAX_AMOUNT_PAISE = 10_000_000_00  # Rs 1 crore per payment: a sanity limit, not a rule
MAX_NOTE = 80
MERCHANT_RE = re.compile(r"^[A-Za-z0-9 .,&'()/-]{1,40}$")
IDEM_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
RUPEES_RE = re.compile(r"^[0-9]{1,9}(\.[0-9]{1,2})?$")  # plain digits only: no sign, no exponent, no NaN
GENESIS = "0" * 64
OFFLINE = ("cod", "manual")
SPEND_METHODS = ("gateway", "cod")
FUND_METHODS = (*ONLINE_METHODS, "manual")
ACTIVE = ("held", "submitted")
TERMINAL = ("failed", "expired", "refunded")
# Allowed state changes. Anything else is a bug, and it raises instead of applying.
ALLOWED = {
    "created": {"submitted", "failed"},
    "held": {"submitted", "failed", "expired"},
    "submitted": {"confirmed", "failed"},
    "confirmed": {"refunded"},
}
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ledger (
        seq INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, amount INTEGER NOT NULL,
        ref TEXT NOT NULL, note TEXT NOT NULL, prev TEXT NOT NULL, digest TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS payments (
        id TEXT PRIMARY KEY, idem TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, method TEXT NOT NULL,
        amount INTEGER NOT NULL, merchant TEXT NOT NULL, state TEXT NOT NULL, gateway_ref TEXT NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL, deadline REAL NOT NULL, day TEXT NOT NULL,
        cost INTEGER NOT NULL, refund_state TEXT NOT NULL, refund_idem TEXT NOT NULL,
        refund_deadline REAL NOT NULL, reason TEXT NOT NULL, note TEXT NOT NULL)""",
]


def last_entry(db: str | Path) -> tuple[str, int]:
    """(digest, seq) of the newest ledger row, read only. (GENESIS, 0) for an empty ledger."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute("SELECT digest, seq FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return (row[0], row[1]) if row else (GENESIS, 0)


class CreditError(ValueError):
    """A refused or invalid credit action. The message is safe to show."""


class CrashInjected(RuntimeError):
    """Raised by a test hook to simulate the process dying at a named point."""


@dataclass(frozen=True)
class Rules:
    order_cap: int = 0  # paise per spend
    daily_cap: int = 0  # paise set aside for spends per UTC day
    auto_approve: int = 0  # paise a spend may cost without the phone tap
    low_balance: int = 0  # paise; below this the balance is flagged low

    def as_dict(self) -> dict[str, int]:
        return {"order_cap": self.order_cap, "daily_cap": self.daily_cap,
                "auto_approve": self.auto_approve, "low_balance": self.low_balance}


def load_rules(folder: str | Path) -> Rules:
    """Owner rules. Missing, unreadable or invalid means all zero, so nothing can be spent (fail closed)."""
    try:
        data = json.loads((Path(folder) / RULES_FILE).read_text(encoding="utf-8"))
        values = {k: data[k] for k in ("order_cap", "daily_cap", "auto_approve", "low_balance")}
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values.values()):
            return Rules()
        return Rules(**values)
    except (OSError, ValueError, KeyError, TypeError):
        return Rules()


def save_rules(folder: str | Path, rules: Rules) -> None:
    _atomic_write(Path(folder) / RULES_FILE, json.dumps(rules.as_dict(), indent=2))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    with open(tmp, "rb+") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def paise_from_rupees(text: str) -> int:
    """'500' -> 50000, '12.5' -> 1250. Up to two decimals. Never a float."""
    if not isinstance(text, str) or not RUPEES_RE.match(text.strip()):
        raise CreditError("amount must be rupees, like 500 or 12.50")
    value = Decimal(text.strip())
    if value <= 0:
        raise CreditError("amount must be positive")
    return int(value * 100)


def rupees(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    p = abs(int(paise))
    return f"{sign}Rs {p // 100:,}.{p % 100:02d}"


def _day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def _head_mac(key: bytes, seq: int, digest: str) -> str:
    return hmac.new(key, f"{seq}:{digest}".encode("utf-8"), hashlib.sha256).hexdigest()


def _digest(prev: str, seq: int, ts: float, kind: str, amount: int, ref: str, note: str) -> str:
    body = json.dumps({"seq": seq, "ts": ts, "kind": kind, "amount": amount, "ref": ref, "note": note},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + "|" + body).encode("utf-8")).hexdigest()


class Credit:
    def __init__(self, folder: str | Path, gateway: Any = None, clock: Callable[[], float] = time.time,
                 synchronous: str = "FULL", on_low: Callable[..., Any] | None = None) -> None:
        self.folder = Path(folder)
        # Low-balance alert. Same shape as the notifier's enqueue(owner, dedupe, kind, text, urgent).
        # None means no alert is sent. Wire it to the notifier with one line in the server.
        self.on_low = on_low
        self.hook_errors: list[str] = []
        self.folder.mkdir(parents=True, exist_ok=True)
        # No real gateway is built. Without one passed in, every online payment is refused, its hold is
        # returned, and nothing is ever confirmed by accident. Tests pass a FakeGateway explicitly.
        self.gateway = gateway if gateway is not None else UnverifiedGateway("payment gateway")
        self.clock = clock
        self.synchronous = synchronous  # FULL in the server. Tests may use OFF for speed.
        self.faults: Callable[[str], None] | None = None  # test hook: may raise CrashInjected at a named point
        with self._tx(check_head=False) as conn:  # the schema comes first; the head check runs on every later step
            for stmt in SCHEMA:
                conn.execute(stmt)

    # -- plumbing --------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.folder / DB_FILE, timeout=30, isolation_level=None)
        refuse_planted(conn, DB_FILE)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA synchronous={self.synchronous}")
        return conn

    class _Tx:
        def __init__(self, outer: "Credit", check_head: bool = True) -> None:
            self.outer = outer
            self.check_head = check_head
            self.conn: sqlite3.Connection | None = None

        def __enter__(self) -> sqlite3.Connection:
            self.conn = self.outer._connect()
            try:
                self.conn.execute("BEGIN IMMEDIATE")  # one writer at a time, across threads and processes
                if self.check_head:
                    problem = self.outer._head_problem(self.conn)
                    if problem == LAG:
                        self.outer._sign_head(self.conn)  # committed rows the head missed: sign them, then go on
                    elif problem:
                        self.conn.execute("ROLLBACK")
                        raise CreditError(problem)  # refuse to write into a ledger that does not match its head
            except BaseException:
                self.conn.close()
                raise
            return self.conn

        def __exit__(self, exc_type, exc, tb) -> None:
            try:
                if exc_type is None and self.check_head:
                    # Sign the head while the write lock is still held, so no other writer can see the new rows
                    # without their head. If the commit then fails, the head is signed again from what committed.
                    self.outer._sign_head(self.conn)
                    try:
                        self.conn.execute("COMMIT")
                    except BaseException:
                        if self.conn.in_transaction:
                            self.conn.execute("ROLLBACK")
                        self.outer._sign_head(self.conn)
                        raise
                    self.outer._record(self.conn)
                else:
                    # A read-only check (audit) never signs: that would make a tampered ledger look intact.
                    self.conn.execute("COMMIT" if exc_type is None else "ROLLBACK")
            finally:
                self.conn.close()

    def _head_problem(self, conn: sqlite3.Connection) -> str | None:
        """None when the ledger matches its signed head, LAG when only the newest commit lacks its head, or the
        reason it does not match. Deleting the newest row, or rebuilding the chain after an edit, is caught here."""
        last = conn.execute("SELECT seq, digest, prev FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        head_file = self.folder / HEAD_FILE
        def digest_at(seq: int) -> str | None:
            row = conn.execute("SELECT digest FROM ledger WHERE seq = ?", (seq,)).fetchone()
            return row["digest"] if row else None

        wrong = logregister.problem(self.folder / DB_FILE, *((last["seq"], last["digest"]) if last else (0, GENESIS)),
                                    digest_at)
        if wrong:
            return f"ledger does not match its signed head or its record in the key folder: {wrong}"
        if not head_file.exists():
            return None if last is None else "ledger has entries but no signed head (credit.head.json is missing)"
        try:
            head = json.loads(head_file.read_text(encoding="utf-8"))
            key = load_key(KEY_NAME, KEY_ENV, create=False)
            want = _head_mac(key, int(head["seq"]), str(head["digest"]))
            if not hmac.compare_digest(str(head.get("mac", "")), want):
                return "ledger head signature is wrong (the head was forged or edited)"
        except (OSError, ValueError, KeyError, TypeError):
            return "ledger head is unreadable or its signing key is missing"
        if last is None:
            return None if int(head["seq"]) == 0 else "signed head exists but the ledger is empty (entries were deleted)"
        if last["seq"] == head["seq"] and last["digest"] == head["digest"]:
            return None
        if last["seq"] == int(head["seq"]) + 1 and last["prev"] == head["digest"]:
            return LAG
        return (f"ledger does not match its signed head (head at {head['seq']}, ledger at {last['seq']}): "
                "entries were deleted or edited")

    def _sign_head(self, conn: sqlite3.Connection) -> None:
        """Write the head for the ledger as it is now. Called after a commit, or for a lagging commit."""
        last = conn.execute("SELECT seq, digest FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        seq, digest = (last["seq"], last["digest"]) if last else (0, GENESIS)
        key = load_key(KEY_NAME, KEY_ENV, create=True)
        body = json.dumps({"seq": seq, "digest": digest, "mac": _head_mac(key, seq, digest)})
        tmp = self.folder / (HEAD_FILE + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, self.folder / HEAD_FILE)

    def _record(self, conn: sqlite3.Connection) -> None:
        """Note outside the data folder where the ledger ends, after the commit. The money has moved by now, so a
        failure here is reported, not raised: the record is then a little behind, which its check allows."""
        last = conn.execute("SELECT seq, digest FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        if last is None:
            return
        try:
            logregister.record(self.folder / DB_FILE, last["seq"], last["digest"], durable=self.synchronous != "OFF")
        except OSError as exc:
            print(f"credit: the ledger's end could not be recorded ({type(exc).__name__})", file=sys.stderr)

    def adopt_head(self) -> dict[str, Any]:
        """Owner command, for a ledger created before heads existed (the upgrade). Refused when a head already
        exists: a consistent chain after a deleted newest row would otherwise be re-signed as if it were genuine."""
        if (self.folder / HEAD_FILE).exists():
            raise CreditError("a signed head already exists; nothing signed (adopting would bless any deletion "
                              "or edit already made)")
        ok, _ = self.verify()
        if not ok:
            raise CreditError("the ledger chain is broken; nothing signed")
        logregister.forget(self.folder / DB_FILE)  # the owner accepts the ledger as it is now
        with self._tx(check_head=False) as conn:
            self._sign_head(conn)
        with self._tx() as conn:  # commits nothing; records where the ledger ends
            pass
        return {"signed": True}

    def _tx(self, check_head: bool = True) -> "Credit._Tx":
        return Credit._Tx(self, check_head)

    def _hit(self, point: str) -> None:
        if self.faults is not None:
            self.faults(point)

    def _now(self) -> float:
        return round(self.clock(), 3)

    def _append(self, conn: sqlite3.Connection, kind: str, amount: int, ref: str, note: str) -> None:
        last = conn.execute("SELECT seq, digest FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        seq = (last["seq"] if last else 0) + 1
        prev = last["digest"] if last else GENESIS
        ts = self._now()
        note = note[:MAX_NOTE]
        digest = _digest(prev, seq, ts, kind, amount, ref, note)
        conn.execute("INSERT INTO ledger (seq, ts, kind, amount, ref, note, prev, digest) VALUES (?,?,?,?,?,?,?,?)",
                     (seq, ts, kind, amount, ref, note, prev, digest))

    def _ledger_total(self, conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM ledger").fetchone()[0])

    def _active_holds(self, conn: sqlite3.Connection) -> int:
        return int(conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE kind='spend' AND state IN ('held','submitted')"
        ).fetchone()[0])

    def _row(self, conn: sqlite3.Connection, pid: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()

    def _move(self, conn: sqlite3.Connection, pid: str, frm: tuple[str, ...], to: str, reason: str,
              **cols: Any) -> bool:
        """Compare-and-set one state change, with its event. Returns False when the state is not one of frm."""
        row = self._row(conn, pid)
        if row is None:
            raise CreditError("no such payment")
        if row["state"] not in frm:
            return False
        if to not in ALLOWED.get(row["state"], ()):
            raise CreditError(f"illegal change {row['state']} -> {to}")
        sets = {"state": to, "updated": self._now(), "reason": reason[:MAX_NOTE], **cols}
        clause = ", ".join(f"{k}=?" for k in sets)
        conn.execute(f"UPDATE payments SET {clause} WHERE id=? AND state=?", (*sets.values(), pid, row["state"]))
        self._append(conn, "event", 0, pid, f"{row['state']}->{to}: {reason}")
        return True

    def _public(self, row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "kind": row["kind"], "method": row["method"], "amount": row["amount"],
                "merchant": row["merchant"], "state": row["state"], "cost": row["cost"],
                "refund_state": row["refund_state"], "reason": row["reason"], "deadline": row["deadline"]}

    def _check_not_frozen(self) -> None:
        if (self.folder / FREEZE_FILE).exists():
            raise CreditError("spending is frozen: the balance check failed. The owner must review it first")

    # -- owner: top-ups and rules ---------------------------------------------

    def topup(self, amount: int, note: str = "") -> dict[str, Any]:
        """Owner command line only. Money the owner set aside outside Mahiki. Written in one transaction.
        If the write fails, the error is raised. It is never reported as recorded."""
        if not isinstance(amount, int) or isinstance(amount, bool) or not 0 < amount <= MAX_AMOUNT_PAISE:
            raise CreditError("top-up must be a positive amount, at most Rs 1 crore")
        try:
            with self._tx() as conn:
                self._append(conn, "topup", amount, f"owner-{uuid.uuid4().hex[:12]}", note or "owner top-up")
        except sqlite3.Error as exc:
            raise CreditError(f"top-up NOT recorded ({type(exc).__name__}). Nothing was added. Try again.") from None
        self._maybe_low()
        return {"amount": amount, "balance": self.balance()}

    # -- payments -----------------------------------------------------------------

    def create(self, kind: str, method: str, amount: int, merchant: str, idem: str, note: str = "") -> dict[str, Any]:
        """Start one payment. The idem key makes a retry return the same payment, never a second one.
        A spend places its hold here, before anything is paid."""
        if kind not in ("spend", "fund"):
            raise CreditError("kind must be spend or fund")
        if method not in (SPEND_METHODS if kind == "spend" else FUND_METHODS):
            raise CreditError(f"{method} is not a {kind} method")
        if not isinstance(amount, int) or isinstance(amount, bool) or not 0 < amount <= MAX_AMOUNT_PAISE:
            raise CreditError("amount must be a positive number of paise")
        if kind == "spend" and (not isinstance(merchant, str) or not MERCHANT_RE.match(merchant)):
            raise CreditError("merchant must be 1 to 40 plain characters")
        if not isinstance(idem, str) or not IDEM_RE.match(idem):
            raise CreditError("idempotency key must be 8 to 64 letters, digits, - or _")
        merchant = merchant if isinstance(merchant, str) and merchant else kind
        self._check_not_frozen()
        now = self._now()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM payments WHERE idem=?", (idem,)).fetchone()
            if row is not None:
                if (row["kind"], row["method"], row["amount"], row["merchant"]) != (kind, method, amount, merchant):
                    raise CreditError("this key was already used for a different payment")
                return self._public(row)
            if kind == "spend":
                rules = load_rules(self.folder)
                if rules.order_cap <= 0 or rules.daily_cap <= 0:
                    raise CreditError("no spending rules are set for this user (the owner sets them)")
                if amount > rules.order_cap:
                    raise CreditError(f"over the per-order cap of {rupees(rules.order_cap)}")
                today = _day(now)
                spent_today = int(conn.execute(
                    "SELECT COALESCE(SUM(amount),0) FROM payments WHERE kind='spend' AND day=? "
                    "AND state IN ('held','submitted','confirmed')", (today,)).fetchone()[0])
                if spent_today + amount > rules.daily_cap:
                    raise CreditError(f"over the daily cap of {rupees(rules.daily_cap)} for today")
                available = self._ledger_total(conn) - self._active_holds(conn)
                if amount > available:
                    raise CreditError(f"over the available balance: {rupees(available)}")
                state, deadline = "held", now + HOLD_TTL_S
            else:
                state, deadline = "created", now + HOLD_TTL_S
            pid = uuid.uuid4().hex[:16]
            conn.execute(
                "INSERT INTO payments (id, idem, kind, method, amount, merchant, state, gateway_ref, created, "
                "updated, deadline, day, cost, refund_state, refund_idem, refund_deadline, reason, note) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, idem, kind, method, amount, merchant, state, "", now, now, deadline, _day(now), 0, "", "", 0,
                 "", note[:MAX_NOTE]))
            self._append(conn, "event", 0, pid, f"created {kind} {method}; hold placed" if kind == "spend"
                         else f"created {kind} {method}")
            out = self._public(self._row(conn, pid))
        self._hit("create:committed")
        return out

    def submit(self, pid: str) -> dict[str, Any]:
        """Send a payment to the gateway (or record it for the owner). Safe to call twice: the second call does nothing."""
        self._check_not_frozen()
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            if row["state"] in ("submitted", "confirmed", "refunded", "failed", "expired"):
                return self._public(row)  # double submit: nothing new is sent
            if row["state"] == "held" and row["deadline"] < self._now():
                raise CreditError("this hold has timed out; reconciliation releases it")
            if row["state"] not in ("created", "held"):
                raise CreditError(f"cannot submit a payment that is {row['state']}")
            ref = f"{row['method']}-{row['idem']}" if row["method"] in OFFLINE else ""
            self._move(conn, pid, ("created", "held"), "submitted",
                       "awaiting the owner" if row["method"] in OFFLINE else "sent to the gateway",
                       deadline=self._now() + SUBMIT_WINDOW_S, gateway_ref=ref)
            row = self._row(conn, pid)
        self._hit("submit:marked")  # crash here: the payment is marked submitted, the gateway may not know yet
        if row["method"] in OFFLINE:
            return self._public(row)
        try:
            ref = self.gateway.submit(row["idem"], row["amount"], row["merchant"], row["method"])
        except GatewayTimeout:
            return self._public(self._get(pid))  # no answer: stays submitted; reconcile asks the gateway
        except RailError as exc:
            with self._tx() as conn:
                self._move(conn, pid, ("submitted",), "failed", f"gateway refused: {exc}")
            return self._public(self._get(pid))
        with self._tx() as conn:
            conn.execute("UPDATE payments SET gateway_ref=? WHERE id=? AND state='submitted'", (ref, pid))
        self._hit("submit:gateway_answered")
        return self._public(self._get(pid))

    def get(self, pid: str) -> dict[str, Any]:
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            return self._public(row)

    def _get(self, pid: str) -> sqlite3.Row:
        with self._tx() as conn:
            return self._row(conn, pid)

    def confirm(self, pid: str, cost: int | None = None) -> dict[str, Any]:
        """Money is final. A fund adds its amount to the balance. A spend debits its actual cost; any difference
        from the hold is released back to the balance by the same change."""
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            if row["state"] == "confirmed" or row["state"] == "refunded":
                return self._public(row)  # confirming twice applies once
            if row["state"] != "submitted":
                raise CreditError(f"cannot confirm a payment that is {row['state']}")
            self._hit("confirm:before")
            if row["kind"] == "fund":
                self._append(conn, "topup", row["amount"], pid, f"{row['method']} top-up confirmed")
                self._move(conn, pid, ("submitted",), "confirmed", "top-up confirmed", cost=row["amount"])
            else:
                actual = row["amount"] if cost is None else cost
                if not isinstance(actual, int) or isinstance(actual, bool) or not 0 < actual <= row["amount"]:
                    raise CreditError("the actual cost must be positive and no more than the hold")
                self._append(conn, "debit", -actual, pid, f"paid {row['merchant']}")
                left = row["amount"] - actual
                note = f"confirmed at {actual}; {left} paise returned" if left else "confirmed"
                self._move(conn, pid, ("submitted",), "confirmed", note, cost=actual)
            self._hit("confirm:committed")
            out = self._public(self._row(conn, pid))
        self._maybe_low()
        return out

    def fail(self, pid: str, reason: str) -> dict[str, Any]:
        """Owner or reconciliation: the payment will not happen. Its hold returns to the balance in full."""
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            if row["state"] in ("failed", "expired", "confirmed", "refunded"):
                return self._public(row)
            self._move(conn, pid, ("created", "held", "submitted"), "failed", reason)
            return self._public(self._row(conn, pid))

    def cancel(self, pid: str) -> dict[str, Any]:
        """Owner command. Cancels an open cash-on-delivery order or a manual top-up before it is confirmed.
        A cancelled cash-on-delivery order returns its hold to the balance."""
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            if row["method"] not in OFFLINE or row["state"] not in ("created", "held", "submitted"):
                raise CreditError("only an open cash-on-delivery order or manual top-up can be cancelled here")
            self._move(conn, pid, ("created", "held", "submitted"), "failed", "cancelled by the owner")
            return self._public(self._row(conn, pid))

    def refund(self, pid: str) -> dict[str, Any]:
        """Owner command. Starts a refund of a confirmed gateway spend. The refund is recorded first, then sent.
        It returns to the balance only when the gateway confirms it."""
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                raise CreditError("no such payment")
            if row["state"] != "confirmed" or row["kind"] != "spend":
                raise CreditError("only a confirmed payment can be refunded")
            if row["method"] != "gateway":
                raise CreditError("a cash-on-delivery payment is refunded by hand: use refund-manual")
            if row["refund_state"]:
                raise CreditError("this payment already has a refund in progress or done")
            refund_idem = "rf" + hashlib.sha256(row["idem"].encode()).hexdigest()[:30]
            conn.execute("UPDATE payments SET refund_state='requested', refund_idem=?, refund_deadline=? WHERE id=?",
                         (refund_idem, self._now() + REFUND_WINDOW_S, pid))
            self._append(conn, "event", 0, pid, "refund requested")
        self._hit("refund:requested")
        try:
            self.gateway.refund(row["idem"], row["cost"], refund_idem)
        except GatewayTimeout:
            pass  # reconciliation asks the gateway
        except RailError as exc:
            with self._tx() as conn:
                conn.execute("UPDATE payments SET refund_state='failed' WHERE id=?", (pid,))
                self._append(conn, "event", 0, pid, f"refund refused: {exc}"[:MAX_NOTE])
        return self._public(self._get(pid))

    def refund_manual(self, pid: str) -> dict[str, Any]:
        """Owner command for a cash-on-delivery order that was handed back by hand. Credits the balance once."""
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None or row["state"] != "confirmed" or row["kind"] != "spend" or row["method"] != "cod":
                raise CreditError("only a confirmed cash-on-delivery payment can be refunded by hand")
            self._append(conn, "refund", row["cost"], pid, "cash refund confirmed by the owner")
            self._move(conn, pid, ("confirmed",), "refunded", "cash refund confirmed by the owner",
                       refund_state="confirmed")
            return self._public(self._row(conn, pid))

    # -- reconciliation ------------------------------------------------------------

    def reconcile(self) -> dict[str, Any]:
        """Check every open payment against its source of truth and fix the ledger. Safe to run at any time,
        as often as you like. Never guesses: an unclear gateway answer leaves the payment stuck, not released."""
        actions: Counter = Counter()
        now = self._now()
        with self._tx() as conn:
            pids = [r["id"] for r in conn.execute(
                "SELECT id FROM payments WHERE state IN ('created','held','submitted') "
                "OR (state='confirmed' AND refund_state IN ('requested','failed'))")]
        for pid in pids:
            actions[self._reconcile_one(pid, now)] += 1
        return {"checked": len(pids), "actions": dict(actions), "stuck": self.stuck()}

    def _reconcile_one(self, pid: str, now: float) -> str:
        with self._tx() as conn:
            row = self._row(conn, pid)
            if row is None:
                return "gone"
            state, method, kind = row["state"], row["method"], row["kind"]
            if state == "held" and row["deadline"] < now:
                self._move(conn, pid, ("held",), "expired", "hold timed out; returned to the balance in full")
                return "released"
            if state == "created" and row["deadline"] < now:
                self._move(conn, pid, ("created",), "failed", "not submitted in time")
                return "failed"
            if state == "confirmed" and row["refund_state"] == "failed":
                return "stuck"
        if state == "submitted" and method in OFFLINE:
            with self._tx() as conn:
                row = self._row(conn, pid)
                return "stuck" if row["deadline"] < now else "waiting"
        if state == "submitted":
            try:
                status = self.gateway.status(row["idem"])
            except RailError:
                status = "unknown"
            if status == "succeeded":
                self.confirm(pid)
                return "confirmed"
            if status == "failed":
                self.fail(pid, "gateway reports the payment failed")
                return "failed"
            return "stuck" if row["deadline"] < now else "waiting"
        if state == "confirmed" and row["refund_state"] == "requested":
            try:
                status = self.gateway.refund_status(row["refund_idem"])
            except RailError:
                status = "unknown"
            if status == "succeeded":
                with self._tx() as conn:
                    row = self._row(conn, pid)
                    if row["state"] == "confirmed" and row["refund_state"] == "requested":
                        self._append(conn, "refund", row["cost"], pid, "refund confirmed by the gateway")
                        self._move(conn, pid, ("confirmed",), "refunded", "refund confirmed",
                                   refund_state="confirmed")
                return "refunded"
            if status == "failed":
                with self._tx() as conn:
                    conn.execute("UPDATE payments SET refund_state='failed' WHERE id=?", (pid,))
                    self._append(conn, "event", 0, pid, "gateway refused the refund")
                return "stuck"
            return "stuck" if row["refund_deadline"] < now else "waiting"
        return "waiting"

    def stuck(self) -> list[dict[str, Any]]:
        """Payments that need the owner: the gateway has no clear answer past the window, or a refund never arrived."""
        now = self._now()
        out = []
        with self._tx() as conn:
            for row in conn.execute("SELECT * FROM payments WHERE state='submitted' AND deadline < ?", (now,)):
                why = ("awaiting the owner's confirmation" if row["method"] in OFFLINE
                       else "the gateway has no clear answer past the window")
                out.append({**self._public(row), "why": why})
            for row in conn.execute("SELECT * FROM payments WHERE refund_state IN ('requested','failed')"):
                if row["refund_state"] == "failed" or row["refund_deadline"] < now:
                    out.append({**self._public(row), "why": "refund has not arrived"})
        return out

    # -- invariant and freeze ----------------------------------------------------------

    def audit(self) -> dict[str, Any]:
        """The money check. Returns ok and the problems found. On a mismatch it freezes spending."""
        problems: list[str] = []
        with self._tx(check_head=False) as conn:
            head = self._head_problem(conn)
            if head and head != LAG:
                problems.append(head)
            topups = self._sum(conn, "topup")
            debits = -self._sum(conn, "debit")
            refunds = self._sum(conn, "refund")
            ledger = self._ledger_total(conn)
            active = self._active_holds(conn)
            available = ledger - active
            if topups - debits + refunds != available + active:
                problems.append("top-ups - spends + refunds does not equal available + holds")
            if ledger != topups - debits + refunds:
                problems.append("ledger total does not match its entries")
            for row in conn.execute("SELECT * FROM payments WHERE state='confirmed' AND kind='fund'"):
                if conn.execute("SELECT COUNT(*) FROM ledger WHERE kind='topup' AND ref=?",
                                (row["id"],)).fetchone()[0] != 1:
                    problems.append(f"confirmed top-up {row['id']} is not applied exactly once")
            for row in conn.execute("SELECT * FROM payments WHERE state IN ('confirmed','refunded') AND kind='spend' "
                                    "AND method='gateway'"):
                if conn.execute("SELECT COUNT(*) FROM ledger WHERE kind='debit' AND ref=?",
                                (row["id"],)).fetchone()[0] != 1:
                    problems.append(f"confirmed spend {row['id']} is not debited exactly once")
            for row in conn.execute("SELECT * FROM payments WHERE state='refunded' AND kind='spend'"):
                if conn.execute("SELECT COUNT(*) FROM ledger WHERE kind='refund' AND ref=?",
                                (row["id"],)).fetchone()[0] != 1:
                    problems.append(f"refunded spend {row['id']} is not credited exactly once")
            for row in conn.execute("SELECT * FROM payments WHERE state IN ('failed','expired')"):
                if conn.execute("SELECT COUNT(*) FROM ledger WHERE ref=? AND kind IN ('debit','topup','refund')",
                                (row["id"],)).fetchone()[0]:
                    problems.append(f"{row['state']} payment {row['id']} moved money")
        chain_ok, _ = self.verify()
        if not chain_ok:
            problems.append("ledger chain is broken")
        result = {"ok": not problems, "problems": problems, "topups": topups, "spends": debits,
                  "refunds": refunds, "ledger": ledger, "active_holds": active, "available": available}
        if problems:
            _atomic_write(self.folder / FREEZE_FILE, json.dumps({"at": self._now(), "problems": problems}, indent=2))
        return result

    def _maybe_low(self) -> None:
        """After money moves: if the balance is under the owner's line, ask the hook once a day. Never fails the
        money movement that already happened; a hook error is kept in hook_errors and printed."""
        if self.on_low is None:
            return
        rules = load_rules(self.folder)
        if not rules.low_balance:
            return
        balance = self.balance()
        if balance >= rules.low_balance:
            return
        day = _day(self._now())
        text = f"Your Mahiki balance is {rupees(balance)}, below {rupees(rules.low_balance)}."
        try:
            self.on_low(self.folder.name, f"credit-low:{self.folder.name}:{day}", "credit_low", text, False)
        except Exception as exc:  # the alert failed: say so, do not hide it
            message = f"low-balance alert NOT sent for {self.folder.name}: {type(exc).__name__}"
            self.hook_errors.append(message)
            import sys
            print(message, file=sys.stderr)

    def _sum(self, conn: sqlite3.Connection, kind: str) -> int:
        return int(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM ledger WHERE kind=?", (kind,)).fetchone()[0])

    def frozen(self) -> dict[str, Any] | None:
        path = self.folder / FREEZE_FILE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def unfreeze(self) -> bool:
        """Owner command. Only after the problems are understood. Runs the check again first."""
        if not self.audit()["ok"]:
            return False
        (self.folder / FREEZE_FILE).unlink(missing_ok=True)
        return True

    def startup_check(self) -> dict[str, Any]:
        return self.audit()

    # -- reading ---------------------------------------------------------------------

    def balance(self) -> int:
        """Available to spend: the ledger total minus active holds."""
        with self._tx() as conn:
            return self._ledger_total(conn) - self._active_holds(conn)

    def view(self, rules: Rules | None = None, recent: int = 20) -> dict[str, Any]:
        rules = rules if rules is not None else load_rules(self.folder)
        with self._tx() as conn:
            ledger = self._ledger_total(conn)
            holds = self._active_holds(conn)
            entries = [dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY seq DESC LIMIT ?",
                                                     (max(recent, 0),))]
            payments = [self._public(r) for r in conn.execute(
                "SELECT * FROM payments ORDER BY created DESC LIMIT ?", (max(recent, 0),))]
        available = ledger - holds
        audit = self.audit()
        return {
            "currency": CURRENCY,
            "balance_paise": available,
            "holds_open_paise": holds,
            "rules": rules.as_dict(),
            "low": bool(rules.low_balance) and available < rules.low_balance,
            "frozen": self.frozen() is not None,
            "invariant_ok": audit["ok"],
            "chain_ok": not any("chain" in p for p in audit["problems"]),
            "stuck": len(self.stuck()),
            "entries": [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "amount_paise": e["amount"],
                         "ref": e["ref"], "note": e["note"]} for e in reversed(entries)],
            "payments": payments,
        }

    def verify(self) -> tuple[bool, int]:
        """(intact, last good seq). Recomputes every digest and checks every link."""
        conn = self._connect()
        try:
            prev, seq = GENESIS, 0
            for row in conn.execute("SELECT * FROM ledger ORDER BY seq"):
                seq = row["seq"]
                if row["prev"] != prev or row["digest"] != _digest(prev, row["seq"], row["ts"], row["kind"],
                                                                    row["amount"], row["ref"], row["note"]):
                    return False, seq - 1
                prev = row["digest"]
            return True, seq
        finally:
            conn.close()

    def report(self, day: str | None = None) -> str:
        """The daily reconciliation report. Written to reports/<day>.txt and returned."""
        day = day or _day(self._now())
        rec = self.reconcile()
        audit = self.audit()
        lines = [f"Credit report for {day} (UTC)", ""]
        lines.append(f"Available balance: {rupees(self.balance())}")
        lines.append(f"On hold: {rupees(audit['active_holds'])}")
        lines.append(f"Money check: {'OK' if audit['ok'] else 'FAILED: spending is frozen'}")
        for problem in audit["problems"]:
            lines.append(f"  - {problem}")
        lines.append(f"Reconciliation checked {rec['checked']} payments: " +
                     (", ".join(f"{k} {v}" for k, v in sorted(rec["actions"].items())) or "nothing open"))
        lines.append("")
        lines.append(f"Stuck payments: {len(rec['stuck'])}")
        for item in rec["stuck"]:
            lines.append(f"  {item['id']}  {item['kind']} {item['method']} {rupees(item['amount'])}  "
                         f"{item['state']}  {item['why']}")
        text = "\n".join(lines) + "\n"
        _atomic_write(self.folder / REPORT_DIR / f"{day}.txt", text)
        return text


def auto_ok(folder: str | Path, tool: str, args: Any) -> bool:
    """Gateway hook: may this spend skip the phone tap? Only for a small spend under the owner's limit.
    The payment handler still checks every cap and the balance, so this never widens what can be spent."""
    if tool != "payment.intent" or not isinstance(args, dict):
        return False
    amount = args.get("amount_paise")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        return False
    rules = load_rules(folder)
    return rules.auto_approve > 0 and amount <= rules.auto_approve


def payment_handler(folder: str | Path, gateway: Any = None, clock: Callable[[], float] = time.time,
                    on_low: Callable[..., Any] | None = None):
    """The payment.intent tool. Tier 3 in the gateway. Needs an idem_key, so a retried call never pays twice."""
    credit = Credit(folder, gateway=gateway, clock=clock, on_low=on_low)

    def handle(args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict) or set(args) - {"amount_paise", "merchant", "idem_key", "note"}:
            raise CreditError("unknown or bad arguments")
        if not isinstance(args.get("idem_key"), str):
            raise CreditError("idem_key is required")
        payment = credit.create("spend", "gateway", args.get("amount_paise"), args.get("merchant"),
                                args["idem_key"], str(args.get("note", "")))
        if payment["state"] == "held":
            payment = credit.submit(payment["id"])
        if payment["state"] == "submitted":
            credit.reconcile()  # the gateway may already have an answer
            payment = credit.get(payment["id"])
        return {"id": payment["id"], "state": payment["state"], "amount": payment["amount"]}

    return handle
