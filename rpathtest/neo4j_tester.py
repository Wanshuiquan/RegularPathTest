"""Neo4j adaptation of the concat-oracle method.

Encoding (per user constraints — no alternation):
  our RPE atom  :T          ->  Cypher relationship type T
  our  :T*  (0+)            ->  [:T*0..]
  our  :T+  (1+)            ->  [:T*1..]
  our  :T?                  ->  [:T*0..1]
  our  :T{m,n}              ->  [:T*m..n]
  our  :T{n}                ->  [:T*n..n]
  our  :T{n,}               ->  [:T*n..]
  a sequence of atoms is a chain of variable-length relationships.

Since Cypher has no single-pattern regex-concatenation, the concat oracle is
only directly expressible when both halves use the SAME relationship type T:
  L1 = T^[a..b], L2 = T^[c..d]  =>  L = T^[a+c .. b+d]
and we compare the two formulations:
  combined:  MATCH (a)-[:T*(a+c)..(b+d)]->(c)
  split:     MATCH (a)-[:T*a..b]->(b)-[:T*c..d]->(c)

Neo4j variable-length patterns use TRAIL semantics (no repeated
relationships). Under trail semantics, decomposition holds: any T-trail of
total length in [a+c,b+d] can be split at an intermediate vertex into a
[a..b]-trail and a [c..d]-trail, so `combined ⊆ split` is guaranteed.
The reverse (composition) may fail (two trails can share an edge), which is
expected and NOT flagged. We therefore flag only:
    combined result NOT a subset of split result   (a real inconsistency)
plus record split ⊋ combined counts as expected trail artifacts.

Usage:
    python -m rpathtest.neo4j_tester --graphs 12 --per-graph 40 --seed 1
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from neo4j import GraphDatabase

from .graph import Graph, gen_graph_varied

REPO = Path(__file__).resolve().parent.parent
ALPHABET = ["a", "b", "c", "d", "e", "f"]
TYPE_MAP = {l: l.upper() for l in ALPHABET}   # rel type tokens A..F
URI = "bolt://localhost:7687"


def graph_to_cypher(graph: Graph, gid: int) -> str:
    """Return CREATE statements; node ids are namespaced by graph id."""
    parts = []
    for n in graph.nodes:
        parts.append(f"CREATE (:N{{id:'{gid}_{n}'}})")
    for s, d, lab in graph.edges:
        t = TYPE_MAP[lab]
        parts.append(
            f"MATCH (a:N{{id:'{gid}_{s}'}}),(b:N{{id:'{gid}_{d}'}})"
            f" CREATE (a)-[:{t}]->(b)")
    return "\n".join(parts)


def fmt_bounds(lo: int, hi: Optional[int]) -> str:
    """Neo4j variable-length bounds. ``*0..`` is the explicit zero-or-more."""
    if hi is None:
        return f"{lo}.."          # *0.. or *1.. or *2..
    return f"{lo}..{hi}"


class Neo4jTester:
    def __init__(self, uri: str = URI):
        self.driver = GraphDatabase.driver(uri, auth=None)

    def clear(self):
        with self.driver.session() as s:
            s.run("MATCH (n) DETACH DELETE n")

    def load(self, cypher: str):
        with self.driver.session() as s:
            for stmt in cypher.splitlines():
                if stmt.strip():
                    s.run(stmt)

    def reach(self, query: str) -> Set[Tuple[str, str]]:
        with self.driver.session() as s:
            out = set()
            for rec in s.run(query):
                out.add((rec["a"], rec["c"]))
            return out

    def close(self):
        self.driver.close()


def gen_cases(n_graphs: int, per_graph: int, seed: int,
              allow_zero: bool = True, allow_unbounded: bool = True):
    """Generate Neo4j same-type interval-concat cases.

    Returns (cases, {graph_id: Graph}) built with one deterministic RNG.
    """
    rng = random.Random(seed)
    cases = []
    graphs: Dict[int, Graph] = {}
    case_id = 0
    for gid in range(n_graphs):
        graph = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = graph
        if not graph.edge_types:
            continue
        for _ in range(per_graph):
            case_id += 1
            lab = rng.choice(graph.edge_types)
            T = TYPE_MAP[lab]
            lo1 = rng.randint(0 if allow_zero else 1, 2)
            lo2 = rng.randint(0 if allow_zero else 1, 2)
            hi1 = rng.randint(lo1, lo1 + 2)
            hi2 = rng.randint(lo2, lo2 + 2)
            unb1 = allow_unbounded and rng.random() < 0.2
            unb2 = allow_unbounded and rng.random() < 0.2
            if unb1:
                hi1 = None
            if unb2:
                hi2 = None
            # combined range
            clo = lo1 + lo2
            if hi1 is None or hi2 is None:
                chi = None
            else:
                chi = hi1 + hi2
            qc = (f"MATCH (a)-[:{T}*{fmt_bounds(clo, chi)}]->(c) "
                  "RETURN DISTINCT a.id AS a, c.id AS c")
            qs = (f"MATCH (a)-[:{T}*{fmt_bounds(lo1, hi1)}]->(b)"
                  f"-[:{T}*{fmt_bounds(lo2, hi2)}]->(c) "
                  "RETURN DISTINCT a.id AS a, c.id AS c")
            cases.append({
                "case_id": case_id, "graph_id": gid, "type": T,
                "lo1": lo1, "hi1": hi1, "lo2": lo2, "hi2": hi2,
                "combined_bounds": f"[{fmt_bounds(clo, chi)}]",
                "split_bounds": (f"[{fmt_bounds(lo1, hi1)}] then "
                                 f"[{fmt_bounds(lo2, hi2)}]"),
                "q_combined": qc, "q_split": qs,
            })
    return cases, graphs


def run_campaign(cases, graphs, out_csv: Path, out_dir: Path) -> int:
    tester = Neo4jTester()
    out_dir.mkdir(parents=True, exist_ok=True)
    by_graph: Dict[int, List[dict]] = {}
    for c in cases:
        by_graph.setdefault(c["graph_id"], []).append(c)
    rows = []
    try:
        for gid, group in by_graph.items():
            tester.clear()
            tester.load(graph_to_cypher(graphs[gid], gid))
            for c in group:
                sc = tester.reach(c["q_combined"])
                ss = tester.reach(c["q_split"])
                if not sc <= ss:
                    status = "combined_not_subset_split"
                    only_comb = sorted(sc - ss)
                    detail = (f"combined has {len(only_comb)} pairs split "
                              f"lacks, e.g. {only_comb[:6]}")
                    print(f"  [{c['case_id']}] {status}: {detail}")
                    (out_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({**c, "combined": sorted(sc),
                                    "split": sorted(ss),
                                    "detail": detail}, indent=1),
                        encoding="utf-8")
                elif ss - sc:
                    status = "ok_split_superset"
                    detail = f"split has {len(ss - sc)} extra (expected trail)"
                else:
                    status = "ok"
                    detail = ""
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "type": c["type"], "bounds": c["split_bounds"],
                             "status": status, "detail": detail})
    finally:
        tester.close()

    from collections import Counter
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "graph_id", "type",
                                          "bounds", "status", "detail"])
        w.writeheader()
        w.writerows(rows)
    counts = Counter(r["status"] for r in rows)
    print(f"\nran {len(rows)} cases -> {out_csv}")
    print("status counts:", dict(counts))
    return 0 if counts.get("combined_not_subset_split", 0) == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--graphs", type=int, default=12)
    ap.add_argument("--per-graph", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-zero", action="store_true")
    ap.add_argument("--no-unbounded", action="store_true")
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "neo4j" / "neo4j_results.csv")
    ap.add_argument("--mismatch-dir", type=Path,
                    default=REPO / "data" / "logs" / "neo4j" / "neo4j_mismatches")
    args = ap.parse_args()

    cases, graphs = gen_cases(args.graphs, args.per_graph, args.seed,
                              allow_zero=not args.no_zero,
                              allow_unbounded=not args.no_unbounded)
    print(f"generated {len(cases)} cases across {len(graphs)} graphs")
    return run_campaign(cases, graphs, args.out, args.mismatch_dir)


if __name__ == "__main__":
    sys.exit(main())
