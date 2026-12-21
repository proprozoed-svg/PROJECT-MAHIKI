"""Prepaid credit for one user: a balance the owner tops up for money they have set aside.

- Money is integer paise (INR). Mahiki never sees card numbers or bank details.
- The ledger is append-only and hash-chained (SQLite, one table). The balance is the sum of the entries
  and is never stored on its own. verify() finds an edited, reordered or deleted entry.
- Entries: topup (+), hold (-, money set aside for one payment), release (+, hold cancelled), expire (+, hold
  timed out), spend (0, the hold became a payment), refund (+, a spent hold returned by the owner).
- The owner sets the rules in credit.json. A missing or invalid file means zero caps: nothing can be spent.
- A payment goes through a rail adapter. Only FakeRail is built. Real rails (UPI, cash on delivery) are NOT built.
- Every write opens one BEGIN IMMEDIATE transaction, so two spends at the same time cannot both pass.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

CURRENCY = "INR"
DB_FILE = "credit.db"
RULES_FILE = "credit.json"
HOLD_TTL_S = 900  # a hold that is not finished in 15 minutes is released by the next write
MAX_TOPUP_PAISE = 10_000_000_00  # Rs 1 crore in one top-up: a sanity limit, not a rule
MAX_NOTE = 80
MERCHANT_RE = re.compile(r"^[A-Za-z0-9 .,&'()/-]{1,40}$")
GENESIS = "0" * 64


class CreditError(ValueError):
    """A refused or invalid credit action. The message is safe to show."""


@dataclass(frozen=True)
class Rules:
    order_cap: int = 0  # paise per payment
    daily_cap: int = 0  # paise set aside per UTC day
    auto_approve: int = 0  # paise a payment may cost without the phone tap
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
    path = Path(folder) / RULES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rules.as_dict(), indent=2), encoding="utf-8")
    os.replace(tmp, path)


RUPEES_RE = re.compile(r"^[0-9]{1,9}(\.[0-9]{1,2})?$")  # plain digits only: no sign, no exponent, no NaN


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


# --- rails -------------------------------------------------------------------

class RailError(CreditError):
    """The payment rail refused or failed. The hold is released, so the balance is not lost."""


class FakeRail:
    """Test rail. It records charges in memory and never moves money."""

    name = "fake"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.charges: list[tuple[str, int, str]] = []

    def charge(self, ref: str, amount: int, merchant: str) -> str:
        if self.fail:
            raise RailError("the payment rail is not available")
        self.charges.append((ref, amount, merchant))
        return f"fake-{ref}"


# --- the ledger ----------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    amount INTEGER NOT NULL,
    ref TEXT NOT NULL,
    note TEXT NOT NULL,
    prev TEXT NOT NULL,
    digest TEXT NOT NULL
);
"""


def _digest(prev: str, seq: int, ts: float, kind: str, amount: int, ref: str, note: str) -> str:
    body = json.dumps({"seq": seq, "ts": ts, "kind": kind, "amount": amount, "ref": ref, "note": note},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + "|" + body).encode("utf-8")).hexdigest()


def _utc_day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


class Credit:
    def __init__(self, folder: str | Path, rail: Any = None, clock: Callable[[], float] = time.time) -> None:
        self.folder = Path(folder)
        self.rail = rail or FakeRail()
        self.clock = clock
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._tx() as conn:
            conn.execute(SCHEMA.strip())

    # -- plumbing

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.folder / DB_FILE, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    class _Tx:
        def __init__(self, outer: "Credit") -> None:
            self.outer = outer
            self.conn: sqlite3.Connection | None = None

        def __enter__(self) -> sqlite3.Connection:
            self.conn = self.outer._connect()
            self.conn.execute("BEGIN IMMEDIATE")  # one writer at a time, across threads and processes
            return self.conn

        def __exit__(self, exc_type, exc, tb) -> None:
            try:
                self.conn.execute("COMMIT" if exc_type is None else "ROLLBACK")
            finally:
                self.conn.close()

    def _tx(self) -> "Credit._Tx":
        return Credit._Tx(self)

    def _append(self, conn: sqlite3.Connection, kind: str, amount: int, ref: str, note: str) -> dict[str, Any]:
        last = conn.execute("SELECT seq, digest FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        seq = (last["seq"] if last else 0) + 1
        prev = last["digest"] if last else GENESIS
        ts = round(self.clock(), 3)
        note = note[:MAX_NOTE]
        digest = _digest(prev, seq, ts, kind, amount, ref, note)
        conn.execute("INSERT INTO ledger (seq, ts, kind, amount, ref, note, prev, digest) VALUES (?,?,?,?,?,?,?,?)",
                     (seq, ts, kind, amount, ref, note, prev, digest))
        return {"seq": seq, "ts": ts, "kind": kind, "amount": amount, "ref": ref, "note": note}

    def _entries(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return conn.execute("SELECT * FROM ledger ORDER BY seq").fetchall()

    def _states(self, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        """Each hold's status: open, spent, released, expired or refunded, from the entries that follow it."""
        holds: dict[str, dict[str, Any]] = {}
        for row in self._entries(conn):
            if row["kind"] == "hold":
                holds[row["ref"]] = {"amount": -row["amount"], "ts": row["ts"], "status": "open"}
            elif row["kind"] in ("spend", "release", "expire", "refund") and row["ref"] in holds:
                status = {"spend": "spent", "release": "released", "expire": "expired",
                          "refund": "refunded"}[row["kind"]]
                holds[row["ref"]]["status"] = status
        return holds

    def _sweep(self, conn: sqlite3.Connection) -> None:
        now = self.clock()
        for ref, hold in self._states(conn).items():
            if hold["status"] == "open" and now - hold["ts"] > HOLD_TTL_S:
                self._append(conn, "expire", hold["amount"], ref, "hold timed out")

    def _balance(self, conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM ledger").fetchone()[0])

    # -- owner actions

    def topup(self, amount: int, note: str = "") -> dict[str, Any]:
        """Owner command line only. Records money the owner has set aside for this user."""
        if not isinstance(amount, int) or isinstance(amount, bool) or not 0 < amount <= MAX_TOPUP_PAISE:
            raise CreditError("top-up must be a positive amount, at most Rs 1 crore")
        with self._tx() as conn:
            self._sweep(conn)
            entry = self._append(conn, "topup", amount, uuid.uuid4().hex[:12], note)
            entry["balance"] = self._balance(conn)
        return entry

    def refund(self, ref: str, note: str = "") -> dict[str, Any]:
        """Owner command line only. Returns a spent payment to the balance."""
        with self._tx() as conn:
            hold = self._states(conn).get(ref)
            if hold is None or hold["status"] != "spent":
                raise CreditError("only a spent payment can be refunded")
            entry = self._append(conn, "refund", hold["amount"], ref, note or "refund")
            entry["balance"] = self._balance(conn)
        return entry

    # -- payments (called by the payment tool, through the gateway)

    def hold(self, amount: int, merchant: str, rules: Rules | None = None) -> str:
        """Set money aside for one payment. Refuses over the balance and over the caps."""
        rules = rules if rules is not None else load_rules(self.folder)
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            raise CreditError("amount must be a positive number of paise")
        if rules.order_cap <= 0 or rules.daily_cap <= 0:
            raise CreditError("no spending rules are set for this user (owner sets them)")
        if amount > rules.order_cap:
            raise CreditError(f"over the per-order cap of {rupees(rules.order_cap)}")
        with self._tx() as conn:
            self._sweep(conn)
            today = _utc_day(self.clock())
            spent_today = sum(h["amount"] for h in self._states(conn).values()
                              if h["status"] in ("open", "spent") and _utc_day(h["ts"]) == today)
            if spent_today + amount > rules.daily_cap:
                raise CreditError(f"over the daily cap of {rupees(rules.daily_cap)} for today")
            balance = self._balance(conn)
            if amount > balance:
                raise CreditError(f"over the balance: {rupees(balance)} available")
            ref = uuid.uuid4().hex[:12]
            self._append(conn, "hold", -amount, ref, f"hold for {merchant}")
        return ref

    def _finish(self, ref: str, kind: str, note: str) -> None:
        with self._tx() as conn:
            hold = self._states(conn).get(ref)
            if hold is None or hold["status"] != "open":
                raise CreditError("this hold is no longer open")
            self._append(conn, kind, hold["amount"] if kind == "release" else 0, ref, note)

    def pay(self, amount: int, merchant: str, note: str = "") -> dict[str, Any]:
        """Place a hold, send the payment through the rail, then spend the hold, or release it if the rail fails."""
        if not isinstance(merchant, str) or not MERCHANT_RE.match(merchant):
            raise CreditError("merchant must be 1 to 40 plain characters")
        ref = self.hold(amount, merchant)
        try:
            receipt = self.rail.charge(ref, amount, merchant)
        except Exception as exc:
            self._finish(ref, "release", "payment failed, hold released")
            if isinstance(exc, CreditError):
                raise
            raise RailError("the payment failed") from None
        self._finish(ref, "spend", f"paid {merchant}")
        return {"ref": ref, "status": "spent", "amount": amount, "receipt": receipt}

    def release(self, ref: str) -> None:
        self._finish(ref, "release", "hold released")

    # -- reading

    def balance(self) -> int:
        with self._tx() as conn:
            self._sweep(conn)
            return self._balance(conn)

    def view(self, rules: Rules | None = None, recent: int = 20) -> dict[str, Any]:
        rules = rules if rules is not None else load_rules(self.folder)
        with self._tx() as conn:
            self._sweep(conn)
            balance = self._balance(conn)
            holds = self._states(conn)
            today = _utc_day(self.clock())
            entries = [dict(row) for row in self._entries(conn)[-recent:]] if recent > 0 else []
        open_paise = sum(h["amount"] for h in holds.values() if h["status"] == "open")
        spent_today = sum(h["amount"] for h in holds.values()
                          if h["status"] in ("open", "spent") and _utc_day(h["ts"]) == today)
        ok, _ = self.verify()
        return {
            "currency": CURRENCY,
            "balance_paise": balance,
            "holds_open_paise": open_paise,
            "spent_today_paise": spent_today,
            "rules": rules.as_dict(),
            "low": bool(rules.low_balance) and balance < rules.low_balance,
            "chain_ok": ok,
            "entries": [{"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "amount_paise": e["amount"],
                         "ref": e["ref"], "note": e["note"]} for e in entries],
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


def auto_ok(folder: str | Path, tool: str, args: Any) -> bool:
    """Gateway hook: may this payment skip the phone tap? Only for small payments under the owner's limit.
    The payment handler still checks every cap, so this never widens what can be spent."""
    if tool != "payment.intent" or not isinstance(args, dict):
        return False
    amount = args.get("amount_paise")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        return False
    rules = load_rules(folder)
    return rules.auto_approve > 0 and amount <= rules.auto_approve


def payment_handler(folder: str | Path, rail: Any = None, clock: Callable[[], float] = time.time):
    """The payment.intent tool: validated arguments, then Credit.pay. Tier 3 in the gateway."""
    credit = Credit(folder, rail=rail, clock=clock)

    def handle(args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict) or set(args) - {"amount_paise", "merchant", "note"}:
            raise CreditError("unknown or bad arguments")
        return credit.pay(args.get("amount_paise"), args.get("merchant"), str(args.get("note", ""))[:MAX_NOTE])

    return handle
