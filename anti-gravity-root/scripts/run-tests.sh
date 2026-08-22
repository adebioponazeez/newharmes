#!/usr/bin/env bash
# Unified test entrypoint: Python reference engine + Rust kernel (when available).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
FAIL=0

echo "==> Python reference engine (stdlib, zero dependencies)"
if command -v pytest >/dev/null 2>&1; then
  python3 -m pytest tests/ -q || FAIL=1
else
  python3 tests/run_all.py || FAIL=1
fi

echo "==> Rust kernel"
if command -v cargo >/dev/null 2>&1; then
  (cd kernel && cargo test --quiet) || FAIL=1
else
  echo "    cargo not found - skipping (CI runs this on every push; see .github/workflows/ci.yml)"
fi

echo "==> Policy fingerprint parity (tree must stay clean)"
python3 scripts/sync-policy-fingerprint.py >/dev/null
if ! git -C "$ROOT/.." diff --quiet -- anti-gravity-root/kernel/src/policy.rs anti-gravity-root/tests/test_policy_kernel.py 2>/dev/null; then
  echo "    FAIL: policy fingerprint drift detected - commit the sync script output"
  FAIL=1
fi

exit $FAIL
