"""In-memory state per deployment: injected faults and the circuit breaker.

It lives in the process memory on purpose. With several gateway replicas this
would move to Redis, see the README."""

import asyncio
import time
from dataclasses import dataclass, field

from app.providers.base import UpstreamError


@dataclass
class Fault:
    status_code: int | None = None
    timeout: bool = False
    # how many requests to fail, None = until removed
    remaining: int | None = None
    delay_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "status_code": self.status_code,
            "timeout": self.timeout,
            "remaining": self.remaining,
            "delay_ms": self.delay_ms,
        }


@dataclass
class BreakerState:
    consecutive_failures: int = 0
    opened_at: float | None = None
    total_failures: int = 0
    total_successes: int = 0


@dataclass
class HealthRegistry:
    failure_threshold: int = 3
    cooldown_seconds: float = 30.0
    faults: dict[str, Fault] = field(default_factory=dict)
    breakers: dict[str, BreakerState] = field(default_factory=dict)
    clock: callable = time.monotonic

    # ---- fault injection ----

    def set_fault(self, deployment: str, fault: Fault) -> None:
        self.faults[deployment] = fault

    def clear_fault(self, deployment: str) -> bool:
        return self.faults.pop(deployment, None) is not None

    async def apply_fault(self, deployment: str) -> None:
        """Raise the configured error for this deployment, if there is one."""
        fault = self.faults.get(deployment)
        if fault is None:
            return
        if fault.remaining is not None:
            fault.remaining -= 1
            if fault.remaining <= 0:
                self.faults.pop(deployment, None)
        if fault.delay_ms:
            await asyncio.sleep(fault.delay_ms / 1000)
        if fault.timeout:
            raise UpstreamError(504, "Injected fault: upstream timeout", timeout=True, code="injected_fault")
        status = fault.status_code or 503
        raise UpstreamError(status, f"Injected fault: HTTP {status}", code="injected_fault")

    # ---- circuit breaker ----

    def _state(self, deployment: str) -> BreakerState:
        return self.breakers.setdefault(deployment, BreakerState())

    def breaker_status(self, deployment: str) -> str:
        state = self._state(deployment)
        if state.opened_at is None:
            return "closed"
        if self.clock() - state.opened_at >= self.cooldown_seconds:
            return "half_open"
        return "open"

    def is_available(self, deployment: str) -> bool:
        # half_open lets the next request through as a probe
        return self.breaker_status(deployment) != "open"

    def record_success(self, deployment: str) -> None:
        state = self._state(deployment)
        state.consecutive_failures = 0
        state.opened_at = None
        state.total_successes += 1

    def record_failure(self, deployment: str) -> None:
        state = self._state(deployment)
        state.consecutive_failures += 1
        state.total_failures += 1
        if state.consecutive_failures >= self.failure_threshold:
            # re-opening from half_open restarts the cooldown
            state.opened_at = self.clock()

    def reset(self, deployment: str) -> None:
        self.breakers.pop(deployment, None)

    def snapshot(self, deployment: str) -> dict:
        state = self._state(deployment)
        fault = self.faults.get(deployment)
        retry_in = None
        if self.breaker_status(deployment) == "open":
            retry_in = round(self.cooldown_seconds - (self.clock() - state.opened_at), 1)
        return {
            "breaker": self.breaker_status(deployment),
            "consecutive_failures": state.consecutive_failures,
            "total_failures": state.total_failures,
            "total_successes": state.total_successes,
            "retry_in_seconds": retry_in,
            "fault": fault.to_dict() if fault else None,
        }
