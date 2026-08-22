#!/usr/bin/env python3
"""Serve the Terminus control plane (human-review dashboard).

Thin CLI over `factories.meta_factory.terminus_http.serve_control`; use either
this script or `python3 scripts/factory-orchestrator.py --serve --port 8765`.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factories.meta_factory.terminus_http import serve_control  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Terminus control plane")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    return serve_control(args.port, args.host)


if __name__ == "__main__":
    raise SystemExit(main())
