"""Offline self-check: fuzz the NFA `walk_endpoints` reference against an
independent *relational* interpreter (node-set composition + transitive
closure) over many random graphs and random path expressions.

Run:  python -m rpathtest.selfcheck_ref [iters]
"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rpathtest.rand_campaign import (  # noqa: E402
    gen_graph, build_adj, gen_cypher_ast, gen_sparql_ast, build_nfa,
    walk_endpoints, LABELS,
)


def rel_label(lab: str, adjF, adjR):
    adj = adjR.get(lab[1:]) if lab.startswith("^") else adjF.get(lab)
    return {u: frozenset(adj.get(u, ())) for u in adjF.get(list(adjF)[0], {})} \
        if False else {u: frozenset(v) for u, v in (adj or {}).items()}


def rel_identity(nodes):
    return {u: frozenset([u]) for u in nodes}


def rel_union(a, b):
    out = dict(a)
    for u, vs in b.items():
        out[u] = out.get(u, frozenset()) | vs
    return out


def rel_compose(a, b, nodes):
    """(u -> {m}) then (m -> {v}) -> u -> {v}"""
    out = {}
    for u in nodes:
        s = set()
        for m in a.get(u, ()):
            s |= set(b.get(m, ()))
        out[u] = frozenset(s)
    return out


def rel_tc(r, nodes, reflexive: bool):
    """transitive (or reflexive-transitive) closure of relation r as map"""
    out = {}
    for s in nodes:
        seen = {s} if reflexive else set()
        stack = [s]
        while stack:
            u = stack.pop()
            for v in r.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        if reflexive:
            seen.add(s)
        out[s] = frozenset(seen)
    return out


def rel(ast, adjF, adjR, nodes):
    t = ast["t"]
    if t in ("lbl", "inv"):
        lab = ast["l"] if t == "lbl" else "^" + ast["l"]
        return rel_label(lab, adjF, adjR)
    if t == "seq":
        out = rel_identity(nodes)
        for c in ast["c"]:
            out = rel_compose(out, rel(c, adjF, adjR, nodes), nodes)
        return out
    if t == "alt":
        out = {}
        for c in ast["c"]:
            rc = rel(c, adjF, adjR, nodes)
            out = rel_union(out, rc)
        # fill identity? no: alt has no identity
        for u in nodes:
            out.setdefault(u, frozenset())
        return out
    if t == "star":
        return rel_tc(rel(ast["c"], adjF, adjR, nodes), nodes, True)
    if t == "plus":
        return rel_tc(rel(ast["c"], adjF, adjR, nodes), nodes, False)
    if t == "opt":
        child = rel(ast["c"], adjF, adjR, nodes)
        return rel_union(child, rel_identity(nodes))
    if t == "rng":
        child = rel(ast["c"], adjF, adjR, nodes)
        lo, hi = ast["lo"], ast["hi"]
        acc = rel_identity(nodes) if lo == 0 else {}
        # powers
        p = rel_identity(nodes)
        for k in range(1, hi + 1):
            p = rel_compose(p, child, nodes)
            if k >= lo:
                acc = rel_union(acc, p)
        for u in nodes:
            acc.setdefault(u, frozenset())
        return acc
    raise ValueError(t)


def main():
    iters = int(sys.argv[1]) if len(sys.argv) > 1 else 800
    rng = random.Random(12345)
    bad = 0
    for it in range(iters):
        engine = "graphdb" if it % 2 else "kuzu"
        g = gen_graph(rng, engine)
        nodes = g["nodes"]
        adjF, adjR = build_adj(g["edges"], g["labels"])
        if engine == "kuzu":
            ast, _ = gen_cypher_ast(rng, g["labels"])
        else:
            ast = gen_sparql_ast(rng, g["labels"])
        nfa = build_nfa(ast)
        relm = rel(ast, adjF, adjR, nodes)
        for st in rng.sample(nodes, min(4, len(nodes))):
            r1 = walk_endpoints(nfa, adjF, adjR, st)
            r2 = set(relm.get(st, ()))
            if r1 != r2:
                bad += 1
                if bad <= 5:
                    print("MISMATCH", g["desc"], ast, "start", st)
                    print("  nfa", sorted(r1))
                    print("  rel", sorted(r2))
    print(f"{iters} iters, {bad} reference mismatches")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
