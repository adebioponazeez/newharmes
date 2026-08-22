"""Terminus control plane: human-review dashboard + HTTP API (stdlib only).

Layers the persistent EvolutionRegistry, TerminusBridge, KnowledgeStore and
Metrics behind a small HTTP service so a HUMAN can approve/reject protocol
evolution candidates after a run -- closing the NFR-GOV-01 loop with a real
review UI instead of an in-code gate.

Endpoints
  GET  /                          HTML dashboard (pending candidates, state)
  GET  /api/state                 JSON snapshot (registry/bridge/knowledge/metrics)
  GET  /api/evolution             JSON candidate ledger
  POST /api/evolution/<id>/review JSON {approve, reviewer, notes}  (human gate)
  GET  /.well-known/agent-card    A2A discovery endpoint (aggregate)
  GET  /agents/<role>             single A2A AgentCard

Security note: this is a local control plane. No secrets are served (metrics
and traces are redacted at the source); put it behind a reverse proxy / token
before exposing on a network.
"""
from __future__ import annotations

import html
import json
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any

from factories.codegen.mcp_backend import AgentCardDirectory
from observability.metrics import Metrics
from protocols.base.mcp_a2a import AgentCard
from protocols.meta.registry import EvolutionRegistry, RegistryError

MAX_BODY = 64 * 1024
VERSION = "0.5.0"


def _parse_url(path: str):
    import urllib.parse
    parsed = urllib.parse.urlparse(path)
    return parsed.path, urllib.parse.parse_qs(parsed.query)


class RateLimiter:
    """Sliding-window, per-client rate limit (simple, deterministic)."""

    def __init__(self, limit_per_min: int = 60) -> None:
        self.limit_per_min = max(1, limit_per_min)
        self._window = 60.0
        self._hits: dict[str, tuple[float, int]] = {}

    def allow(self, client_ip: str) -> bool:
        now = time.time()
        start, count = self._hits.get(client_ip, (now, 0))
        if now - start >= self._window:
            start, count = now, 0
        count += 1
        self._hits[client_ip] = (start, count)
        return count <= self.limit_per_min


class TerminusControl:
    def __init__(
        self,
        registry: EvolutionRegistry | None = None,
        bridge: Any = None,
        knowledge: Any = None,
        metrics: Metrics | None = None,
        agent_dir: Path | str | None = None,
        base_url: str | None = None,
        auth_token: str | None = None,
        rate_limit_per_min: int = 60,
    ) -> None:
        self.registry = registry or EvolutionRegistry()
        self.bridge = bridge
        self.knowledge = knowledge
        self.metrics = metrics or Metrics()
        self.base_url = base_url or os.environ.get("AG_BASE_URL", "http://localhost:8765")
        self.auth_token = auth_token or os.environ.get("AG_CONTROL_TOKEN")
        self.rate_limiter = RateLimiter(rate_limit_per_min)
        self.started_at = time.time()
        self.cards = AgentCardDirectory(base_url=self.base_url)
        self.cards.build()
        if agent_dir:
            self.cards.write(Path(agent_dir))

    # -- security ------------------------------------------------------------
    def _authorized(self, path: str, headers: dict[str, str]) -> bool:
        if self.auth_token is None:
            return True  # dev mode; production sets AG_CONTROL_TOKEN
        if not path.startswith("/api/"):
            return True  # dashboard read + discovery are public
        provided = (headers.get("Authorization", "") or "").removeprefix("Bearer ")
        import hmac
        return hmac.compare_digest(provided or "", self.auth_token)

    # -- router --------------------------------------------------------------
    def handle(self, method: str, path: str, query: dict[str, list[str]],
               body: bytes = b"", headers: dict[str, str] | None = None,
               client_ip: str = "local") -> tuple[int, dict[str, str], bytes]:
        path = path.split("?")[0].rstrip("/") or "/"
        headers = headers or {}
        # Liveness + metrics are unauthenticated (standard scrape contract).
        if method == "GET" and path == "/healthz":
            return self._json(200, {"status": "ok", "version": VERSION,
                                    "uptime_s": round(time.time() - self.started_at, 1),
                                    "registry": self.registry.stats()})
        if method == "GET" and path == "/metrics":
            return self._text(200, self.metrics.prometheus_text())
        if not self.rate_limiter.allow(client_ip):
            return self._json(429, {"error": "rate limit exceeded",
                                    "limit": self.rate_limiter.limit_per_min})
        if not self._authorized(path, headers):
            return self._json(401, {"error": "unauthorized: missing/invalid bearer token"})
        try:
            if method == "GET" and path == "/":
                return self._html(200, self.render_dashboard())
            if method == "GET" and path == "/api/state":
                return self._json(200, self.state())
            if method == "GET" and path == "/api/evolution":
                return self._json(200, {"candidates": [c.to_dict() for c in self.registry.all()],
                                        "stats": self.registry.stats()})
            if method == "POST" and path.startswith("/api/evolution/") and path.endswith("/review"):
                cand_id = path[len("/api/evolution/"):-len("/review")]
                return self._review(cand_id, body)
            if method == "GET" and path == "/.well-known/agent-card":
                return self._json(200, self._aggregate_card())
            if method == "GET" and path.startswith("/agents/"):
                role = path[len("/agents/"):]
                return self._json(200, self._get_card(role).to_dict())
            return self._json(404, {"error": f"no route: {method} {path}"})
        except RegistryError as exc:
            return self._json(400, {"error": str(exc)})
        except KeyError as exc:
            return self._json(404, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - control plane never 500s silently
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    # -- actions -------------------------------------------------------------
    def _review(self, candidate_id: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
        payload = self._parse_body(body)
        approve = bool(payload.get("approve", False))
        reviewer = str(payload.get("reviewer", "human-ui") or "human-ui")
        notes = str(payload.get("notes", ""))
        candidate = self.registry.review(candidate_id, approve,
                                         reviewer=reviewer, notes=notes)
        return self._json(200, {"updated": candidate.to_dict(),
                                "action": "ACTIVATED" if approve else "REJECTED"})

    # -- state ---------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        return {
            "ts": time.time(),
            "registry": self.registry.stats(),
            "bridge": self.bridge.ledger_state() if self.bridge else None,
            "knowledge": self.knowledge.stats() if self.knowledge else None,
            "metrics": self.metrics.snapshot(),
            "agent_cards": self.base_url,
        }

    # -- A2A cards -----------------------------------------------------------
    def _aggregate_card(self) -> dict[str, Any]:
        return {
            "protocolVersion": "0.3.0",
            "name": "anti-gravity-terminus",
            "description": "Terminus control plane aggregate agent card",
            "version": "0.4.0",
            "url": f"{self.base_url}/.well-known/agent-card",
            "capabilities": ("streaming",),
            "skills": [{"id": role, "name": card.name}
                       for role, card in self.cards._cards.items()],
        }

    def _get_card(self, role: str) -> AgentCard:
        if role == "terminus":
            return AgentCard(
                name="anti-gravity-terminus", description="Terminus orchestrator",
                version="0.4.0", url=f"{self.base_url}/agents/terminus")
        return self.cards.get(role)

    # -- dashboard -----------------------------------------------------------
    def render_dashboard(self) -> str:
        reg = self.registry.stats()
        rows = []
        for c in self.registry.all():
            badge = {"pending": "warn", "approved": "ok", "rejected": "bad"}[c.status]
            action = ""
            if c.status == "pending":
                action = (
                    f'<form method="post" action="/api/evolution/{c.candidate_id}/review" '
                    f'class="inline">'
                    f'<input type="hidden" name="approve" value="1">'
                    f'<input type="hidden" name="reviewer" value="human-ui">'
                    f'<button class="ok">Approve</button></form>'
                    f'<form method="post" action="/api/evolution/{c.candidate_id}/review" '
                    f'class="inline">'
                    f'<input type="hidden" name="approve" value="0">'
                    f'<input type="hidden" name="reviewer" value="human-ui">'
                    f'<button class="bad">Reject</button></form>'
                )
            rows.append(
                f"<tr><td class='mono'>{html.escape(c.candidate_id)}</td>"
                f"<td>{html.escape(c.label)}</td><td>{html.escape(c.source)}</td>"
                f"<td class='mono'>{c.blueprint_hash}</td>"
                f"<td><span class='badge {badge}'>{c.status}</span></td>"
                f"<td>{html.escape(c.reviewer or '')}</td><td>{action}</td></tr>")
        bridge = self.bridge.ledger_state() if self.bridge else {"workspaces": 0, "conflicts": 0}
        km = (self.knowledge.stats() if self.knowledge else {"entries": 0})
        return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Terminus Control Plane</title>
<style>
 body{{font-family:system-ui,sans-serif;margin:2rem;color:#e8e8e8;background:#14161a}}
 h1{{color:#8ab4ff}} a{{color:#8ab4ff}}
 table{{border-collapse:collapse;width:100%}} th,td{{border:1px solid #2a2d33;
  padding:.45rem .7rem;text-align:left;font-size:.9rem}}
 .mono{{font-family:ui-monospace,monospace;font-size:.82rem}}
 .badge{{padding:.15rem .5rem;border-radius:4px;font-size:.78rem}}
 .ok{{background:#1e5c3a;color:#d4ffe4}} .bad{{background:#6d2b2b;color:#ffd7d7}}
 .warn{{background:#5c4a1e;color:#fff0c2}}
 .cards{{display:flex;gap:1.5rem;flex-wrap:wrap}} .card{{background:#1c1f24;
  border:1px solid #2a2d33;border-radius:8px;padding:1rem 1.4rem;min-width:14rem}}
 .inline{{display:inline}} button{{margin:.15rem;padding:.3rem .8rem;border-radius:5px;
  border:0;cursor:pointer}} .ok{{background:#2f9e5f;color:#fff}} .bad{{background:#c0504d;color:#fff}}
</style></head><body>
<h1>⚡ Terminus Control Plane</h1>
<div class="cards">
 <div class="card"><b>Evolution registry</b><br>pending {reg['pending']} ·
  approved {reg['approved']} · rejected {reg['rejected']} · total {reg['total']}</div>
 <div class="card"><b>Workspaces</b><br>{bridge['workspaces']} published ·
  {bridge['conflicts']} conflicts</div>
 <div class="card"><b>Knowledge base</b><br>{km.get('entries', 0)} entries ·
  <a href="/api/state">API state</a></div>
 <div class="card"><b>Agent discovery</b><br><a href="/.well-known/agent-card">A2A card</a></div>
</div>
<h2>Evolution candidates (human review gate)</h2>
<table><tr><th>ID</th><th>Label</th><th>Source</th><th>Blueprint hash</th>
<th>Status</th><th>Reviewer</th><th>Action</th></tr>{''.join(rows)}</table>
<p style="color:#9aa">No candidate is ever activated without the explicit
Approve action above (NFR-GOV-01 / NFR-REL-05).</p>
</body></html>"""

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _parse_body(body: bytes) -> dict[str, Any]:
        if not body:
            return {}
        text = body.decode("utf-8", errors="replace")
        if text.lstrip().startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {}
        return {k: v[0] for k, v in urllib.parse.parse_qs(text).items()}

    @staticmethod
    def _json(status: int, payload: Any) -> tuple[int, dict[str, str], bytes]:
        body = json.dumps(payload).encode("utf-8")
        return status, {"Content-Type": "application/json"}, body

    @staticmethod
    def _html(status: int, content: str) -> tuple[int, dict[str, str], bytes]:
        return status, {"Content-Type": "text/html; charset=utf-8"}, content.encode("utf-8")

    @staticmethod
    def _text(status: int, content: str) -> tuple[int, dict[str, str], bytes]:
        return (status,
                {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"},
                content.encode("utf-8"))


def serve_control(port: int, host: str = "0.0.0.0",
                  control: TerminusControl | None = None) -> int:
    """Run the control plane HTTP server (blocking).  Stdlib only."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    control = control or _default_control()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            path, query = _parse_url(self.path)
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(min(length, MAX_BODY)) if length else b""
            status, headers, payload = control.handle(
                self.command, path, query, body,
                headers=dict(self.headers.items()),
                client_ip=self.client_address[0])
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._handle()

        def do_POST(self) -> None:  # noqa: N802
            self._handle()

        def log_message(self, fmt: str, *args):  # noqa: N802
            print(f"[http] {self.client_address[0]} {fmt % args}")

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Terminus control plane: http://{host}:{server.server_port}/")
    print(f"  dashboard     http://{host}:{server.server_port}/")
    print(f"  api state     http://{host}:{server.server_port}/api/state")
    print(f"  a2a discovery http://{host}:{server.server_port}/.well-known/agent-card")
    # Graceful shutdown on SIGINT/SIGTERM (production lifecycle check requires
    # exit 0, not a signal kill).
    import signal as _signal

    def _graceful(signum, frame):  # noqa: ARG001
        raise SystemExit(0)

    for sig in (_signal.SIGTERM, _signal.SIGINT):
        try:
            _signal.signal(sig, _graceful)
        except (ValueError, OSError):
            pass  # non-main thread or unsupported platform
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        print("\nshutting down")
    finally:
        server.server_close()
    return 0


def _default_control() -> TerminusControl:
    """Load control-plane state from config (env) + the default workspace layout."""
    from engine.config import ConfigError, Config
    from engine.knowledge import KnowledgeStore
    from factories.meta_factory.terminus_bridge import TerminusBridge
    from observability.metrics import Metrics

    try:
        cfg = Config.load()
    except ConfigError as exc:
        raise SystemExit(f"configuration error: {exc}") from exc
    root = cfg.root
    bridge_root = root / "workspaces" / "terminus-bridge"
    return TerminusControl(
        registry=EvolutionRegistry(bridge_root / "evolution-ledger.json"),
        bridge=TerminusBridge(root=bridge_root),
        knowledge=KnowledgeStore(path=cfg.root / "research" / "knowledge" / "kb.jsonl"),
        metrics=Metrics(),
        agent_dir=bridge_root / ".well-known",
        auth_token=cfg.control_token,
        rate_limit_per_min=cfg.control_rate_limit_per_min,
    )
