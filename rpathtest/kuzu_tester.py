"""Kuzu campaign: recursive (variable-length) patterns, concat + reference oracle.

Kuzu (embedded, v0.11.3) supports one family of path queries — the *recursive
pattern* (variable-length relationship)::

    (x)-[:A|B|...*lo..hi]->(y)

Verified empirically:
  * the label list before ``*`` is an alternation applied per step, e.g.
    ``[:f|a*2..2]`` matches mixed sequences ``f;a``, ``f;f``, ...
  * semantics are **ANY WALK** — repeated nodes AND repeated relationships are
    allowed; bare ``*`` is 0-or-more and includes zero-length self pairs;
  * recursion **upper bound capped at 30** (binder error above that);
  * recursive patterns chain in one MATCH::

        (x)-[:A*lo1..hi1]->(m)-[:B*lo2..hi2]->(y)

  * ``<-`` traverses backwards; zero-length ``*0..0`` gives identity.

Because Kuzu is ANY-WALK (unlike Neo4j's trail), consecutive recursive
patterns must behave like the *composition* of independent walk relations —
both with each other and with a single combined pattern (when the label sets
agree).  That yields three layered oracles per case:

  combined (only when every segment shares the label set S):
      (x)-[:S*(sum lo)..(sum hi)]->(y)
  chain:
      (x)-[:S1*I1]->(m)-[:S2*I2]->(y)
  singles:
      (x)-[:S1*I1]->(m)   and   (m)-[:S2*I2]->(y)

Compared pairwise and against an exact level-BFS ANY-WALK reference.

Usage:
    python -m rpathtest.kuzu_tester --graphs 8 --per-graph 50 --seed 1
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

from .graph import gen_graph_varied
from .graph import Graph

ALPHABET = ["a", "b", "c", "d", "e", "f"]
MAX_HI = 6
REPO = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# exact ANY-WALK reference by level BFS (per single label-set interval)
# --------------------------------------------------------------------------
def build_adj(graph: Graph, reverse: bool = False):
    adj: Dict[str, List[Tuple[str, str]]] = {}
    for s, d, lab in graph.edges:
        if reverse:
            adj.setdefault(d, []).append((s, lab))
        else:
            adj.setdefault(s, []).append((d, lab))
    return adj


def interval_pairs(adj, labels: List[str], lo: int, hi: int, nodes):
    labset = set(labels)
    pairs: Set[Tuple[str, str]] = set()
    layer = {(n, n) for n in nodes}
    if lo <= 0 <= hi:
        pairs |= layer
    for k in range(1, hi + 1):
        nxt = {(s, d2) for (s, d) in layer for (d2, lab) in adj.get(d, ())
               if lab in labset}
        layer = nxt
        if lo <= k <= hi:
            pairs |= layer
    return pairs


def compose_rels(*rels):
    """Compose reachability relations R1 o R2 o ... (pairs (a,b) -> (b,c))."""
    if not rels:
        return set()
    out = rels[0]
    for nxt in rels[1:]:
        by_dst: Dict[str, Set[str]] = {}
        for a, b in out:
            by_dst.setdefault(b, set()).add(a)
        out = {(a, c) for b, c in nxt for a in by_dst.get(b, ())}
    return out


# --------------------------------------------------------------------------
# Kuzu engine wrapper
# --------------------------------------------------------------------------
class Kuzu:
    def __init__(self, workdir: Path, keep: bool = False):
        self.keep = keep
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        import kuzu  # local import keeps module importable without the dep
        self._kuzu = kuzu
        self.db = kuzu.Database(str(self.workdir / "kuzu_db"))
        self.conn = kuzu.Connection(self.db)
        self.conn.execute("CREATE NODE TABLE N(id STRING, PRIMARY KEY(id))")
        for lab in ALPHABET:
            self.conn.execute(f"CREATE REL TABLE {lab}(FROM N TO N)")

    def close(self):
        try:
            self.conn.close()
            self.db.close()
        except Exception:
            pass
        if not self.keep:
            shutil.rmtree(self.workdir, ignore_errors=True)

    def load_graph(self, graph: Graph):
        con = self.conn
        con.execute("MATCH (n:N) DETACH DELETE n")
        nodes = ", ".join(f"(:N {{id:'{n}'}})" for n in graph.nodes)
        con.execute(f"CREATE {nodes}")
        by_lab: Dict[str, List[List[str]]] = {}
        for s, d, lab in graph.edges:
            by_lab.setdefault(lab, []).append([s, d])
        for lab, pairs in by_lab.items():
            con.execute(
                "UNWIND $pairs AS e MATCH (x:N {id:e[1]}),(y:N {id:e[2]}) "
                f"CREATE (x)-[:{lab}]->(y)",
                {"pairs": pairs})

    def pairs(self, query: str) -> Set[Tuple[str, str]]:
        res = self.conn.execute(query)
        out: Set[Tuple[str, str]] = set()
        while res.has_next():
            row = res.get_next()
            out.add((row[0], row[1]))
        return out


# --------------------------------------------------------------------------
# corpus generation: 2-segment cases (same or mixed label sets)
# --------------------------------------------------------------------------
def seg_rel(labels: List[str], lo: int, hi: int) -> str:
    return ":" + "|".join(labels) + f"*{lo}..{hi}"


def gen_intervals(rng: random.Random, remaining: int):
    lo = rng.randint(0, min(2, remaining))
    hi = lo + rng.randint(0, min(2, remaining - lo))
    return lo, hi


def gen_case(rng: random.Random, graph: Graph, gid: int, case_id: int,
             direction: int):
    used = sorted(graph.edge_types)
    if not used:
        return None
    same_set = rng.random() < 0.7
    k1 = rng.randint(1, min(3, len(used)))
    S1 = sorted(rng.sample(used, k1))
    if same_set:
        S2 = S1
    else:
        k2 = rng.randint(1, min(3, len(used)))
        S2 = sorted(rng.sample(used, k2))
    lo1, hi1 = gen_intervals(rng, MAX_HI)
    lo2, hi2 = gen_intervals(rng, MAX_HI - hi1)

    rev = direction < 0
    adj = build_adj(graph, reverse=rev)
    r1 = seg_rel(S1, lo1, hi1)
    r2 = seg_rel(S2, lo2, hi2)

    if rev:
        q1 = "MATCH (x:N)<-[r" + r1 + "]-(m:N) RETURN DISTINCT x.id, m.id"
        q2 = "MATCH (m:N)<-[r" + r2 + "]-(y:N) RETURN DISTINCT m.id, y.id"
        qchain = ("MATCH (x:N)<-[r1" + r1 + "]-(m:N)<-[r2" + r2 + "]-(y:N) "
                  "RETURN DISTINCT x.id, y.id")
        q_combined = None
        if same_set:
            tot = ":" + "|".join(S1) + f"*{lo1 + lo2}..{hi1 + hi2}"
            q_combined = ("MATCH (x:N)<-[r" + tot + "]-(y:N) "
                          "RETURN DISTINCT x.id, y.id")
    else:
        q1 = "MATCH (x:N)-[r" + r1 + "]->(m:N) RETURN DISTINCT x.id, m.id"
        q2 = "MATCH (m:N)-[r" + r2 + "]->(y:N) RETURN DISTINCT m.id, y.id"
        qchain = ("MATCH (x:N)-[r1" + r1 + "]->(m:N)-[r2" + r2 + "]->(y:N) "
                  "RETURN DISTINCT x.id, y.id")
        q_combined = None
        if same_set:
            tot = ":" + "|".join(S1) + f"*{lo1 + lo2}..{hi1 + hi2}"
            q_combined = ("MATCH (x:N)-[r" + tot + "]->(y:N) "
                          "RETURN DISTINCT x.id, y.id")

    ref1 = interval_pairs(adj, S1, lo1, hi1, graph.nodes)
    ref2 = interval_pairs(adj, S2, lo2, hi2, graph.nodes)
    ref_chain = compose_rels(ref1, ref2)
    ref_comb = None
    if same_set:
        ref_comb = interval_pairs(adj, S1, lo1 + lo2, hi1 + hi2, graph.nodes)

    return {
        "case_id": case_id, "graph_id": gid,
        "S1": "|".join(S1), "I1": f"[{lo1},{hi1}]",
        "S2": "|".join(S2), "I2": f"[{lo2},{hi2}]",
        "same_set": same_set, "dir": "rev" if rev else "fwd",
        "q1": q1, "q2": q2, "qchain": qchain,
        "q_combined": q_combined,
        "ref1": sorted(ref1), "ref2": sorted(ref2),
        "ref_chain": sorted(ref_chain),
        "ref_combined": sorted(ref_comb) if ref_comb is not None else None,
    }


def gen_cases(n_graphs: int, per_graph: int, seed: int):
    rng = random.Random(seed)
    cases = []
    graphs: Dict[int, Graph] = {}
    case_id = 0
    for gid in range(n_graphs):
        g = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = g
        for _ in range(per_graph):
            case_id += 1
            direction = 1 if rng.random() < 0.8 else -1
            c = gen_case(rng, g, gid, case_id, direction)
            if c is not None:
                cases.append(c)
    return cases, graphs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--graphs", type=int, default=8)
    ap.add_argument("--per-graph", type=int, default=50)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "kuzu" / "kuzu_results.csv")
    ap.add_argument("--mismatch-dir", type=Path,
                    default=REPO / "data" / "logs" / "kuzu" / "kuzu_mismatches")
    ap.add_argument("--keep-db", action="store_true")
    args = ap.parse_args(argv)

    cases, graphs = gen_cases(args.graphs, args.per_graph, args.seed)
    print(f"generated {len(cases)} cases across {len(graphs)} graphs")
    args.mismatch_dir.mkdir(parents=True, exist_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)

    workdir = Path(tempfile.mkdtemp(prefix=f"kuzu_rpt_{args.seed}_"))
    rows = []
    try:
        eng = Kuzu(workdir, keep=args.keep_db)
        for c in cases:
            eng.load_graph(graphs[c["graph_id"]])
            try:
                s1 = eng.pairs(c["q1"])
                s2 = eng.pairs(c["q2"])
                chain = eng.pairs(c["qchain"])
                comb = eng.pairs(c["q_combined"]) if c["q_combined"] else None
            except Exception as exc:  # noqa: BLE001 - query-level failure
                rows.append({"case_id": c["case_id"], "graph_id": c["graph_id"],
                             "S1": c["S1"], "I1": c["I1"], "S2": c["S2"],
                             "I2": c["I2"], "status": "query_error",
                             "detail": str(exc)[:400]})
                print(f"  [{c['case_id']}] query_error: {str(exc)[:160]}")
                continue
            ref1 = set(c["ref1"])
            ref2 = set(c["ref2"])
            ref_chain = set(c["ref_chain"])
            problems = []
            # single patterns vs reference
            if s1 != ref1 or s2 != ref2:
                problems.append("single_ref_mismatch")
            # chained vs composed engine singles  (cross-pattern independence)
            if chain != compose_rels(s1, s2):
                problems.append("oracle_mismatch")
            # chained vs reference
            if chain != ref_chain:
                problems.append("chain_ref_mismatch")
            if comb is not None:
                ref_comb = set(c["ref_combined"])
                if comb != ref_comb:
                    problems.append("combined_ref_mismatch")
                if comb != chain:
                    problems.append("combined_vs_chain_mismatch")
            status = "ok" if not problems else "_".join(problems)
            detail = ""
            if status != "ok":
                comp = compose_rels(s1, s2)
                detail = (f"s1_ref_d={sorted(s1 ^ ref1)[:5]} "
                          f"s2_ref_d={sorted(s2 ^ ref2)[:5]} "
                          f"chain_ref_d={sorted(chain ^ ref_chain)[:6]} "
                          f"chain_vs_compose={sorted(chain - comp)[:6]} "
                          f"compose_vs_chain={sorted(comp - chain)[:6]} "
                          f"comb_ref_d={'' if comb is None else str(sorted((comb or set()) ^ set(c['ref_combined']))[:6])} "
                          f"comb_vs_chain={'' if comb is None else str(sorted((comb or set()) - chain)[:6])} "
                          f"chain_vs_comb={'' if comb is None else str(sorted(chain - (comb or set()))[:6])}")
                print(f"  [{c['case_id']}] {status}: {detail[:260]}")
                (args.mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                    json.dumps({**{k: v for k, v in c.items()
                                   if not k.startswith("_")},
                                "s1": sorted(s1), "s2": sorted(s2),
                                "chain": sorted(chain),
                                "combined": sorted(comb) if comb else None,
                                "detail": detail}, indent=1),
                    encoding="utf-8")
            rows.append({"case_id": c["case_id"], "graph_id": c["graph_id"],
                         "S1": c["S1"], "I1": c["I1"], "S2": c["S2"],
                         "I2": c["I2"], "status": status, "detail": detail})
        eng.close()
    finally:
        pass

    from collections import Counter
    counts = Counter(r["status"] for r in rows)
    print("status counts:", dict(counts))
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "graph_id", "S1", "I1",
                                          "S2", "I2", "status", "detail"])
        w.writeheader()
        w.writerows(rows)
    return 0 if counts.get("ok", 0) == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
