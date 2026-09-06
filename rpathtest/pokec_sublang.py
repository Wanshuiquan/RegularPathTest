"""Sublanguage-inclusion campaign on a large REAL graph (soc-Pokec with
random labels), per fixed start node.

Big graphs can't use the all-pairs / free-start queries of sublang_tester
(those need per-node product BFS over the whole graph).  Instead we load the
graph ONCE per engine and, for each random expression R, enumerate proper
non-empty sublanguages S (note.md pipeline), then check per random start:

  * engine(S, start) == ref(S, start)      (exact NFA walk reference)
  * engine(R, start) == ref(R, start)
  * engine(S, start) <= engine(R, start)   (the sublanguage-inclusion oracle)

Any case whose reference would be enormous (>= --cap states) is skipped as
uninformative; those are logged as 'capped'.

Engines:
  * graphdb — full SPARQL 1.1 property-path RPE (nested, inverse), random R
  * neo4j / kuzu — restricted var-length (interval / label-list subsets)

All engines unmodified (record-only).  Outputs under data/logs/pokec/.
"""
from __future__ import annotations

import argparse
import csv
import random
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

REPO = Path(__file__).resolve().parent.parent
DATASET_DIR = REPO / "data" / "logs" / "pokec"
ALPHA = [chr(ord("a") + i) for i in range(10)]      # a..j (dataset labels)


# ---------------------------------------------------------------------------
# dataset + exact reference
# ---------------------------------------------------------------------------

def load_dataset(dataset_dir: Path = DATASET_DIR):
    from .graph import Graph
    edges = []
    nodes_seen: Set[str] = set()
    with open(dataset_dir / "pokec_edges.csv", encoding="utf-8") as fh:
        for line in fh:
            s, d, l = line.strip().split(",")
            edges.append((s, d, l))
            nodes_seen.add(s)
            nodes_seen.add(d)
    return Graph(sorted(nodes_seen), edges)


def reach_from_capped(graph: "Graph", e, start: str, cap: int = 200_000
                      ) -> Optional[Set[str]]:
    """Exact ANY-WALKS endpoints of language(e) from ``start`` (ref.py's
    product BFS, single start).  None if the reachable product state space
    exceeds ``cap`` (uninformative on a giant graph -> skip)."""
    from .ref import build_nfa
    nfa = build_nfa(e)
    start0 = next(iter(nfa.starts))
    init = nfa.eps_closure({start0})
    out: Set[str] = set()
    visited: Set[Tuple[str, int]] = set()
    frontier: List[Tuple[str, int]] = []
    for q in init:
        if (start, q) not in visited:
            visited.add((start, q))
            frontier.append((start, q))
    if any(q in nfa.accepts for _, q in frontier):
        out.add(start)
    head = 0
    while head < len(frontier):
        if len(visited) > cap:
            return None
        n, q = frontier[head]
        head += 1
        for sym, q2 in nfa.trans[q]:
            if sym == "":
                if (n, q2) not in visited:
                    visited.add((n, q2))
                    frontier.append((n, q2))
                    if q2 in nfa.accepts:
                        out.add(n)
                continue
            inverse = sym.startswith("^")
            label = sym[1:] if inverse else sym
            targets = graph.bwd(n) if inverse else graph.fwd(n)
            for nxt, lab in targets:
                if lab != label:
                    continue
                if (nxt, q2) not in visited:
                    visited.add((nxt, q2))
                    frontier.append((nxt, q2))
                    if q2 in nfa.accepts:
                        out.add(nxt)
    return out


# ---------------------------------------------------------------------------
# case generation
# ---------------------------------------------------------------------------

def gen_full_case(rng: random.Random, alpha: List[str], graph):
    """Random full-RPE R + a strict sublanguage S that is a true sublanguage
    by construction (general_restrict: Alt-subset / range-shrink /
    star->opt|plus / plus->child / opt->child -- NO seq prefix cuts, which
    are not always sublanguages).  Returns (S, R) or None."""
    from .rpe import gen_expr, to_mql
    from . import sublang_tester as ST
    for _ in range(60):
        R = gen_expr(alpha, rng.randint(2, 3), rng, allow_inverse=True,
                     allow_rep=False)     # SPARQL has no {m,n}
        S = ST.general_restrict(R, rng)
        if S is None or to_mql(S) == to_mql(R):
            continue
        # general_restrict yields true sublanguages by construction (validated
        # in earlier campaigns: ref_S <= ref_R always held); no probe needed.
        return S, R
    return None


def gen_restricted_case(rng: random.Random, used: List[str], kind: str):
    """(S,R) restricted var-length pair; returns case dict or None."""
    from . import sublang_tester as ST
    c = ST.build_restricted_case(rng, used, kind, 0, 0, max_hi=3)
    if c is None:
        return None
    return c


def _probe_starts(graph, k: int, rng: random.Random) -> List[str]:
    pool = graph._fwd  # nodes with outgoing edges (dict)
    if not pool:
        return []
    return rng.sample(list(pool), min(k, len(pool)))


# ---------------------------------------------------------------------------
# engine wrappers (fixed graph, load once)
# ---------------------------------------------------------------------------

def _make_engine(engine: str, endpoint: str, repo: str, uri: str):
    if engine == "kuzu":
        from .bench_tester import KuzuE
        wd = Path(tempfile.mkdtemp(prefix="pokec_kuzu_"))
        return KuzuE(wd)
    if engine == "neo4j":
        from .bench_tester import Neo4jE
        return Neo4jE(uri)
    from .rand_campaign import GdbE
    return GdbE(endpoint, repo)


def _cypher_rel(case) -> str:
    lab, lo, hi = case["lab_R"], *map(int, case["I_R"][1:-1].split(","))
    return f":{lab}*{lo}..{hi}"


def run(engine: str, hours: float, seed: int, dataset_dir: Path,
        endpoint: str, repo: str, uri: str, out: Path, cap: int):
    from .rpe import to_mql
    print("loading dataset ...", flush=True)
    t0 = time.time()
    graph = load_dataset(dataset_dir)
    print(f"dataset: {len(graph.nodes)} nodes {len(graph.edges)} edges in "
          f"{time.time()-t0:.0f}s", flush=True)
    used = graph.edge_types
    print("edge labels:", used, flush=True)

    eng = _make_engine(engine, endpoint, repo, uri)
    t0 = time.time()
    eng.load(graph.nodes, graph.edges)
    print(f"loaded into {engine} in {time.time()-t0:.0f}s", flush=True)

    rng = random.Random(seed)
    start = time.time()
    budget = hours * 3600
    out.mkdir(parents=True, exist_ok=True)
    csvp = out / f"sublang_{engine}.csv"
    fh = open(csvp, "w", newline="")
    w = csv.writer(fh)
    w.writerow(["case_id", "kind", "start", "S", "R", "status", "kind_cls",
                "n_eng_S", "n_eng_R", "n_ref_S", "n_ref_R", "detail", "seed"])
    logp = out / f"progress_{engine}.log"
    stats = Counter()
    case_id = 0

    def log(msg):
        with open(logp, "a") as lf:
            lf.write(msg + "\n")

    def record(case, st, status, cls, eS, eR, rS, rR, detail):
        stats["total"] += 1
        stats[status] += 1
        if cls:
            stats["known_g1"] += 1
        if status != "ok":
            w.writerow([case_id, case.get("kind", ""), st, case.get("S_text",
                        ""), case.get("R_text", ""), status, cls, len(eS),
                        len(eR), -1 if rS is None else len(rS),
                        -1 if rR is None else len(rR), detail, seed])
        fh.flush()

    try:
        while time.time() - start < budget:
            case_id += 1
            case = None
            if engine == "graphdb":
                got = gen_full_case(rng, used, graph)
                if got is None:
                    stats["skip_nocase"] += 1
                    continue
                S, R = got
                case = {"kind": "enum", "S_text": to_mql(S), "R_text": to_mql(R)}
            else:
                kind = rng.choice(["interval", "labelsub"])
                case = gen_restricted_case(rng, used, kind)
                if case is None:
                    continue
                # build full text for record
                case["S_text"] = (f"{case['lab_S']}^{case['I_S']}")
                case["R_text"] = (f"{case['lab_R']}^{case['I_R']}")

            starts = _probe_starts(graph, 2, rng)
            for st in starts:
                if engine == "graphdb":
                    rS = reach_from_capped(graph, S, st, cap)
                    rR = reach_from_capped(graph, R, st, cap)
                    qS = None
                    qR = None
                else:
                    # restricted: rebuild RPE from lab/interval for reference
                    from .rpe import Repeat, Atom, Alt
                    def to_rpe(lab, I):
                        lo, hi = map(int, I[1:-1].split(","))
                        labs = lab.split("|")
                        child = Atom(labs[0]) if len(labs) == 1 \
                            else Alt([Atom(x) for x in labs])
                        return Repeat(child, lo, hi)
                    S = to_rpe(case["lab_S"], case["I_S"])
                    R = to_rpe(case["lab_R"], case["I_R"])
                    rS = reach_from_capped(graph, S, st, cap)
                    rR = reach_from_capped(graph, R, st, cap)
                    qS = None
                    qR = None
                if rS is None or rR is None:
                    stats["capped"] += 1
                    continue
                if not (rS <= rR):        # defensive: S must be a sublanguage
                    stats["skip_notsubset"] += 1
                    continue
                # run engine queries
                try:
                    if engine == "graphdb":
                        eS = eng.query(case["S_text"], st)
                        eR = eng.query(case["R_text"], st)
                    else:
                        def reltxt(lab, I):
                            lo, hi = map(int, I[1:-1].split(","))
                            return f":{lab}*{lo}..{hi}"
                        qS = (f"MATCH (x:N)-[{reltxt(case['lab_S'], case['I_S'])}]"
                              f"->(y:N) WHERE x.id='{st}' RETURN DISTINCT y.id")
                        qR = (f"MATCH (x:N)-[{reltxt(case['lab_R'], case['I_R'])}]"
                              f"->(y:N) WHERE x.id='{st}' RETURN DISTINCT y.id")
                        eS = eng.query(qS)
                        eR = eng.query(qR)
                except Exception as exc:
                    record(case, st, "query_error", "", set(), set(), rS, rR,
                           str(exc)[:120])
                    continue
                flags = []
                if eS != rS:
                    flags.append("s_ref_mismatch")
                if eR != rR:
                    flags.append("r_ref_mismatch")
                if not (eS <= eR):
                    flags.append("inclusion_mismatch")
                status = "ok" if not flags else "_".join(flags)
                cls = ""
                # GraphDB ?-as-* (G1) family: an over-approximation on a
                # query whose text contains a '?' (verified at scale: also
                # fires on the sublanguage query S, e.g. X?/(A|B) at head).
                if engine == "graphdb":
                    if ("s_ref_mismatch" in flags and "?" in case["S_text"]
                            and eS > rS):
                        cls = "known_g1"
                    elif ("r_ref_mismatch" in flags
                            and "?" in case["R_text"] and eR > rR):
                        cls = "known_g1"
                if status != "ok" and not cls:
                    stats["new"] += 1
                    print(f"[{engine}] NEW {status} case={case_id} "
                          f"start={st}\n    S={case['S_text']}\n    "
                          f"R={case['R_text']}\n    nS={len(eS)}/{len(rS)} "
                          f"nR={len(eR)}/{len(rR)}\n"
                          f"    s_extra={sorted(eS-rS)[:6]} "
                          f"s_miss={sorted(rS-eS)[:6]}\n"
                          f"    r_extra={sorted(eR-rR)[:6]} "
                          f"r_miss={sorted(rR-eR)[:6]}", flush=True)
                record(case, st, status, cls, eS, eR, rS, rR, "")
            if case_id % 10 == 0:
                log(f"[{time.time()-start:.0f}s] case={case_id} "
                    f"total={stats['total']} ok={stats['ok']} "
                    f"new={stats['new']} capped={stats['capped']} "
                    f"known_g1={stats['known_g1']}")
    finally:
        fh.close()
        try:
            eng.close()
        except Exception:
            pass
    el = time.time() - start
    print(f"{engine}: {stats['total']} checks in {el:.0f}s -> "
          f"ok={stats['ok']} new={stats['new']} capped={stats['capped']} "
          f"known_g1={stats['known_g1']} err={stats['query_error']}",
          flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--engine", required=True,
                    choices=["graphdb", "neo4j", "kuzu"])
    ap.add_argument("--hours", type=float, default=2)
    ap.add_argument("--seed", type=int, default=20260906)
    ap.add_argument("--dataset", type=Path, default=DATASET_DIR)
    ap.add_argument("--endpoint", default="http://localhost:7200")
    ap.add_argument("--repo", default="rpt")
    ap.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    ap.add_argument("--cap", type=int, default=200_000)
    ap.add_argument("--out", type=Path, default=REPO / "data" / "logs" / "pokec")
    args = ap.parse_args(argv)
    run(args.engine, args.hours, args.seed, args.dataset, args.endpoint,
        args.repo, args.neo4j_uri, args.out, args.cap)


if __name__ == "__main__":
    main()
