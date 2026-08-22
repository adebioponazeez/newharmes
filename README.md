# newharmes

This repository contains **ApexForge L12 Ultra — Anti-Gravity Terminus**, a
grounded 7-layer multi-agent kernel + meta-protocol + software factory
ecosystem.

**Start here:** [`anti-gravity-root/README.md`](anti-gravity-root/README.md)

```bash
cd anti-gravity-root
./scripts/init-anti-gravity.sh
python3 scripts/factory-orchestrator.py --jobs jobs.json
```

Key facts:
- 50/50 Python tests green, zero runtime dependencies.
- Rust kernel crate (`anti-gravity-root/kernel/`, std-only) validated in CI.
- Every claim checked against real sources — see
  [`anti-gravity-root/docs/GROUNDING-REPORT.md`](anti-gravity-root/docs/GROUNDING-REPORT.md).
- 22 measurable NFRs with gate tests —
  [`anti-gravity-root/docs/NFR-SPEC.md`](anti-gravity-root/docs/NFR-SPEC.md).
- Instrumented KPIs with real baselines —
  [`anti-gravity-root/docs/KPI-DASHBOARD.md`](anti-gravity-root/docs/KPI-DASHBOARD.md).

License: MIT (see `LICENSE`).
