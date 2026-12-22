"""Routing across model routes: one circuit breaker and one health check per route.

A dead route is skipped fast, and a failing route never blocks a healthy one.
"""
from __future__ import annotations

from .remote import RemoteDenied

import threading
import time
from typing import Callable

from .adapters import ModelAdapter, ModelError


class CircuitBreaker:
    """closed -> open after N failures -> half_open after a cool-down -> closed on success."""

    def __init__(
        self,
        name: str,
        failure_threshold: int = 3,
        reset_after_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_after_s = reset_after_s
        self.clock = clock
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.trial_in_flight = False

    def allow(self) -> bool:
        if self.state == "open":
            if self.clock() - self.opened_at >= self.reset_after_s:
                self.state = "half_open"
            else:
                return False
        if self.state == "half_open":
            if self.trial_in_flight:
                return False  # exactly one trial call while half open
            self.trial_in_flight = True
        return True

    def record_success(self) -> None:
        self.failures = 0
        self.state = "closed"
        self.trial_in_flight = False

    def record_failure(self) -> None:
        self.failures += 1
        self.trial_in_flight = False
        if self.state == "half_open" or self.failures >= self.failure_threshold:
            self.state = "open"
            self.opened_at = self.clock()


class RoutedModel:
    """Tries routes in order. Each route has its own breaker and cached health check."""

    name = "routed"

    def __init__(
        self,
        routes: list[tuple[str, ModelAdapter]],
        failure_threshold: int = 3,
        reset_after_s: float = 30.0,
        health_ttl_s: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.health_ttl_s = health_ttl_s
        self._params = (failure_threshold, reset_after_s, health_ttl_s)
        self.routes = [
            (name, adapter, CircuitBreaker(name, failure_threshold, reset_after_s, clock))
            for name, adapter in routes
        ]
        self._health: dict[str, tuple[bool, float]] = {}
        self.last_route: str | None = None
        self.last_error: dict[str, str] = {}  # route -> kind of the last failure (type name only)
        # Set by the server (thermal limiter): a gate limits calls at once; route_hint names a route
        # to try first for this prompt size. Both are None when the limiter is off.
        self.gate = None
        self.route_hint: Callable[[int], str | None] | None = None
        # Guards the breaker and health state only. A model call never runs under this lock,
        # so one slow model call cannot hold up another user's call.
        self._lock = threading.Lock()

    def route_info(self) -> list[dict[str, object]]:
        """Each route's breaker state, failure count and last error kind, for status and the CLI."""
        with self._lock:
            return [{"route": name, "circuit": breaker.state, "failures": breaker.failures,
                     "last_error": self.last_error.get(name)} for name, _, breaker in self.routes]

    def route_states(self) -> dict[str, str]:
        with self._lock:
            return {name: breaker.state for name, _, breaker in self.routes}

    def _healthy(self, name: str, adapter: ModelAdapter) -> bool:
        with self._lock:
            cached = self._health.get(name)
            if cached is not None and self.clock() - cached[1] < self.health_ttl_s:
                return cached[0]
        check = getattr(adapter, "healthy", None)
        ok = bool(check()) if callable(check) else True  # network probe, outside the lock
        with self._lock:
            self._health[name] = (ok, self.clock())
        return ok

    def fresh(self) -> "RoutedModel":
        """Same adapters, new breakers and health cache. Each user gets one, so one user's failures never open
        a route for another user."""
        threshold, reset_after_s, health_ttl_s = self._params
        copy = RoutedModel([(name, adapter) for name, adapter, _ in self.routes],
                           failure_threshold=threshold, reset_after_s=reset_after_s,
                           health_ttl_s=health_ttl_s, clock=self.clock)
        copy.gate, copy.route_hint = self.gate, self.route_hint  # the server's heat limit is shared by everyone
        return copy

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        gate = self.gate
        if gate is not None and not gate.acquire():
            raise ModelError("busy: all model slots are in use; try again shortly")
        try:
            return self._complete(system, user, max_tokens)
        finally:
            if gate is not None:
                gate.release()

    def _complete(self, system: str, user: str, max_tokens: int) -> str:
        errors: list[str] = []
        self.last_route = None  # set again only by a route that answers this call
        order = self.routes
        hint = self.route_hint(len(system) + len(user)) if self.route_hint is not None else None
        if hint is not None:
            order = sorted(self.routes, key=lambda r: r[0] != hint)  # stable: the hinted route goes first
        for name, adapter, breaker in order:
            with self._lock:
                allowed = breaker.allow()
            if not allowed:
                errors.append(f"{name}: circuit open")
                continue
            if not self._healthy(name, adapter):
                with self._lock:
                    breaker.record_failure()
                errors.append(f"{name}: unhealthy")
                continue
            try:
                text = adapter.complete(system, user, max_tokens)  # outside the lock
            except RemoteDenied as exc:
                # The owner's gate refused this route (cloud off, cap, policy). That is not a route failure,
                # so it does not open the breaker. The next route is tried.
                errors.append(f"{name}: refused")
                continue
            except Exception as exc:  # any route failure moves to the next route
                with self._lock:
                    breaker.record_failure()
                    self.last_error[name] = type(exc).__name__
                errors.append(f"{name}: {type(exc).__name__}")
                continue
            with self._lock:
                breaker.record_success()
                self.last_error.pop(name, None)
                self.last_route = name
            return text
        raise ModelError("all routes failed: " + "; ".join(errors))
