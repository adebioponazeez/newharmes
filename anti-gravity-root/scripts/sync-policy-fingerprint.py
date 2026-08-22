#!/usr/bin/env python3
"""Keep kernel/policy.json fingerprints in lockstep across Rust + Python.

Writes:
  * kernel/src/policy.rs  POLICY_FINGERPRINT constant
  * tests/test_policy_kernel.py parity expectation

Run after editing kernel/policy.json:  python3 scripts/sync-policy-fingerprint.py
CI re-runs it and fails if the tree is dirty (drift = broken single source of truth).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.policy import default_policy  # noqa: E402


def main() -> int:
    fp = default_policy().fingerprint()
    rust = ROOT / "kernel" / "src" / "policy.rs"
    if rust.exists():
        text = rust.read_text(encoding="utf-8")
        new = re.sub(
            r'(pub const POLICY_FINGERPRINT: &str = ")[0-9a-f]{16}(";)',
            rf"\g<1>{fp}\g<2>",
            text,
        )
        if new != text:
            rust.write_text(new, encoding="utf-8")
            print(f"updated {rust.relative_to(ROOT)}")
    test = ROOT / "tests" / "test_policy_kernel.py"
    text = test.read_text(encoding="utf-8")
    new = re.sub(
        r'"([0-9a-f]{16})",\n(\s+)p\.fingerprint\(\)',
        lambda m: f'"{fp}",\n{m.group(2)}p.fingerprint()',
        text,
    )
    test.write_text(new, encoding="utf-8")
    print(f"updated {test.relative_to(ROOT)}")
    print(f"POLICY_FINGERPRINT={fp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
