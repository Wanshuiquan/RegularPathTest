"""Generate random oracle test cases for the graph-path-engine study.

Each test case is built around the concat oracle (see copilot-work/plan.md and
note.md):

    if  (?a)=[L1]=>(?b)  and  (?b)=[L2]=>(?c)   then  (?a)=[L1/L2]=>(?c)

i.e.  R(L1) o R(L2) == R(L1/L2)   (composition of ANY-WALKS reachability).

A case contains:
  * a random directed edge-labeled graph (QM format for MillenniumDB),
  * two "clean" random RPE halves L1, L2 (min length >= 1, leading concrete
    labels) and the combined L = L1/L2,
  * the two equivalent MQL queries (split join vs. combined path),
  * the exact reference reachability sets R(L1), R(L2), R(L) computed with our
    own NFA evaluator, plus a self-check that the oracle identity holds.

Output: JSONL file with one object per case. Cases are grouped by graph so the
runner can import/start a DB once per graph.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from typing import Dict, List, Sequence

from .graph import Graph, gen_graph_varied
from .ref import compose, fmt_pairs, reachability_pairs
from .rpe import (
    RPE, Seq, Opt, gen_clean_half, gen_expr, min_len, random_expr_stats,
    to_mql, leading_nonnullable,
)


@dataclass
class TestCase:
    graph_id: int
    case_id: int
    graph: Graph
    l1: RPE
    l2: RPE
    # reference results
    r1: set = field(default_factory=set)
    r2: set = field(default_factory=set)
    r: set = field(default_factory=set)
    oracle_ok: bool = True      # R1 o R2 == R (validated offline)
    note: str = ""

    @property
    def l1_mql(self) -> str:
        return to_mql(self.l1)

    @property
    def l2_mql(self) -> str:
        return to_mql(self.l2)

    @property
    def l_mql(self) -> str:
        return to_mql(Seq([self.l1, self.l2]))

    @property
    def q_combined(self) -> str:
        return (f"MATCH (?a)=[{self.l_mql}]=>(?c) "
                f"RETURN DISTINCT ?a,?c")

    @property
    def q_split(self) -> str:
        return (f"MATCH (?a)=[{self.l1_mql}]=>(?b), "
                f"(?b)=[{self.l2_mql}]=>(?c) "
                f"RETURN DISTINCT ?a,?c")


def pick_alphabet_for(graph: Graph, full: Sequence[str], rng: random.Random):
    """Mix labels that actually appear in the graph with labels that do not,
    so some queries have results and others legitimately return none."""
    used = set(graph.edge_types)
    unused = [a for a in full if a not in used]
    base = list(used) if used else list(full)
    n_extra = min(len(unused), rng.randint(0, 2))
    extra = rng.sample(unused, n_extra) if unused else []
    return base + extra


def gen_cases(
    n_graphs: int,
    cases_per_graph: int,
    alphabet: Sequence[str],
    seed: int,
    max_depth: int = 3,
    allow_inverse: bool = True,
    eps_fraction: float = 0.0,
    l1_nullable_frac: float = 0.0,
) -> List[TestCase]:
    """Generate oracle test cases.

    ``eps_fraction`` in (0,1] enables "epsilon-aware" cases: each half is made
    nullable-leading with that probability (min_len >= 1 but the first symbol
    is not forced).

    ``l1_nullable_frac`` in (0,1] makes the *first* half (the free-start
    pattern of the split query) an arbitrary expression that may be nullable
    as a whole (min_len == 0), while L2 stays clean. L = L1/L2 then has
    min_len >= 1, so the single combined automaton query is exact, while the
    split query is expected to be incomplete when L1 is whole-nullable (Bug 2).
    """
    rng = random.Random(seed)
    cases: List[TestCase] = []
    case_id = 0
    for gid in range(n_graphs):
        graph = gen_graph_varied(rng, alphabet)
        for _ in range(cases_per_graph):
            case_id += 1
            alpha = pick_alphabet_for(graph, alphabet, rng)
            depth1 = rng.randint(1, max_depth)
            depth2 = rng.randint(1, max_depth)
            if rng.random() < l1_nullable_frac:
                # L1 free-start pattern that may match the empty word as a
                # whole (triggers the Bug-2 incompleteness class). Bias toward
                # guaranteed-nullable forms so the corpus actually exercises it.
                if rng.random() < 0.6:
                    base = gen_clean_half(alpha, depth1, rng, allow_inverse,
                                          allow_nullable_leading=False)
                    l1 = Opt(base)
                else:
                    l1 = gen_expr(alpha, depth1, rng, allow_inverse)
                nl1 = True
            else:
                nl1 = rng.random() < eps_fraction
                l1 = gen_clean_half(alpha, depth1, rng, allow_inverse,
                                    allow_nullable_leading=nl1)
            nl2 = rng.random() < eps_fraction
            l2 = gen_clean_half(alpha, depth2, rng, allow_inverse,
                                allow_nullable_leading=nl2)
            assert min_len(l2) >= 1, "bad L2 half"
            assert min_len(Seq([l1, l2])) >= 1, "L must be non-empty"

            r1 = reachability_pairs(graph, l1)
            r2 = reachability_pairs(graph, l2)
            r = reachability_pairs(graph, Seq([l1, l2]))
            composed = compose(r1, r2)
            oracle_ok = composed == r
            note = ""
            if not oracle_ok:
                note = ("REF-ORACLE-VIOLATION "
                        + fmt_pairs(r ^ composed))
            cases.append(TestCase(
                graph_id=gid, case_id=case_id, graph=graph,
                l1=l1, l2=l2, r1=r1, r2=r2, r=r, oracle_ok=oracle_ok,
                note=note))
    return cases


def _set_to_sorted(v) -> List[str]:
    return sorted(f"{a},{b}" for a, b in v)


def cases_to_jsonl(cases: Sequence[TestCase], path: str) -> None:
    by_graph: Dict[int, List[TestCase]] = {}
    for c in cases:
        by_graph.setdefault(c.graph_id, []).append(c)

    with open(path, "w", encoding="utf-8") as f:
        for gid, group in by_graph.items():
            g = group[0].graph
            rec = {
                "graph_id": gid,
                "qm": g.to_qm(),
                "nodes": g.nodes,
                "alphabet": g.edge_types,
                "cases": [
                    {
                        "case_id": c.case_id,
                        "l1_mql": c.l1_mql,
                        "l2_mql": c.l2_mql,
                        "l_mql": c.l_mql,
                        "q_combined": c.q_combined,
                        "q_split": c.q_split,
                        "l1_nl": not leading_nonnullable(c.l1),
                        "l2_nl": not leading_nonnullable(c.l2),
                        "ref_r1": _set_to_sorted(c.r1),
                        "ref_r2": _set_to_sorted(c.r2),
                        "ref_r": _set_to_sorted(c.r),
                        "oracle_ok": c.oracle_ok,
                        "note": c.note,
                        "stats_l1": random_expr_stats(c.l1),
                        "stats_l2": random_expr_stats(c.l2),
                    }
                    for c in group
                ],
            }
            f.write(json.dumps(rec) + "\n")


def diversity_summary(cases: Sequence[TestCase]) -> dict:
    """Aggregate stats to demonstrate that cases are "random enough"."""
    total = {"atom": 0, "seq": 0, "alt": 0, "star": 0, "plus": 0,
             "opt": 0, "rep": 0, "inverse": 0}
    n_cases = len(cases)
    for c in cases:
        for k in total:
            total[k] += random_expr_stats(c.l1).get(k, 0)
            total[k] += random_expr_stats(c.l2).get(k, 0)
    return {
        "n_cases": n_cases,
        "n_graphs": len({c.graph_id for c in cases}),
        "operator_occurrences": total,
        "avg_per_half": {k: round(v / (2 * n_cases), 2) for k, v in total.items()},
        "n_cases_with_results_r": sum(1 for c in cases if c.r),
        "n_cases_with_results_split": sum(1 for c in cases if compose(c.r1, c.r2)),
        "n_oracle_violations": sum(1 for c in cases if not c.oracle_ok),
    }
