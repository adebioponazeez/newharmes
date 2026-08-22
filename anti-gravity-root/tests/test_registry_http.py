"""L4/L7: persistent evolution registry + Terminus HTTP control plane."""
from __future__ import annotations

import http.server
import json
import threading
import urllib.request
from pathlib import Path

from _util import raises, workspace
from engine.knowledge import KnowledgeStore
from factories.meta_factory.terminus_http import TerminusControl
from protocols.meta.meta_protocol import MetaProtocol
from protocols.meta.registry import EvolutionRegistry, RegistryError
from protocols.verification.contracts import BehavioralContract


def _meta(seed: str = "alpha") -> MetaProtocol:
    meta = MetaProtocol()
    meta.register_contract("coder", BehavioralContract(
        role="coder", preconditions=(), postconditions=({"op": "eq", "path": "ok", "value": True},)))
    meta.evolve({"success": True, "source": seed, "observation": seed * 4})
    return meta


def _registry(tmp: Path) -> EvolutionRegistry:
    return EvolutionRegistry(path=tmp / "evolution-ledger.json")


# -- registry ----------------------------------------------------------------
def test_register_persists_across_instances_and_carries_blueprint():
    with workspace(Path(".")) as tmp:
        reg = _registry(tmp)
        meta = _meta("persist")
        cand = reg.propose(meta, label="v1", source="test")
        assert cand.status == "pending"
        assert cand.blueprint_hash == meta.distill().hash
        assert cand.blueprint["contracts"]["coder"]["role"] == "coder"
        # reload -> candidate survives restart
        reg2 = _registry(tmp)
        assert reg2.get(cand.candidate_id).status == "pending"


def test_review_and_apply_only_approved():
    with workspace(Path(".")) as tmp:
        reg = _registry(tmp)
        cand = reg.propose(_meta("apply"), label="v1")
        # first decision succeeds; a second decision is rejected
        reg.review(cand.candidate_id, False, reviewer="first")
        with raises(RegistryError, match="already decided"):
            reg.review(cand.candidate_id, True, reviewer="human", notes="ok")
        assert reg.get(cand.candidate_id).status == "rejected"
        # rejected candidates can never be applied
        with raises(RegistryError, match="only approved"):
            reg.apply(cand.candidate_id, MetaProtocol())
        # a separately approved candidate applies cleanly
        approved = reg.propose(_meta("fine"), label="v2")
        reg.review(approved.candidate_id, True, reviewer="human", notes="ok")
        assert reg.get(approved.candidate_id).status == "approved"
        target = MetaProtocol()
        restored = reg.apply(approved.candidate_id, target)
        assert restored == approved.blueprint_hash
        assert target.contracts["coder"].role == "coder"


def test_apply_rejected_or_pending_is_forbidden():
    with workspace(Path(".")) as tmp:
        reg = _registry(tmp)
        rejected = reg.propose(_meta("r"), label="v1")
        reg.review(rejected.candidate_id, False)
        pending = reg.propose(_meta("p"), label="v2")
        for cand in (rejected, pending):
            with raises(RegistryError, match="only approved"):
                reg.apply(cand.candidate_id, MetaProtocol())


def test_gate_mirrors_decisions_into_registry():
    with workspace(Path(".")) as tmp:
        from protocols.meta.evolution import ProtocolEvolutionGate
        reg = _registry(tmp)
        meta = _meta("gate")
        gate = ProtocolEvolutionGate(meta=meta, registry=reg)
        cand = gate.propose(label="v1")
        gate.review(cand.candidate_id, approve=True, reviewer="human")
        ledgers = reg.all()
        assert len(ledgers) == 1
        assert ledgers[0].status == "approved"
        assert ledgers[0].blueprint_hash == cand.blueprint_hash


# -- TerminusControl ----------------------------------------------------------
def _control(tmp: Path) -> TerminusControl:
    reg = _registry(tmp)
    reg.propose(_meta("dash"), label="dashboard-v1", source="meta-factory:run-1")
    return TerminusControl(registry=reg, knowledge=KnowledgeStore(),
                           agent_dir=tmp / ".well-known")


def test_dashboard_and_state_routes():
    with workspace(Path(".")) as tmp:
        control = _control(tmp)
        status, headers, body = control.handle("GET", "/", {}, b"")
        assert status == 200
        assert b"Terminus Control Plane" in body
        assert b"dashboard-v1" in body
        status, _, body = control.handle("GET", "/api/state", {}, b"")
        state = json.loads(body)
        assert state["registry"]["pending"] == 1
        assert state["agent_cards"]
        status, _, body = control.handle("GET", "/api/evolution", {}, b"")
        assert "candidates" in json.loads(body)


def test_review_via_http_route():
    with workspace(Path(".")) as tmp:
        control = _control(tmp)
        cand = control.registry.all()[0]
        payload = json.dumps({"approve": True, "reviewer": "human-ui",
                              "notes": "looks safe"}).encode()
        status, _, body = control.handle(
            "POST", f"/api/evolution/{cand.candidate_id}/review", {}, payload)
        assert status == 200
        data = json.loads(body)
        assert data["action"] == "ACTIVATED"
        assert control.registry.get(cand.candidate_id).status == "approved"
        # re-review -> 400
        status, _, _ = control.handle(
            "POST", f"/api/evolution/{cand.candidate_id}/review", {}, payload)
        assert status == 400
        # apply the approved candidate works
        target = MetaProtocol()
        assert control.registry.apply(cand.candidate_id, target) == cand.blueprint_hash


def test_a2a_discovery_endpoints():
    with workspace(Path(".")) as tmp:
        control = _control(tmp)
        status, _, body = control.handle("GET", "/.well-known/agent-card", {}, b"")
        assert status == 200
        card = json.loads(body)
        assert card["protocolVersion"] == "0.3.0"
        assert any(s["id"] == "coder" for s in card["skills"])
        status, _, body = control.handle("GET", "/agents/verifier", {}, b"")
        assert json.loads(body)["name"] == "Verifier"


def test_unknown_route_and_bad_review_404():
    with workspace(Path(".")) as tmp:
        control = _control(tmp)
        assert control.handle("GET", "/nope", {}, b"")[0] == 404
        assert control.handle("GET", "/agents/ghost", {}, b"")[0] == 404
        assert control.handle("POST", "/api/evolution/ghost/review", {},
                              b'{"approve":true}')[0] == 400


def test_full_http_smoke_via_real_socket():
    with workspace(Path(".")) as tmp:
        control = _control(tmp)
        candidates = control.registry.all()

        class Handler(http.server.BaseHTTPRequestHandler):
            def _serve(self):
                parsed = __import__("urllib.parse", fromlist=["urlparse"]).urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length else b""
                status, headers, payload = control.handle(
                    self.command, parsed.path,
                    __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(parsed.query),
                    body)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _serve
            def log_message(self, fmt, *args):  # noqa: N802
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                assert b"Terminus Control Plane" in resp.read()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/evolution/{candidates[0].candidate_id}/review",
                data=json.dumps({"approve": True, "reviewer": "socket"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert json.loads(resp.read())["action"] == "ACTIVATED"
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/.well-known/agent-card", timeout=5) as resp:
                assert json.loads(resp.read())["protocolVersion"] == "0.3.0"
        finally:
            server.shutdown()
            server.server_close()
