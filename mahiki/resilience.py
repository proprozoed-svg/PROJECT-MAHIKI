"""Routing across model routes: one circuit breaker and one health check per route.

A dead route is skipped fast, and a failing route never blocks a healthy one.
"""
from __future__ import annotations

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
        self.routes = [
            (name, adapter, CircuitBreaker(name, failure_threshold, reset_after_s, clock))
            for name, adapter in routes
        ]
        self._health: dict[str, tuple[bool, float]] = {}
        self.last_route: str | None = None

    def route_states(self) -> dict[str, str]:
        return {name: breaker.state for name, _, breaker in self.routes}

    def _healthy(self, name: str, adapter: ModelAdapter) -> bool:
        now = self.clock()
        cached = self._health.get(name)
        if cached is not None and now - cached[1] < self.health_ttl_s:
            return cached[0]
        check = getattr(adapter, "healthy", None)
        ok = bool(check()) if callable(check) else True
        self._health[name] = (ok, now)
        return ok

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        errors: list[str] = []
        for name, adapter, breaker in self.routes:
            if not breaker.allow():
                errors.append(f"{name}: circuit open")
                continue
            if not self._healthy(name, adapter):
                breaker.record_failure()
                errors.append(f"{name}: unhealthy")
                continue
            try:
                text = adapter.complete(system, user, max_tokens)
            except Exception as exc:  # any route failure moves to the next route
                breaker.record_failure()
                errors.append(f"{name}: {type(exc).__name__}")
                continue
            breaker.record_success()
            self.last_route = name
            return text
        raise ModelError("all routes failed: " + "; ".join(errors))
