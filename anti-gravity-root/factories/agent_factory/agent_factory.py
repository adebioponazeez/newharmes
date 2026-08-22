"""Agent Factory (L6 product layer): role specs -> registered, gated agent teams.

A spec is plain data (name, role).  Instantiation goes through the kernel;
there is no way to mint an agent that bypasses policy: the kernel rejects
unknown roles and every token is short-lived.  This is the product layer
between "a team description" and "an orchestrated crew".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from engine.kernel import CapabilityToken, KernelEngine, KernelError
from engine.policy import PolicyError, default_policy
from observability.metrics import Metrics
from observability.traces import Tracer


@dataclass(frozen=True)
class AgentSpec:
    name: str
    role: str
    description: str = ""

    def validate(self, policy: Any = None) -> None:
        policy = policy or default_policy()
        # Raises PolicyError for unknown roles before any registration.
        policy.role(self.role)


@dataclass(frozen=True)
class InstantiatedAgent:
    spec: AgentSpec
    token: CapabilityToken

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.spec.name,
            "role": self.spec.role,
            "token_id": self.token.token_id,
            "ttl_seconds": int(self.token.expires_at - self.token.issued_at),
            "trace_id": self.token.trace_id,
        }


class AgentFactory:
    """Mints and registers agent teams through the kernel (policy-enforced)."""

    def __init__(self, kernel: KernelEngine | None = None,
                 tracer: Tracer | None = None,
                 metrics: Metrics | None = None) -> None:
        self.kernel = kernel or KernelEngine(tracer=tracer, metrics=metrics)
        self.policy = self.kernel.policy
        self.tracer = tracer or self.kernel.tracer
        self.metrics = metrics or self.kernel.metrics

    def instantiate(self, spec: AgentSpec) -> InstantiatedAgent:
        if not spec.name or not spec.name.strip():
            raise ValueError("agent name required")
        spec.validate(self.policy)
        token = self.kernel.register(spec.name, spec.role)
        self.tracer.emit("agent_factory.instantiate", agent=spec.name, role=spec.role)
        return InstantiatedAgent(spec=spec, token=token)

    def cohort(self, names: Sequence[str], role: str) -> dict[str, InstantiatedAgent]:
        spec = AgentSpec(name="__template__", role=role)
        spec.validate(self.policy)
        return {name: self.instantiate(AgentSpec(name=name, role=role)) for name in names}

    def team(self, spec: dict[str, Sequence[str]]) -> dict[str, list[InstantiatedAgent]]:
        """spec: role -> list of agent names.  Returns role -> agents."""
        team: dict[str, list[InstantiatedAgent]] = {}
        for role, names in spec.items():
            self.policy.role(role)  # validate before minting anything
            team[role] = [self.instantiate(AgentSpec(name=n, role=role)) for n in names]
        return team

    def available_roles(self) -> list[str]:
        return sorted(self.policy.roles.keys())

    def call(self, agent: InstantiatedAgent, op: str) -> Any:
        """Call through the kernel gate; raises KernelError on denial."""
        return self.kernel.syscall(agent.spec.name, agent.token, op)
