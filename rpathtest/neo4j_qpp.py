"""Neo4j QPP + multi-type chain campaign.

Encodes languages L = T1^[a..b] · T2^[c..d] · ... (bounded repetitions of
single relationship types, NO alternation) in BOTH Neo4j features:
  * variable-length chain:  (a)-[:T1*a..b]->(x)-[:T2*c..d]->(c)
  * quantified path pattern: (a) (()-[:T1]->()){a,b} (()-[:T2]->()){c,d} (c)

Neo4j quantifies both features under relationship uniqueness (trail-like), so
for the same language they must return identical endpoint pairs. Additionally
any returned pair must be supported by a *walk* in the language, so the engine
result must be a subset of the exact WALK reachability computed by ref.py.

Oracles:
  * qpp == var-length      (cross-feature consistency)
  * qpp ⊆ walk-reference   (no false positives)
  * var-length ⊆ walk-reference

Usage:
    python -m rpathtest.neo4j_qpp --graphs 10 --per-graph 40 --seed 1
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
from .ref import reachability_pairs, fmt_pairs
from .rpe import Atom, Repeat, Seq

REPO = Path(__file__).resolve().parent.parent
ALPHABET = ["a", "b", "c", "d", "e", "f"]
TYPE_MAP = {l: l.upper() for l in ALPHABET}
URI = "bolt://localhost:7687"
MAX_TOTAL = 6          # cap total max length to keep Neo4j QPP fast


def graph_to_cypher(graph: Graph, gid: int) -> str:
    # database is cleared between graphs, so node ids need no namespacing
    parts = []
    for n in graph.nodes:
        parts.append(f"CREATE (:N{{id:'{n}'}})")
    for s, d, lab in graph.edges:
        t = TYPE_MAP[lab]
        parts.append(f"MATCH (a:N{{id:'{s}'}}),(b:N{{id:'{d}'}})"
                     f" CREATE (a)-[:{t}]->(b)")
    return "\n".join(parts)


class Neo4j:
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
            return {(r["a"], r["c"]) for r in s.run(query)}

    def close(self):
        self.driver.close()


def rng_bounds(rng: random.Random):
    # Neo4j QPP quantifiers must have a lower bound >= 1
    lo = rng.randint(1, 2)
    hi = rng.randint(lo, min(lo + 2, 4))
    return lo, hi


def gen_cases(n_graphs: int, per_graph: int, seed: int):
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
            # choose 1..3 group types (different types to exercise multi-type)
            types = rng.sample(graph.edge_types, k=rng.randint(1, min(3, len(graph.edge_types))))
            groups = []
            ok = True
            for t in types:
                lo, hi = rng_bounds(rng)
                groups.append((t, lo, hi))
            total_min = sum(g[1] for g in groups)
            total_max = sum(g[2] for g in groups)
            if total_max == 0 or total_max > MAX_TOTAL:
                ok = False
            if not ok:
                continue
            qv = _var_length_query(groups)
            qq = _qpp_query(groups)
            # walk reference language
            ast_parts = [Repeat(Atom(t), lo, hi) for t, lo, hi in groups]
            L = Seq(ast_parts)
            cases.append({
                "case_id": case_id, "graph_id": gid,
                "groups": groups,
                "q_var": qv, "q_qpp": qq,
                "L_desc": "/".join(f":{t}^{{{lo}..{hi}}}" for t, lo, hi in groups),
                "_L": L,   # AST, dropped before serialization
            })
    return cases, graphs


def _var_length_query(groups) -> str:
    body = "".join(f"-[:{TYPE_MAP[t]}*{lo}..{hi}]->()" for t, lo, hi in groups)
    # replace the final anonymous () with the end variable
    body = body[: body.rfind("->()")] + "->(c)"
    return (f"MATCH (a){body} RETURN DISTINCT a.id AS a, c.id AS c")


def _qpp_query(groups) -> str:
    inner = "".join(f" (()-[:{TYPE_MAP[t]}]->()){{{lo},{hi}}}"
                    for t, lo, hi in groups)
    return (f"MATCH (a){inner} (c) "
            "RETURN DISTINCT a.id AS a, c.id AS c")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--graphs", type=int, default=10)
    ap.add_argument("--per-graph", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "neo4j_qpp" / "neo4j_qpp_results.csv")
    ap.add_argument("--mismatch-dir", type=Path,
                    default=REPO / "data" / "logs" / "neo4j_qpp" / "neo4j_qpp_mismatches")
    args = ap.parse_args()

    cases, graphs = gen_cases(args.graphs, args.per_graph, args.seed)
    print(f"generated {len(cases)} QPP cases across {len(graphs)} graphs")
    args.mismatch_dir.mkdir(parents=True, exist_ok=True)

    n4j = Neo4j()
    rows = []
    by_graph: Dict[int, list] = {}
    for c in cases:
        by_graph.setdefault(c["graph_id"], []).append(c)
    try:
        for gid, group in by_graph.items():
            n4j.clear()
            n4j.load(graph_to_cypher(graphs[gid], gid))
            for c in group:
                sv = n4j.reach(c["q_var"])
                sq = n4j.reach(c["q_qpp"])
                wref = reachability_pairs(graphs[gid], c["_L"])
                problems = []
                if sv != sq:
                    problems.append("var!=qpp")
                if not sq <= wref:
                    problems.append("qpp-extra")
                if not sv <= wref:
                    problems.append("var-extra")
                status = "ok" if not problems else "_".join(problems)
                detail = ""
                if status != "ok":
                    detail = (f"var={sorted(sv - sq) or sorted(sv)} "
                              f"qpp={sorted(sq - sv) or sorted(sq)} "
                              f"var_extra={sorted(sv - wref)[:6]} "
                              f"qpp_extra={sorted(sq - wref)[:6]} "
                              f"ref={sorted(wref)[:8]}")
                    print(f"  [{c['case_id']}] {status}: {detail[:200]}")
                    (args.mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({**{k: v for k, v in c.items() if not k.startswith("_")},
                                    "var": sorted(sv), "qpp": sorted(sq),
                                    "walk_ref": sorted(wref), "detail": detail},
                                   indent=1), encoding="utf-8")
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "L": c["L_desc"], "status": status,
                             "detail": detail})
    finally:
        n4j.close()

    from collections import Counter
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "graph_id", "L", "status",
                                          "detail"])
        w.writeheader()
        w.writerows(rows)
    print(f"\nran {len(rows)} cases -> {args.out}")
    print("status counts:", dict(Counter(r["status"] for r in rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
