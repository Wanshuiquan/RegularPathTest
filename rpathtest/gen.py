"""Generate random oracle test cases (CLI).

Examples:
    python -m rpathtest.gen --seed 1 --graphs 12 --per-graph 30
    python -m rpathtest.gen --selftest-only --seed 7 --cases 2000
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cases import cases_to_jsonl, diversity_summary, gen_cases

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ALPHABET = ["a", "b", "c", "d", "e", "f"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--graphs", type=int, default=12)
    ap.add_argument("--per-graph", type=int, default=30)
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--alphabet", default=",".join(DEFAULT_ALPHABET))
    ap.add_argument("--no-inverse", action="store_true",
                    help="do not generate ^ inverse atoms")
    ap.add_argument("--eps-fraction", type=float, default=0.0,
                    help="fraction of halves allowed to be nullable-leading "
                         "(epsilon-aware corpus; default 0 = clean only)")
    ap.add_argument("--l1-nullable-frac", type=float, default=0.0,
                    help="fraction of cases where L1 may be nullable as a "
                         "whole (free-start pattern; triggers Bug-2 class)")
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "mdb" / "cases.jsonl")
    ap.add_argument("--report", type=Path,
                    default=REPO / "data" / "logs" / "mdb" / "cases_report.json")
    ap.add_argument("--selftest-only", action="store_true",
                    help="only validate the concat oracle on random cases")
    args = ap.parse_args(argv)

    alphabet = [x for x in args.alphabet.split(",") if x]

    if args.selftest_only:
        # many random cases, offline oracle validation (no engine needed)
        cases = gen_cases(n_graphs=args.graphs,
                          cases_per_graph=args.per_graph,
                          alphabet=alphabet, seed=args.seed,
                          max_depth=args.max_depth,
                          allow_inverse=not args.no_inverse,
                          eps_fraction=args.eps_fraction,
                          l1_nullable_frac=args.l1_nullable_frac)
        bad = [c for c in cases if not c.oracle_ok]
        print(f"selftest: {len(cases)} cases, "
              f"{len(bad)} reference-oracle violations")
        for c in bad[:5]:
            print("  case", c.case_id, c.note[:200])
        return 1 if bad else 0

    cases = gen_cases(n_graphs=args.graphs,
                      cases_per_graph=args.per_graph,
                      alphabet=alphabet, seed=args.seed,
                      max_depth=args.max_depth,
                      allow_inverse=not args.no_inverse,
                      eps_fraction=args.eps_fraction,
                      l1_nullable_frac=args.l1_nullable_frac)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    cases_to_jsonl(cases, str(args.out))
    summary = diversity_summary(cases)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(summary, indent=2) + "\n",
                           encoding="utf-8")

    print(f"wrote {len(cases)} cases -> {args.out}")
    print(f"diversity: {json.dumps(summary, indent=2)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
