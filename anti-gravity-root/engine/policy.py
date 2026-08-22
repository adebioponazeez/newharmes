"""ApexForge Anti-Gravity kernel policy layer (Python reference engine).

The Rust kernel (kernel/src/policy.rs) parses the SAME file: kernel/policy.json.
policy.py exists so the semantics can be executed and tested in this environment
and so orchestration code shares one source of truth. Drift is a test failure
(see tests/test_policy_kernel.py::test_rust_python_policy_parity_contract).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

POLICY_PATH = Path(__file__).resolve().parent.parent / "kernel" / "policy.json"


class PolicyError(ValueError):
    """Raised when the policy file is malformed or a policy violation occurs."""


@dataclass(frozen=True)
class Budget:
    tokens: int
    cost_usd: float
    wall_ms: int


@dataclass(frozen=True)
class RolePolicy:
    name: str
    capabilities: frozenset[str]
    budget: Budget

    def grants(self, capability: str) -> bool:
        return capability in self.capabilities


@dataclass(frozen=True)
class LatencyClass:
    name: str
    priority: int
    max_ms: int
    description: str = ""


@dataclass(frozen=True)
class AlignmentRules:
    default: str
    allow: frozenset[str]
    deny: frozenset[str]

    def permits(self, op: str) -> bool:
        if op in self.deny:
            return False
        if self.default == "deny":
            return op in self.allow
        return True


@dataclass(frozen=True)
class Policy:
    schema_version: str
    id: str
    default_deny: bool
    capability_ttl_seconds: int
    max_retries: int
    retry_backoff_ms: tuple[int, ...]
    job_wall_ms: int
    enforce_latency: bool
    latency_classes: dict[str, LatencyClass]
    roles: dict[str, RolePolicy]
    alignment: AlignmentRules
    audit: dict[str, Any]
    secret_redaction: frozenset[str]
    raw: dict[str, Any] = field(repr=False, default=None)  # type: ignore[assignment]

    @classmethod
    def load(cls, path: Path | str = POLICY_PATH) -> "Policy":
        p = Path(path)
        if not p.exists():
            raise PolicyError(f"policy file not found: {p}")
        return cls.from_dict(json.loads(p.read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Policy":
        try:
            roles = {}
            for name, r in data["roles"].items():
                roles[name] = RolePolicy(
                    name=name,
                    capabilities=frozenset(r["capabilities"]),
                    budget=Budget(**r["budget"]),
                )
            latency = {
                k: LatencyClass(name=k, **v) for k, v in data["latency_classes"].items()
            }
            align = data["alignment_rules"]
            pol = cls(
                schema_version=data["schema_version"],
                id=data["id"],
                default_deny=bool(data["default_deny"]),
                capability_ttl_seconds=int(data["capability_ttl_seconds"]),
                max_retries=int(data["max_retries"]),
                retry_backoff_ms=tuple(int(x) for x in data["retry_backoff_ms"]),
                job_wall_ms=int(data.get("job_wall_ms", 1_200_000)),
                enforce_latency=bool(data.get("enforce_latency", True)),
                latency_classes=latency,
                roles=roles,
                alignment=AlignmentRules(
                    default=align["default"],
                    allow=frozenset(align["allow"]),
                    deny=frozenset(align["deny"]),
                ),
                audit=data["audit"],
                secret_redaction=frozenset(data["ids"]["secret_redaction"]),
                raw=data,
            )
        except (KeyError, TypeError) as exc:
            raise PolicyError(f"malformed policy: {exc}") from exc
        return pol

    def role(self, name: str) -> RolePolicy:
        if name not in self.roles:
            raise PolicyError(f"unknown role: {name}")
        return self.roles[name]

    def applies(self, role: str, op: str) -> tuple[bool, str]:
        """Default-deny decision for (role, operation).

        Returns (allowed, reason).  Order matters:
          1. blanket deny-list always wins,
          2. operation must pass the alignment gate,
          3. role must hold the matching capability grant.
        """
        if op in self.alignment.deny:
            return False, f"alignment deny-list: {op}"
        if not self.alignment.permits(op):
            return False, f"alignment default={self.alignment.default}: {op} not in allow-list"
        if not self.role(role).grants(op):
            return False, f"role '{role}' has no grant: {op}"
        return True, "granted"

    def budget_for(self, role: str) -> Budget:
        return self.role(role).budget

    def ttl_seconds(self) -> int:
        return self.capability_ttl_seconds

    def latency(self, name: str) -> LatencyClass:
        if name not in self.latency_classes:
            raise PolicyError(f"unknown latency class: {name}")
        return self.latency_classes[name]

    def fingerprint(self) -> str:
        """Canonical hash of the policy used for parity checks and contract pinning."""
        canonical = json.dumps(self.raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()[:16]


def default_policy() -> Policy:
    return Policy.load()
