"""Independent ground-truth check for suspicious cases.

Rebuilds a fuzz case deterministically (same seed/params -> same graph+AST),
then compares three answers for the COMBINED query of language L = L1/L2:
  1. exact Thompson-NFA reference (rpathtest.ref)
  2. independent bounded exhaustive walk search with Python's `re` engine
  3. live MillenniumDB result (fresh server, one query)

If (1)==(2) but the engine differs, the engine result is wrong (Bug-3 class).

Usage:
    python -m rpathtest.verify_ground_truth --seed 50 --case 85 [--mdb ...]
"""
from __future__ import annotations

import argparse
import json
import re as _re
from typing import Set, Tuple
import sys
from pathlib import Path

from .graph import Graph
from .rpe import Atom, Alt, Opt, Plus, Repeat, RPE, Seq, Star, parse_path_mql
from .ref import reachability_pairs, fmt_pairs
from .mdb import MDB

REPO = Path(__file__).resolve().parent.parent


def rpe_to_python_re(node: RPE) -> str:
    """Render an RPE AST to a Python regex over single-char labels.

    Inverse atoms are encoded as their label + "'" so forward/inverse are
    distinguishable; graph edges are encoded the same way below.
    """

    def atom_ch(label: str, inverse: bool) -> str:
        return ("^" if inverse else "") + label

    if isinstance(node, Atom):
        return re_escape(atom_ch(node.label, node.inverse))
    if isinstance(node, Seq):
        return "".join("(?:" + rpe_to_python_re(p) + ")" for p in node.parts)
    if isinstance(node, Alt):
        return ("(?:" + "|".join("(?:" + rpe_to_python_re(p) + ")"
                                 for p in node.parts) + ")")
    if isinstance(node, Star):
        return "(?:" + rpe_to_python_re(node.child) + ")*"
    if isinstance(node, Plus):
        return "(?:" + rpe_to_python_re(node.child) + ")+"
    if isinstance(node, Opt):
        return "(?:" + rpe_to_python_re(node.child) + ")?"
    if isinstance(node, Repeat):
        hi = "" if node.hi is None else str(node.hi)
        return ("(?:" + rpe_to_python_re(node.child) + "){" +
                str(node.lo) + "," + hi + "}")
    raise TypeError(node)


def re_escape(s: str) -> str:
    return _re.escape(s)


def bounded_walk_search(graph, L: RPE, max_depth: int):
    """Enumerate walks up to max_depth; endpoints whose label word is in L.

    A walk may move forward along an edge (token = label) or backward along an
    edge (token = "^" + label), mirroring inverse path atoms.
    """
    pattern = _re.compile(r"\A(?:" + rpe_to_python_re(L) + r")\Z")
    fwd = {}
    bwd = {}
    for s, d, lab in graph.edges:
        fwd.setdefault(s, []).append((d, lab))
        bwd.setdefault(d, []).append((s, lab))
    pairs = set()
    max_expansions = 2_000_000

    def dfs(start, node, word, depth, budget):
        if budget[0] <= 0:
            return
        moves = [(lab, d) for d, lab in fwd.get(node, [])]
        moves += [("^" + lab, s) for s, lab in bwd.get(node, [])]
        for tok, nxt in moves:
            w2 = word + tok
            budget[0] -= 1
            if budget[0] <= 0:
                return
            if pattern.match(w2):
                pairs.add((start, nxt))
            if depth < max_depth:
                dfs(start, nxt, w2, depth + 1, budget)

    for start in graph.nodes:
        if pattern.match(""):
            pairs.add((start, start))
        dfs(start, start, "", 1, [max_expansions])
    return pairs


def pair_witness(graph, L: RPE, s: str, target: str):
    """Exact product BFS: does a walk s -> target with a word in L exist?

    Uses ref.build_nfa for the automaton but runs its OWN BFS over
    (graph-node x nfa-state) with an explicit visited set, returning an actual
    witness word (or None). Exact for any regular language on a finite graph.
    """
    from .ref import build_nfa
    nfa = build_nfa(L)
    start0 = next(iter(nfa.starts))

    # (node, nfa_state) -> witness word prefix
    init = [(nfa_state, "") for nfa_state in nfa.eps_closure({start0})]
    if target == s and any(q in nfa.accepts for q, _ in init):
        return ""
    frontier = [(s, q, w) for q, w in init]
    visited = {(s, q) for q, _ in init}
    head = 0
    while head < len(frontier):
        n, q, w = frontier[head]
        head += 1
        for sym, q2 in nfa.trans[q]:
            if sym == "":
                if (n, q2) not in visited:
                    visited.add((n, q2))
                    frontier.append((n, q2, w))
                    if q2 in nfa.accepts and n == target:
                        return w
                continue
            inverse = sym.startswith("^")
            label = sym[1:] if inverse else sym
            targets = graph.bwd(n) if inverse else graph.fwd(n)
            for nxt, lab in targets:
                if lab != label:
                    continue
                if (nxt, q2) not in visited:
                    visited.add((nxt, q2))
                    frontier.append((nxt, q2, w + sym))
                    if q2 in nfa.accepts and nxt == target:
                        return w + sym
    return None


def explain_diffs(graph, L: RPE, engine: Set, ref: Set, tag: str = ""):
    """For every pair in the symmetric difference, give an exact verdict.

    engine-only pairs: reachable per pair_witness? (if no -> false positive)
    ref-only pairs:    reachable per pair_witness? (if yes -> ref.missed)
    """
    out = []
    for a, b in sorted(engine - ref):
        w = pair_witness(graph, L, a, b)
        out.append(f"{tag} engine-only ({a},{b}): witness={'NO' if w is None else w!r}")
    for a, b in sorted(ref - engine):
        w = pair_witness(graph, L, a, b)
        out.append(f"{tag} ref-only   ({a},{b}): witness={'NO' if w is None else w!r}")
    return out


def graph_from_qm(qm: str) -> Graph:
    nodes = set()
    edges = []
    for line in qm.splitlines():
        line = line.strip()
        if not line:
            continue
        head, _, typ = line.partition(":")
        src, _, dst = head.partition(">")
        src, dst = src.strip(" ->"), dst.strip()
        typ = typ.strip()
        nodes.add(src)
        nodes.add(dst)
        edges.append((src, dst, typ))
    return Graph(sorted(nodes), edges)


def load_case(cases_path: Path, case_id: int):
    for line in open(cases_path, encoding="utf-8"):
        g = json.loads(line)
        for c in g["cases"]:
            if c["case_id"] == case_id:
                return g, c
    return None, None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--case", type=int, required=True)
    ap.add_argument("--walk-depth", type=int, default=8)
    ap.add_argument("--mdb", default="/tmp/mdb/build/bin/mdb")
    ap.add_argument("--port", type=int, default=7899)
    args = ap.parse_args(argv)

    g, c = load_case(args.cases, args.case)
    if c is None:
        print(f"case {args.case} not found in {args.cases}")
        return 2
    graph = graph_from_qm(g["qm"])
    L = Seq([parse_path_mql(c["l1_mql"]), parse_path_mql(c["l2_mql"])])
    print("L1:", c["l1_mql"])
    print("L2:", c["l2_mql"])
    print("L :", c["l_mql"])

    ref = reachability_pairs(graph, L)
    print("ref (NFA):             ", fmt_pairs(ref))
    brute = bounded_walk_search(graph, L, args.walk_depth)
    print(f"brute (re, <=d{args.walk_depth}):", fmt_pairs(brute))

    db = MDB(exe=args.mdb, port=args.port,
             work_dir=Path("/tmp/rpathtest_gt"))
    try:
        db.import_qm(999999 + args.case, graph.to_qm())
        db.start_server()
        _, rows = db.run_query(c["q_combined"])
        eng = {(r[0], r[1]) for r in rows}
        print("engine combined:       ", fmt_pairs(eng))
    finally:
        db.close()

    if ref == brute:
        print("\nref == brute (independent check agrees)")
        if eng == ref:
            print("VERDICT: engine matches ground truth -> not a bug here")
        else:
            print("VERDICT: ENGINE DISAGREES WITH GROUND TRUTH (Bug-3 class)")
            print("  only-in-engine:", sorted(eng - ref))
            print("  missing-from-engine:", sorted(ref - eng))
    else:
        print("\nref and brute differ (deeper walks or ref issue)")
        print("  pairs only in brute:", sorted(brute - ref)[:20])
    return 0


if __name__ == "__main__":
    sys.exit(main())
