#!/usr/bin/env python3
"""Zero-dependency test runner (works with or without pytest installed).

Usage:
    python3 tests/run_all.py [pattern]

Same semantics as pytest for this suite: discovers test_* functions in
tests/test_*.py, runs them, prints a summary, exits 0/1.  Having a stdlib
runner guarantees the ecosystem is plug-and-play on a bare Python 3.9+ box.
"""
from __future__ import annotations

import importlib.util
import inspect
import re
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # anti-gravity-root

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


def discover(pattern: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(HERE.glob("test_*.py")):
        mod_name = path.stem
        spec = importlib.util.spec_from_file_location(mod_name, path)
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        for name, fn in sorted(vars(mod).items()):
            if name.startswith("test_") and callable(fn) and pattern in name:
                found.append((mod_name, name))
    return found


def main(argv: list[str]) -> int:
    pattern = argv[1] if len(argv) > 1 else ""
    tests = discover(pattern)
    if not tests:
        print(f"no tests matched {pattern!r}")
        return 2
    results = {PASS: 0, FAIL: 0, SKIP: 0}
    failures: list[tuple[str, str, str]] = []
    t0 = time.time()
    for mod_name, fn_name in tests:
        fn = getattr(sys.modules[mod_name], fn_name)
        try:
            fn()
            results[PASS] += 1
            print(f"PASS {mod_name}::{fn_name}")
        except Exception as exc:  # noqa: BLE001
            results[FAIL] += 1
            failures.append((mod_name, fn_name, traceback.format_exc()))
            print(f"FAIL {mod_name}::{fn_name}: {exc}")
    print("-" * 72)
    print(f"{results[PASS]} passed, {results[FAIL]} failed in {time.time() - t0:.2f}s")
    for mod_name, fn_name, tb in failures:
        print(f"\n=== {mod_name}::{fn_name} ===\n{tb}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
