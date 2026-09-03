"""SPARQL 1.1 property-path (full RPQ) campaign against GraphDB.

RDF triples carry edge labels as predicates. SPARQL 1.1 property paths are
regular expressions over predicates (`^`, `/`, `|`, `*`, `+`, `?`, groups) with
WALK semantics (plus zero-length for `*`/`?`), which matches our Thompson-NFA
reference. There is NO bounded repetition `{m,n}` in SPARQL 1.1, so the corpus
is generated with ``allow_rep=False``.

Per case (clean halves: min_len >= 1, leading concrete label):
  combined:  SELECT DISTINCT ?a ?c WHERE { ?a <L1/L2> ?c }
  split:     SELECT DISTINCT ?a ?c WHERE { ?a <L1> ?b . ?b <L2> ?c }
and both are compared with each other and with the exact WALK reference.

GraphDB note: the repository always contains the RDF/RDFS/OWL vocabulary as
resources; with non-nullable languages those vocabulary terms never match, so
noise is avoided (nullable languages would need a namespace filter).

Usage:
    python -m rpathtest.sparql_tester --endpoint http://localhost:7200 \
        --repo rpt --graphs 10 --per-graph 40 --seed 1
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

import requests

from .graph import Graph, gen_graph_varied
from .ref import reachability_pairs
from .rpe import Seq, gen_clean_half, to_mql, clean_half

REPO = Path(__file__).resolve().parent.parent
ALPHABET = ["a", "b", "c", "d", "e", "f"]
PREFIX = "http://rpt.example.org#"


def graph_to_turtle(graph: Graph) -> str:
    lines = [f"@prefix : <{PREFIX}> ."]
    for s, d, lab in graph.edges:
        lines.append(f":{s} :{lab} :{d} .")
    return "\n".join(lines)


def path_to_sparql(node) -> str:
    """MQL path text for a no-repetition AST is already SPARQL syntax."""
    return to_mql(node)


class SparqlEndpoint:
    def __init__(self, base: str, repo: str):
        self.base = base.rstrip("/")
        self.repo = repo

    def clear(self):
        r = requests.delete(f"{self.base}/repositories/{self.repo}/statements",
                            timeout=300)
        if r.status_code not in (200, 204):
            raise RuntimeError(f"clear failed {r.status_code}: {r.text[:200]}")

    def load(self, turtle: str):
        r = requests.post(f"{self.base}/repositories/{self.repo}/statements",
                          data=turtle.encode(), timeout=300,
                          headers={"Content-Type": "text/turtle"})
        if r.status_code not in (200, 204):
            raise RuntimeError(f"load failed {r.status_code}: {r.text[:300]}")

    def select(self, query: str) -> Set[Tuple[str, str]]:
        r = requests.post(f"{self.base}/repositories/{self.repo}",
                          data={"query": query}, timeout=300,
                          headers={"Accept": "application/sparql-results+json"})
        if r.status_code != 200:
            raise RuntimeError(f"query failed {r.status_code}: {r.text[:300]}")
        out = set()
        for b in r.json()["results"]["bindings"]:
            out.add((b["a"]["value"].split("#")[-1],
                     b["c"]["value"].split("#")[-1]))
        return out


def build_queries(l1, l2):
    L1 = path_to_sparql(l1)
    L2 = path_to_sparql(l2)
    L = path_to_sparql(Seq([l1, l2]))
    pre = f"PREFIX : <{PREFIX}> "
    # No DISTINCT: SELECT DISTINCT over property paths triggers GraphDB's
    # heap-heavy distinct/group-by path and we compare sets anyway.
    q_comb = (pre + f"SELECT ?a ?c WHERE {{ ?a {L} ?c }}")
    q_split = (pre + f"SELECT ?a ?c WHERE {{ ?a {L1} ?b . "
               f"?b {L2} ?c }}")
    return L1, L2, L, q_comb, q_split


def gen_cases(n_graphs: int, per_graph: int, seed: int, max_depth: int = 3):
    rng = random.Random(seed)
    graphs: Dict[int, Graph] = {}
    cases = []
    case_id = 0
    for gid in range(n_graphs):
        g = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = g
        if not g.edge_types:
            continue
        for _ in range(per_graph):
            case_id += 1
            used = sorted(g.edge_types)
            unused = [a for a in ALPHABET if a not in used]
            alpha = list(used) + (rng.sample(unused, 1) if unused else [])
            l1 = gen_clean_half(alpha, rng.randint(1, max_depth), rng,
                                allow_rep=False)
            l2 = gen_clean_half(alpha, rng.randint(1, max_depth), rng,
                                allow_rep=False)
            assert clean_half(l1) and clean_half(l2)
            L1, L2, L, qc, qs = build_queries(l1, l2)
            ref = reachability_pairs(g, Seq([l1, l2]))
            cases.append({"case_id": case_id, "graph_id": gid,
                          "L1": L1, "L2": L2, "L": L,
                          "q_combined": qc, "q_split": qs,
                          "_l1": l1, "_l2": l2, "ref": sorted(ref)})
    return cases, graphs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--endpoint", default="http://localhost:7200")
    ap.add_argument("--repo", default="rpt")
    ap.add_argument("--graphs", type=int, default=10)
    ap.add_argument("--per-graph", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "graphdb" / "graphdb_results.csv")
    ap.add_argument("--mismatch-dir", type=Path,
                    default=REPO / "data" / "logs" / "graphdb" / "graphdb_mismatches")
    args = ap.parse_args()

    cases, graphs = gen_cases(args.graphs, args.per_graph, args.seed,
                              args.max_depth)
    print(f"generated {len(cases)} cases across {len(graphs)} graphs")
    ep = SparqlEndpoint(args.endpoint, args.repo)
    args.mismatch_dir.mkdir(parents=True, exist_ok=True)
    by_graph: Dict[int, list] = {}
    for c in cases:
        by_graph.setdefault(c["graph_id"], []).append(c)
    rows = []
    try:
        for gid, group in by_graph.items():
            ep.clear()
            ep.load(graph_to_turtle(graphs[gid]))
            for c in group:
                try:
                    sc = ep.select(c["q_combined"])
                    ss = ep.select(c["q_split"])
                except Exception as exc:  # noqa: BLE001 - query-level failures
                    rows.append({"case_id": c["case_id"], "graph_id": gid,
                                 "L1": c["L1"], "L2": c["L2"], "L": c["L"],
                                 "status": "query_error",
                                 "detail": str(exc)[:400]})
                    print(f"  [{c['case_id']}] query_error: {str(exc)[:160]}")
                    continue
                ref = set(c["ref"])
                problems = []
                if sc != ss:
                    problems.append("oracle_mismatch")
                if sc != ref:
                    problems.append("combined_ref_mismatch")
                if ss != ref:
                    problems.append("split_ref_mismatch")
                status = "ok" if not problems else "_".join(problems)
                detail = ""
                if status != "ok":
                    detail = (f"comb_extra={sorted(sc - ref)[:6]} "
                              f"comb_miss={sorted(ref - sc)[:6]} "
                              f"split_extra={sorted(ss - ref)[:6]} "
                              f"split_miss={sorted(ref - ss)[:6]} "
                              f"comb_vs_split_extra={sorted(sc - ss)[:6]} "
                              f"split_vs_comb_extra={sorted(ss - sc)[:6]}")
                    print(f"  [{c['case_id']}] {status}: {detail[:220]}")
                    (args.mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({**{k: v for k, v in c.items()
                                       if not k.startswith("_")},
                                    "combined": sorted(sc),
                                    "split": sorted(ss),
                                    "ref": sorted(ref), "detail": detail},
                                   indent=1), encoding="utf-8")
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "L1": c["L1"], "L2": c["L2"], "L": c["L"],
                             "status": status, "detail": detail})
    finally:
        pass

    from collections import Counter
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "graph_id", "L1", "L2",
                                          "L", "status", "detail"])
        w.writeheader()
        w.writerows(rows)
    print(f"\nran {len(rows)} cases -> {args.out}")
    print("status counts:", dict(Counter(r["status"] for r in rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
