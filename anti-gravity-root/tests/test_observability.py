"""NFR validation: secret redaction, histogram percentiles, trace integrity."""
from __future__ import annotations

from observability.metrics import Metrics
from observability.traces import Tracer


def test_secrets_redacted_from_traces():
    t = Tracer(redact_keys=frozenset({"token", "api_key"}))
    t.emit("test.event", token="super-secret", api_key="abc", nested={"token": "xyz"},
           visible="keep")
    assert t.events[0]["token"] == "***REDACTED***"
    assert t.events[0]["api_key"] == "***REDACTED***"
    assert t.events[0]["nested"]["token"] == "***REDACTED***"
    assert t.events[0]["visible"] == "keep"


def test_events_are_append_only():
    t = Tracer()
    a = t.emit("a")
    b = t.emit("b")
    assert t.events == [a, b]
    assert b["trace_id"] != a["trace_id"]


def test_histogram_percentiles():
    m = Metrics()
    for i in range(100):
        m.observe("lat", i)
    snap = m.snapshot()["histogram:lat"]
    assert snap["count"] == 100
    assert snap["mean"] == 49.5
    assert snap["p50"] == 49.0
    assert snap["p95"] == 94.0
    assert snap["max"] == 99.0


def test_counters_and_gauges():
    m = Metrics()
    m.inc("jobs", labels={"status": "merged"})
    m.inc("jobs", labels={"status": "merged"})
    m.set_gauge("busy", 3.0)
    snap = m.snapshot()
    assert snap["counter:jobs{status=merged}"] == 2
    assert snap["gauge:busy"] == 3.0
