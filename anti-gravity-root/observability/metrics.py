"""Deterministic metrics: counters, gauges, latency histograms (p50/p95/p99)."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any


class Metrics:
    def __init__(self) -> None:
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(list)

    @staticmethod
    def _key(name: str, labels: dict[str, str] | None) -> tuple[str, tuple[tuple[str, str], ...]]:
        labels = labels or {}
        return name, tuple(sorted(labels.items()))

    def inc(self, name: str, value: int = 1, labels: dict[str, str] | None = None) -> None:
        self._counters[self._key(name, labels)] += value

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        self._gauges[self._key(name, labels)] = value

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        self._histograms[self._key(name, labels)].append(float(value))

    @staticmethod
    def _percentile(sorted_values: list[float], p: float) -> float:
        if not sorted_values:
            return 0.0
        idx = max(0, min(len(sorted_values) - 1, math.ceil(p * len(sorted_values)) - 1))
        return sorted_values[idx]

    @staticmethod
    def _snapshot_key(kind: str, name: str,
                      labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return f"{kind}:{name}"
        suffix = ",".join(f"{k}={v}" for k, v in labels)
        return f"{kind}:{name}{{{suffix}}}"

    @staticmethod
    def _prom_labels(labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return ""
        return "{" + ",".join(f'{k}="{v}"' for k, v in labels) + "}"

    def prometheus_text(self) -> str:
        """Prometheus text exposition format (scrapeable by any collector)."""
        lines: list[str] = ["# TYPE ag_counters_total counter"]
        for (name, labels), value in sorted(self._counters.items()):
            line = name.replace(":", "_").replace(".", "_")
            if not line.startswith("ag_"):
                line = "ag_" + line
            lines.append(f"{line}_total{self._prom_labels(labels)} {value}")
        lines.append("# TYPE ag_gauges gauge")
        for (name, labels), value in sorted(self._gauges.items()):
            line = name.replace(":", "_").replace(".", "_")
            if not line.startswith("ag_"):
                line = "ag_" + line
            lines.append(f"{line}{self._prom_labels(labels)} {value}")
        lines.append("# TYPE ag_histograms summary")
        for (name, labels), values in sorted(self._histograms.items()):
            s = sorted(values)
            base = name.replace(":", "_").replace(".", "_")
            if not base.startswith("ag_"):
                base = "ag_" + base
            count = len(s)
            total = sum(s)
            lines.append(f"{base}_count{self._prom_labels(labels)} {count}")
            lines.append(f"{base}_sum{self._prom_labels(labels)} {total:.3f}")
            for quantile, p in (("0.5", 0.50), ("0.95", 0.95), ("0.99", 0.99)):
                value = self._percentile(s, p)
                qlabels = self._prom_labels(labels + (("quantile", quantile),))
                lines.append(f"{base}{qlabels} {value:.3f}")
        return "\n".join(lines) + "\n"

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for (name, labels), value in sorted(self._counters.items()):
            out[self._snapshot_key("counter", name, labels)] = value
        for (name, labels), value in sorted(self._gauges.items()):
            out[self._snapshot_key("gauge", name, labels)] = round(value, 4)
        for (name, labels), values in sorted(self._histograms.items()):
            s = sorted(values)
            out[self._snapshot_key("histogram", name, labels)] = {
                "count": len(s),
                "mean": round(sum(s) / len(s), 3) if s else 0.0,
                "p50": round(self._percentile(s, 0.50), 3),
                "p95": round(self._percentile(s, 0.95), 3),
                "p99": round(self._percentile(s, 0.99), 3),
                "max": round(s[-1], 3) if s else 0.0,
            }
        return out
