"""Anti-Gravity kernel reference engine (Python mirror of kernel/src).

Semantics, not bytecode: the Rust crate is the deployable kernel; this module
implements the identical policy contract so the whole ecosystem can be
executed, tested and benchmarked here.  Gated operations, token lifecycle,
budget enforcement and audit records behave like the Rust implementation.
"""
from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from engine.policy import Budget, PolicyError, default_policy
from observability.metrics import Metrics
from observability.traces import Tracer


class KernelError(RuntimeError):
    """Rejected operation (policy, token, budget or scheduling violation)."""


@dataclass(frozen=True)
class CapabilityToken:
    token_id: str
    agent_id: str
    role: str
    nonce: str
    issued_at: float
    expires_at: float
    trace_id: str

    def is_valid(self, now: float) -> bool:
        return now < self.expires_at


@dataclass
class SyscallRecord:
    agent_id: str
    op: str
    allowed: bool
    reason: str
    trace_id: str
    now: float


@dataclass
class BudgetTracker:
    role: str
    budget: Budget
    tokens_used: int = 0
    cost_usd: float = 0.0
    wall_ms: int = 0
    breached: bool = False

    def charge(self, tokens: int, cost: float, wall_ms: int) -> None:
        self.tokens_used += tokens
        self.cost_usd += cost
        self.wall_ms += wall_ms
        if (
            self.tokens_used > self.budget.tokens
            or self.cost_usd > self.budget.cost_usd
            or self.wall_ms > self.budget.wall_ms
        ):
            self.breached = True


class KernelEngine:
    """Default-deny multi-agent kernel: registration, tokens, alignment, budget, audit."""

    def __init__(
        self,
        policy: "Policy | None" = None,
        tracer: Tracer | None = None,
        metrics: Metrics | None = None,
        now_fn: Callable[[], float] = time.monotonic,
        clock: Callable[[], float] = time.time,
    ) -> None:
        from engine.policy import Policy
        self.policy: Policy = policy or default_policy()
        self.tracer = tracer or Tracer()
        self.metrics = metrics or Metrics()
        self.now_fn = now_fn
        self._clock = clock
        self._agents: dict[str, str] = {}  # agent_id -> role
        self._tokens: dict[str, CapabilityToken] = {}
        self._revoked: set[str] = set()
        self._budgets: dict[str, BudgetTracker] = {}
        self.audit: list[SyscallRecord] = []

    # -- agent management ---------------------------------------------------
    def register(self, agent_id: str, role: str, now: float | None = None) -> CapabilityToken:
        """Default-deny registration: no capability exists until a token vests it."""
        self.policy.role(role)  # raises PolicyError for unknown roles
        now = self.now_fn() if now is None else now
        token = CapabilityToken(
            token_id=uuid.uuid4().hex[:16],
            agent_id=agent_id,
            role=role,
            nonce=secrets.token_hex(8),
            issued_at=now,
            expires_at=now + self.policy.ttl_seconds(),
            trace_id=self.tracer.new_trace_id(),
        )
        self._agents[agent_id] = role
        self._tokens[token.token_id] = token
        self._budgets[agent_id] = BudgetTracker(role=role, budget=self.policy.budget_for(role))
        self.tracer.emit("kernel.register", agent=agent_id, role=role,
                         ttl_s=self.policy.ttl_seconds())
        self.metrics.inc("kernel.registrations")
        return token

    def revoke(self, token_id: str) -> None:
        self._revoked.add(token_id)
        self.tracer.emit("kernel.revoke", token_id=token_id)

    def revoke_agent(self, agent_id: str) -> None:
        for token in self._tokens.values():
            if token.agent_id == agent_id:
                self._revoked.add(token.token_id)

    def _validate(self, token: CapabilityToken, now: float) -> None:
        if token.token_id in self._revoked:
            raise KernelError("token revoked")
        if token.agent_id not in self._agents:
            raise KernelError("agent not registered")
        if not token.is_valid(now):
            raise KernelError("token expired")
        if self._agents[token.agent_id] != token.role:
            raise KernelError("role mismatch")

    # -- policy gate --------------------------------------------------------
    def syscall(self, agent_id: str, token: CapabilityToken, op: str,
                _payload: Any = None, now: float | None = None) -> SyscallRecord:
        now = self.now_fn() if now is None else now
        try:
            self._validate(token, now)
            allowed, reason = self.policy.applies(token.role, op)
        except (PolicyError, KernelError) as exc:
            allowed, reason = False, str(exc)
        record = SyscallRecord(
            agent_id=agent_id, op=op, allowed=allowed, reason=reason,
            trace_id=token.trace_id, now=now,
        )
        self.audit.append(record)
        self.tracer.emit("kernel.syscall", agent=agent_id, op=op,
                         allowed=allowed, reason=reason)
        self.metrics.inc("kernel.syscalls.allowed" if allowed else "kernel.syscalls.denied")
        if not allowed:
            raise KernelError(f"denied: {reason}")
        return record

    # -- scheduling (sync) --------------------------------------------------
    def schedule(
        self,
        agent_id: str,
        token: CapabilityToken,
        latency_class: str,
        work: Callable[[], tuple[int, float, Any]],  # -> (tokens, cost_usd, result)
        now: float | None = None,
    ) -> tuple[Any, BudgetTracker]:
        """Dispatch sync work through the alignment gate with latency + budget caps."""
        self.syscall(agent_id, token, "kernel.schedule", latency_class, now=now)
        return self._dispatch(agent_id, token, latency_class, work)

    # -- scheduling (async) -------------------------------------------------
    async def schedule_async(
        self,
        agent_id: str,
        token: CapabilityToken,
        latency_class: str,
        work: Callable[[], Awaitable[tuple[int, float, Any]]],
    ) -> tuple[Any, BudgetTracker]:
        """Async variant used by the factory (same gate, same budget rules)."""
        self.syscall(agent_id, token, "kernel.schedule", latency_class)
        result = await self._dispatch_async(agent_id, token, latency_class, work)
        return result

    # -- shared accounting --------------------------------------------------
    def _dispatch(self, agent_id: str, token: CapabilityToken, latency_class: str,
                  work: Callable[[], tuple[int, float, Any]]) -> tuple[Any, BudgetTracker]:
        latency = self.policy.latency(latency_class)
        tracker = self._budgets[agent_id]
        if tracker.breached:
            raise KernelError(f"budget exhausted for {agent_id}")
        start = self.now_fn()
        tokens, cost, result = work()
        elapsed_ms = int((self.now_fn() - start) * 1000)
        tracker.charge(tokens, cost, elapsed_ms)
        self._after_dispatch(agent_id, latency_class, latency.max_ms, tokens, cost,
                             elapsed_ms, tracker)
        return result, tracker

    async def _dispatch_async(self, agent_id: str, token: CapabilityToken,
                              latency_class: str,
                              work: Callable[[], Awaitable[tuple[int, float, Any]]]
                              ) -> tuple[Any, BudgetTracker]:
        latency = self.policy.latency(latency_class)
        tracker = self._budgets[agent_id]
        if tracker.breached:
            raise KernelError(f"budget exhausted for {agent_id}")
        start = self.now_fn()
        try:
            if self.policy.enforce_latency:
                # HARD deadline: cancel the work when the latency class is
                # exceeded.  A runaway tool call cannot burn resources.
                tokens, cost, result = await asyncio.wait_for(
                    work(), timeout=latency.max_ms / 1000.0)
            else:
                tokens, cost, result = await work()
        except asyncio.TimeoutError as exc:
            elapsed_ms = int((self.now_fn() - start) * 1000)
            self.metrics.inc("kernel.latency.sla_miss",
                             labels={"latency_class": latency_class})
            self.metrics.inc("kernel.latency.cancelled",
                             labels={"latency_class": latency_class})
            self.tracer.emit("kernel.latency.cancelled", agent=agent_id,
                             cls=latency_class, max_ms=latency.max_ms,
                             wall_ms=elapsed_ms)
            raise KernelError(
                f"latency class {latency_class} exceeded: ≥{latency.max_ms}ms "
                f"(cancelled after {elapsed_ms}ms)") from exc
        elapsed_ms = int((self.now_fn() - start) * 1000)
        tracker.charge(tokens, cost, elapsed_ms)
        self._after_dispatch(agent_id, latency_class, latency.max_ms, tokens, cost,
                             elapsed_ms, tracker)
        return result, tracker

    def _after_dispatch(self, agent_id: str, latency_class: str, max_ms: int,
                        tokens: int, cost: float, elapsed_ms: int,
                        tracker: BudgetTracker) -> None:
        self.metrics.observe("kernel.latency_ms", elapsed_ms, labels={"latency_class": latency_class})
        self.metrics.inc("kernel.dispatch.total_tokens", tokens, labels={"agent": agent_id})
        if elapsed_ms > max_ms:
            self.metrics.inc("kernel.latency.sla_miss", labels={"latency_class": latency_class})
            self.tracer.emit("kernel.latency.sla_miss", agent=agent_id, cls=latency_class,
                             max_ms=max_ms, wall_ms=elapsed_ms)
        self.tracer.emit(
            "kernel.schedule.end", agent=agent_id, cls=latency_class,
            tokens=tokens, cost_usd=round(cost, 4), wall_ms=elapsed_ms,
            budget_breached=tracker.breached,
        )
        if tracker.breached:
            raise KernelError(
                f"budget breach for {agent_id}: tokens {tracker.tokens_used}/"
                f"{tracker.budget.tokens} cost ${tracker.cost_usd:.2f}/"
                f"${tracker.budget.cost_usd:.2f} wall {tracker.wall_ms}ms/"
                f"{tracker.budget.wall_ms}ms"
            )
