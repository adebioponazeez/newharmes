#!/usr/bin/env bash
# ApexForge Anti-Gravity Terminus -- 7-layer ecosystem initializer (L12 mode).
# Idempotent: safe to re-run. Never deletes data; only creates missing dirs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "==> Initializing 7-layer structure under $ROOT"
mkdir -p \
  kernel/{core,drivers,modules,boot} \
  protocols/{base,orchestration,meta,verification} \
  factories/{codegen,agent_factory,meta_factory} \
  workspaces/{shared,project-specific,terminus-bridge,scale} \
  runtime research/{top-repos,validation-logs,knowledge} docs scripts tests observability

# Seed research manifest if absent (real snapshot data lives in research/top-repos/star-data.json)
if [[ ! -f research/top-repos/summary.json ]]; then
  python3 - <<'PY'
import json
from pathlib import Path
Path("research/top-repos/summary.json").write_text(json.dumps({
  "grounded_on": ["AIOS", "LangGraph", "CrewAI", "MetaGPT", "AutoGen",
                  "OpenAI Agents SDK", "MCP (AAIF)", "A2A", "Claude Code", "Codex"],
  "star_snapshot": "2026-08-22",
  "note": "All star counts live in star-data.json, fetched from the GitHub REST API.",
}, indent=2) + "\n")
PY
fi

# Policy fingerprint must be pinned on BOTH sides (Rust + Python parity test)
if command -v python3 >/dev/null 2>&1; then
  python3 scripts/sync-policy-fingerprint.py
fi

chmod +x scripts/*.sh scripts/*.py 2>/dev/null || true
chmod +x tests/run_all.py

echo "==> Running validation suite"
if command -v pytest >/dev/null 2>&1; then
  python3 -m pytest tests/ -q || python3 tests/run_all.py
else
  python3 tests/run_all.py
fi

echo
echo "✅ Full 7-layer L12 ecosystem initialized at $ROOT"
echo "   Next: python3 scripts/factory-orchestrator.py --jobs jobs.json"
