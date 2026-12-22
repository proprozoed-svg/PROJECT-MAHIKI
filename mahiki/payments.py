"""Payment adapters behind one interface. The credit ledger (mahiki/credit.py) decides what happens to money;
an adapter only talks to a gateway.

Interface (every adapter):
  submit(idem, amount, merchant, method) -> gateway reference. Idempotent: the same idem key never creates a
      second payment at the gateway. Raises GatewayTimeout when no answer came (money may or may not have moved),
      or RailError when the gateway refused (money did not move).
  status(idem) -> "succeeded" | "failed" | "pending" | "unknown". Never guesses: "unknown" means the gateway
      has no record of this key.
  refund(idem, amount, refund_idem) and refund_status(refund_idem) -> same vocabulary.

Built: FakeGateway (tests only). Real gateways (UPI, cards, netbanking, wallets) are NOT built or verified:
UnverifiedGateway refuses every call. Cash on delivery and manual entries have no gateway; the owner confirms them.
"""
from __future__ import annotations

ONLINE_METHODS = ("upi", "card", "netbanking", "wallet")


class RailError(Exception):
    """The gateway refused or failed. Money did not move."""


class GatewayTimeout(RailError):
    """No answer from the gateway. Money may or may not have moved, so the ledger must ask again, never assume."""


class NotVerified(RailError):
    """A real gateway adapter that is not built, or not tested with a real account."""


class FakeGateway:
    """In-memory gateway for tests. Keeps one record per idem key, and can be told to time out, lose answers,
    settle later, or hang refunds."""

    name = "fake"

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.timeouts = 0  # the next N submits time out
        self.late_success = False  # a timed-out submit still succeeds at the gateway (answer lost)
        self.refuse = False  # the next submit is refused outright
        self.submits = 0

    def submit(self, idem: str, amount: int, merchant: str, method: str = "upi") -> str:
        self.submits += 1
        if self.refuse:
            self.refuse = False
            raise RailError("the gateway refused the payment")
        if self.timeouts > 0:
            self.timeouts -= 1
            if self.late_success:
                self.orders[idem] = {"amount": amount, "state": "succeeded", "refunds": {}}
            raise GatewayTimeout("no answer from the gateway")
        if idem not in self.orders:  # idempotent: a retry with the same key creates nothing new
            self.orders[idem] = {"amount": amount, "state": "pending", "refunds": {}}
        return f"gw-{idem}"

    def settle(self, idem: str, ok: bool = True) -> None:
        """Simulates the gateway finishing a payment later."""
        self.orders[idem]["state"] = "succeeded" if ok else "failed"

    def status(self, idem: str) -> str:
        order = self.orders.get(idem)
        return "unknown" if order is None else order["state"]

    def refund(self, idem: str, amount: int, refund_idem: str) -> str:
        order = self.orders.get(idem)
        if order is None or order["state"] != "succeeded":
            raise RailError("nothing to refund at the gateway")
        order["refunds"].setdefault(refund_idem, {"amount": amount, "state": "pending"})
        return f"gwr-{refund_idem}"

    def refund_status(self, refund_idem: str) -> str:
        for order in self.orders.values():
            if refund_idem in order["refunds"]:
                return order["refunds"][refund_idem]["state"]
        return "unknown"

    def settle_refund(self, refund_idem: str, ok: bool = True) -> None:
        for order in self.orders.values():
            if refund_idem in order["refunds"]:
                order["refunds"][refund_idem]["state"] = "succeeded" if ok else "failed"


class UnverifiedGateway:
    """Placeholder for a real gateway (Razorpay, Cashfree or a bank). Refuses everything. Not built."""

    def __init__(self, name: str) -> None:
        self.name = name

    def _refuse(self):
        raise NotVerified(f"{self.name} is not built or verified: needs a real gateway account and KYC")

    def submit(self, idem, amount, merchant, method="upi"):
        self._refuse()

    def status(self, idem):
        self._refuse()

    def refund(self, idem, amount, refund_idem):
        self._refuse()

    def refund_status(self, refund_idem):
        self._refuse()
