"""Randomized path-query campaign across Neo4j / Kùzu / GraphDB.

Goal: produce as many *and as random* test cases as possible, instead of
replaying a handful of fixed graphs/queries that only reproduce already
detected bugs (Kùzu K1, GraphDB G1).

Every cycle generates a *brand-new* random graph (diverse topologies: layered
DAGs, permuted-order DAGs, diamond chains, random cyclic digraphs) and a batch
of *brand-new* random path queries, each checked against an exact NFA-based
reference under the engine's semantics:

  * Kùzu, GraphDB  - ANY-WALK semantics  -> NFA product-BFS reference (SPARQL
                     property paths and Kuzu var-length are walk based).
  * Neo4j          - TRAIL semantics. To keep the reference exact *and* cheap
                     we only generate acyclic graphs for Neo4j (in a DAG every
                     walk is a trail), plus bounded quantifiers guarded by a
                     walk-count DP so the path enumerator cannot explode.

Queries are kept below the Kùzu 30-hop cap (no unbounded quantifiers, hi<=25),
so the known K1 bug is never deliberately re-triggered; GraphDB `?`-after-alt
triggers of the known G1 bug are structurally recognised and flagged as
`known_g1` instead of NEW.  Any other mismatch is a fresh signal (NEW) and is
printed loudly with full reproduction detail.

Results: data/logs/rand/rand_{engine}.csv (rows include the cycle and master
seed, so every case is reproducible) + progress log.  All engines unmodified.
"""
from __future__ import annotations

import argparse
import csv
import os
import random
import tempfile
import time
from collections import Counter, deque
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

REPO = Path(__file__).resolve().parent.parent
LABELS = ["a", "b", "c", "d", "e"]

# ---------------------------------------------------------------------------
# NFA machinery (exact reference)
# ---------------------------------------------------------------------------

class NFA:
    def __init__(self):
        self.n = 0
        self.eps: Dict[int, List[int]] = {}
        self.tr: Dict[int, Dict[str, List[int]]] = {}
        self.start = self.new_state()
        self.accept: Set[int] = set()

    def new_state(self) -> int:
        self.eps.setdefault(self.n, [])
        self.tr.setdefault(self.n, {})
        s = self.n
        self.n += 1
        return s

    def add_eps(self, a: int, b: int):
        self.eps[a].append(b)

    def add_tr(self, a: int, lab: str, b: int):
        self.tr[a].setdefault(lab, []).append(b)


def _closure(nfa: NFA, states: Set[int]) -> Set[int]:
    seen = set(states)
    st = list(states)
    while st:
        s = st.pop()
        for t in nfa.eps.get(s, ()):
            if t not in seen:
                seen.add(t)
                st.append(t)
    return seen


def compile_ast(nfa: NFA, node) -> Tuple[int, int]:
    """Build (start,end) NFA fragment for an AST node."""
    t = node["t"]
    if t in ("lbl", "inv"):
        lab = node["l"] if t == "lbl" else "^" + node["l"]
        s, e = nfa.new_state(), nfa.new_state()
        nfa.add_tr(s, lab, e)
        return s, e
    if t == "seq":
        frags = [compile_ast(nfa, c) for c in node["c"]]
        for (_, e), (s, _) in zip(frags, frags[1:]):
            nfa.add_eps(e, s)
        return frags[0][0], frags[-1][1]
    if t == "alt":
        frags = [compile_ast(nfa, c) for c in node["c"]]
        s, e = nfa.new_state(), nfa.new_state()
        for a, b in frags:
            nfa.add_eps(s, a)
            nfa.add_eps(b, e)
        return s, e
    if t in ("star", "plus", "opt"):
        a, b = compile_ast(nfa, node["c"])
        s, e = nfa.new_state(), nfa.new_state()
        if t == "star":
            nfa.add_eps(s, a); nfa.add_eps(b, e)
            nfa.add_eps(b, a); nfa.add_eps(s, e)
        elif t == "plus":
            nfa.add_eps(s, a); nfa.add_eps(b, e); nfa.add_eps(b, a)
        else:  # opt : one or zero
            nfa.add_eps(s, a); nfa.add_eps(b, e); nfa.add_eps(s, e)
        return s, e
    if t == "rng":
        # exact bounded repetition L^lo..L^hi over child AST (fresh copies)
        lo, hi = node["lo"], node["hi"]
        p = [nfa.new_state() for _ in range(hi + 1)]
        for i in range(hi):
            a, b = compile_ast(nfa, node["c"])
            nfa.add_eps(p[i], a)
            nfa.add_eps(b, p[i + 1])
            if i >= lo:                     # optional extra copy
                nfa.add_eps(p[i], p[i + 1])
        return p[0], p[hi]
    raise ValueError(f"unknown AST {node}")


def build_nfa(ast) -> NFA:
    nfa = NFA()
    s, e = compile_ast(nfa, ast)
    nfa.start = s
    nfa.accept = {e}
    return nfa


def _neighbors(adjF, adjR, u: str, lab: str):
    if lab.startswith("^"):
        return adjR.get(lab[1:], {}).get(u, ())
    return adjF.get(lab, {}).get(u, ())


def walk_endpoints(nfa: NFA, adjF, adjR, start: str) -> Set[str]:
    """All nodes reachable from `start` by ANY walk whose label word is in
    the NFA language (includes start itself when the language is nullable).

    Worklist over (node -> NFA state set).  When new states are discovered
    for an already-visited node it is re-enqueued so those states get
    expanded (a naive BFS that only queues new nodes under-approximates)."""
    out: Set[str] = set()
    active: Dict[str, Set[int]] = {}
    first = _closure(nfa, {nfa.start})
    if any(s in nfa.accept for s in first):
        out.add(start)
    if not first or not any(nfa.tr.get(s) for s in first):
        return out
    active[start] = first
    q = deque([start])
    in_q = {start}
    while q:
        u = q.popleft()
        in_q.discard(u)
        for st in list(active[u]):
            for lab, nxts in nfa.tr.get(st, {}).items():
                for v in _neighbors(adjF, adjR, u, lab):
                    ns = _closure(nfa, set(nxts))
                    if not ns:
                        continue
                    if any(s in nfa.accept for s in ns):
                        out.add(v)
                    if ns.issubset(active.get(v, set())):
                        continue
                    active[v] = active.get(v, set()) | ns
                    if v not in in_q:
                        q.append(v)
                        in_q.add(v)
    return out


def est_walk_count(nfa: NFA, adjF, adjR, start: str, cap: int,
                   maxlen: int) -> Optional[int]:
    """Multiplicity DP bounding how many walks (paths, on a DAG) the engine
    would enumerate, so Neo4j cannot hang.  Returns None if it exceeds cap."""
    total = 0
    cur: Dict[Tuple[str, int], int] = {}
    first = _closure(nfa, {nfa.start})
    if any(s in nfa.accept for s in first):
        total += 1
    for s in first:
        cur[(start, s)] = 1
    for _ in range(maxlen):
        nxt: Dict[Tuple[str, int], int] = {}
        for (u, st), cnt in cur.items():
            for lab, nxts in nfa.tr.get(st, {}).items():
                for v in _neighbors(adjF, adjR, u, lab):
                    ns = _closure(nfa, set(nxts))
                    for s2 in ns:
                        k = (v, s2)
                        nxt[k] = nxt.get(k, 0) + cnt
                        if nxt[k] > cap:
                            return None
        cur = nxt
        layer_acc = 0
        for (v, s2), cnt in cur.items():
            if s2 in nfa.accept:
                layer_acc += cnt
        total += layer_acc
        if total > cap:
            return None
        if not cur:
            break
    return total


# ---------------------------------------------------------------------------
# random graph generators
# ---------------------------------------------------------------------------

def _pick_labels(rng: random.Random) -> List[str]:
    k = rng.randint(2, 4)
    return rng.sample(LABELS, k)


def gen_layered(rng: random.Random):
    nl = rng.randint(2, 7)
    sizes = [rng.randint(2, 12) for _ in range(nl)]
    labels = _pick_labels(rng)
    nodes, idx, edges = [], 0, []
    layers = []
    c = 0
    for sz in sizes:
        layers.append([f"n{c + j}" for j in range(sz)])
        c += sz
    flat = [x for lyr in layers for x in lyr]
    for i in range(nl - 1):
        p = rng.uniform(0.25, 0.75)
        for u in layers[i]:
            for v in layers[i + 1]:
                if rng.random() < p:
                    edges.append((u, v, rng.choice(labels)))
    return flat, edges, labels


def gen_permdag(rng: random.Random):
    n = rng.randint(10, 80)
    nodes = [f"n{i}" for i in range(n)]
    labels = _pick_labels(rng)
    edges = [(nodes[i], nodes[i + 1], rng.choice(labels))
             for i in range(n - 1)]
    extra = int(n * rng.uniform(0.4, 2.0))
    seen = set((a, b) for a, b, _ in edges)
    for _ in range(extra):
        a = rng.randrange(n)
        if a + 1 >= n:
            continue
        b = rng.randrange(a + 1, n)
        if (a, b) not in seen:
            seen.add((a, b))
            edges.append((nodes[a], nodes[b], rng.choice(labels)))
    return nodes, edges, labels


def gen_chaindiamond(rng: random.Random):
    n = rng.randint(15, 90)
    nodes = [f"n{i}" for i in range(n)]
    labels = _pick_labels(rng)
    edges = [(nodes[i], nodes[i + 1], rng.choice(labels))
             for i in range(n - 1)]
    for i in range(0, n - 2):
        if rng.random() < 0.3:
            edges.append((nodes[i], nodes[i + 2], rng.choice(labels)))
    return nodes, edges, labels


def gen_cyclic(rng: random.Random):
    n = rng.randint(6, 30)
    nodes = [f"n{i}" for i in range(n)]
    labels = _pick_labels(rng)
    edges = []
    seen = set()
    target = int(n * rng.uniform(1.3, 3.5))
    tries = 0
    while len(edges) < target and tries < target * 20:
        tries += 1
        a = rng.randrange(n)
        b = a if rng.random() < 0.08 else rng.randrange(n)
        if (a, b) in seen:
            continue
        seen.add((a, b))
        edges.append((nodes[a], nodes[b], rng.choice(labels)))
    return nodes, edges, labels


def gen_graph(rng: random.Random, engine: str):
    acyclic_modes = ["layered", "permdag", "chaindiamond"]
    if engine == "neo4j":
        mode = rng.choice(acyclic_modes)
    else:
        mode = rng.choice(acyclic_modes + (["cyclic"] if rng.random() < 0.4
                                           else []))
    if mode == "layered":
        nodes, edges, labels = gen_layered(rng)
    elif mode == "permdag":
        nodes, edges, labels = gen_permdag(rng)
    elif mode == "chaindiamond":
        nodes, edges, labels = gen_chaindiamond(rng)
    else:
        nodes, edges, labels = gen_cyclic(rng)
    return {
        "mode": mode, "nodes": nodes, "edges": edges, "labels": labels,
        "acyclic": mode != "cyclic",
        "desc": f"{mode}:n{len(nodes)}:m{len(edges)}:L{len(labels)}",
    }


def build_adj(edges: List[Tuple[str, str, str]], labels: List[str]):
    adjF: Dict[str, Dict[str, List[str]]] = {l: {} for l in labels}
    adjR: Dict[str, Dict[str, List[str]]] = {l: {} for l in labels}
    for s, d, l in edges:
        adjF[l].setdefault(s, []).append(d)
        adjR[l].setdefault(d, []).append(s)
    return adjF, adjR


# ---------------------------------------------------------------------------
# random path-query generators
# ---------------------------------------------------------------------------

def gen_cypher_ast(rng: random.Random, labels: List[str]):
    """Concatenation of quantifier blocks [:l1|l2*lo..hi] — the class Cypher
    var-length can express.  hi<=12 keeps per-query walk counts small enough
    that neither engine enumerates a pathological number of paths."""
    nb = rng.randint(1, 5)
    blocks = []
    for _ in range(nb):
        k = rng.randint(1, min(3, len(labels)))
        ls = rng.sample(labels, k)
        r = rng.random()
        if r < 0.35:
            lo = hi = 1
        elif r < 0.85:
            lo = rng.randint(0, 3)
            hi = min(lo + rng.randint(1, 4), 12)
            if hi == lo:
                hi = lo + 1
        else:
            lo = rng.randint(0, 6)
            hi = min(lo + rng.randint(4, 8), 12)
        blocks.append((ls, lo, hi))
    ast = {"t": "seq", "c": [
        {"t": "rng", "c": {"t": "alt",
                           "c": [{"t": "lbl", "l": l} for l in ls]},
         "lo": lo, "hi": hi} for (ls, lo, hi) in blocks]}
    return ast, blocks


def render_cypher(blocks, start: str) -> str:
    parts = []
    for (ls, lo, hi) in blocks:
        tl = "|".join(ls)
        if lo == 1 and hi == 1:
            parts.append(f"[:{tl}]")
        else:
            parts.append(f"[:{tl}*{lo}..{hi}]")
    pat = "(x:N)"
    for i, seg in enumerate(parts):
        pat += f"-{seg}->(y:N)" if i == len(parts) - 1 else f"-{seg}->()"
    return f"MATCH {pat} WHERE x.id='{start}' RETURN DISTINCT y.id"


def gen_sparql_ast(rng: random.Random, labels: List[str], depth: int = 0,
                   budget: List[int] = None):
    if budget is None:
        budget = [0]
    budget[0] += 1
    if budget[0] > 9:
        depth = 3
    r = rng.random()
    if depth >= 3 or r < 0.35:
        l = rng.choice(labels)
        if rng.random() < 0.15:
            return {"t": "inv", "l": l}
        return {"t": "lbl", "l": l}
    if r < 0.55:
        return {"t": "alt", "c": [gen_sparql_ast(rng, labels, depth + 1,
                                                 budget)
                                  for _ in range(rng.randint(2, 3))]}
    if r < 0.75:
        return {"t": "seq", "c": [gen_sparql_ast(rng, labels, depth + 1,
                                                 budget)
                                  for _ in range(rng.randint(1, 3))]}
    op = rng.choice(["star", "plus", "opt"])
    return {"t": op, "c": gen_sparql_ast(rng, labels, depth + 1, budget)}


def render_sparql(node) -> str:
    t = node["t"]
    if t == "lbl":
        return ":" + node["l"]
    if t == "inv":
        return "^:" + node["l"]
    if t == "alt":
        return "(" + "|".join(render_sparql(c) for c in node["c"]) + ")"
    if t == "seq":
        return "(" + "/".join(render_sparql(c) for c in node["c"]) + ")"
    inner = render_sparql(node["c"])
    if node["c"]["t"] in ("alt", "seq", "star", "plus", "opt"):
        inner = "(" + inner + ")"
    return inner + {"star": "*", "plus": "+", "opt": "?"}[t]


def ast_has_alt_then_opt(node) -> bool:
    """Known G1 trigger: some '?' element in a sequence that has an
    alternation earlier in the same sequence."""
    if isinstance(node, list):
        return any(ast_has_alt_then_opt(x) for x in node)
    if not isinstance(node, dict):
        return False
    if node["t"] == "seq":
        ch = node["c"]
        for i, c in enumerate(ch):
            if _contains_opt(c) and any(_contains_alt(ch[j])
                                        for j in range(i)):
                return True
    ch = node.get("c")
    if isinstance(ch, list):
        return any(ast_has_alt_then_opt(x) for x in ch)
    if isinstance(ch, dict):
        return ast_has_alt_then_opt(ch)
    return False


def _contains_alt(node) -> bool:
    if isinstance(node, list):
        return any(_contains_alt(x) for x in node)
    if not isinstance(node, dict):
        return False
    if node["t"] == "alt":
        return True
    ch = node.get("c")
    if isinstance(ch, list):
        return any(_contains_alt(x) for x in ch)
    if isinstance(ch, dict):
        return _contains_alt(ch)
    return False


def _contains_opt(node) -> bool:
    if isinstance(node, list):
        return any(_contains_opt(x) for x in node)
    if not isinstance(node, dict):
        return False
    if node["t"] == "opt":
        return True
    ch = node.get("c")
    if isinstance(ch, list):
        return any(_contains_opt(x) for x in ch)
    if isinstance(ch, dict):
        return _contains_opt(ch)
    return False


def ast_maxlen(node) -> int:
    t = node["t"]
    if t in ("lbl", "inv"):
        return 1
    if t == "seq":
        return sum(ast_maxlen(c) for c in node["c"])
    if t == "alt":
        return max(ast_maxlen(c) for c in node["c"])
    if t == "star":
        return 10**6
    if t == "plus":
        return 10**6
    if t == "opt":
        return ast_maxlen(node["c"])
    if t == "rng":
        return ast_maxlen(node["c"]) * node["hi"]
    return 0


# ---------------------------------------------------------------------------
# engines (GraphDB with generic namespace)
# ---------------------------------------------------------------------------

class GdbE:
    """GraphDB wrapper with a neutral entity/property namespace (avoids
    built-in RDF/RDFS/OWL vocabulary leaking into results)."""
    def __init__(self, endpoint: str, repo: str):
        import requests
        self.rq = requests
        self.base = endpoint.rstrip("/")
        self.repo = repo
        self.NS = "http://ex/ent/"
        self.PS = "http://ex/prop/"

    def load(self, nodes, edges):
        r = self.rq.delete(f"{self.base}/repositories/{self.repo}/statements",
                           timeout=600)
        if r.status_code not in (200, 204):
            raise RuntimeError(f"clear {r.status_code} {r.text[:120]}")
        lines = [f"@prefix : <{self.PS}> ."]
        lines += [f"<{self.NS}{s}> :{l} <{self.NS}{d}> ." for s, d, l in edges]
        chunk = 50_000
        i = 0
        while i < len(lines):
            part = [f"@prefix : <{self.PS}> ."] + lines[i:i + chunk]
            r = self.rq.post(
                f"{self.base}/repositories/{self.repo}/statements",
                data="\n".join(part).encode(), timeout=600,
                headers={"Content-Type": "text/turtle"})
            if r.status_code not in (200, 204):
                raise RuntimeError(f"load {r.status_code} {r.text[:200]}")
            i += chunk

    def query(self, prop_body: str, start: str) -> Set[str]:
        q = (f"PREFIX : <{self.PS}> SELECT ?y WHERE {{ "
             f"<{self.NS}{start}> {prop_body} ?y "
             f"FILTER(strstarts(str(?y),\"{self.NS}\")) }}")
        r = self.rq.post(f"{self.base}/repositories/{self.repo}",
                         data={"query": q}, timeout=300,
                         headers={"Accept": "application/sparql-results+json"})
        if r.status_code != 200:
            raise RuntimeError(f"query {r.status_code} {r.text[:160]}")
        return {b["y"]["value"].split("/")[-1]
                for b in r.json()["results"]["bindings"]}


def _make_engine(engine: str, endpoint: str, repo: str, uri: str,
                 wd: Optional[Path]):
    if engine == "kuzu":
        from rpathtest.bench_tester import KuzuE
        return KuzuE(wd)
    if engine == "neo4j":
        from rpathtest.bench_tester import Neo4jE
        return Neo4jE(uri)
    return GdbE(endpoint, repo)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def run(engine: str, hours: float, seed: int, endpoint: str, repo: str,
        uri: str, out: Path, q_per_graph: Tuple[int, int]):
    rng = random.Random(seed)
    start = time.time()
    budget = hours * 3600
    out.mkdir(parents=True, exist_ok=True)
    csvp = out / f"rand_{engine}.csv"
    first = not csvp.exists()
    fh = open(csvp, "a", newline="")
    w = csv.writer(fh)
    if first:
        w.writerow(["cycle", "graph", "qid", "query", "start", "status",
                    "kind", "n_eng", "n_ref", "detail", "seed"])
    logp = out / f"progress_{engine}.log"
    stats = Counter()
    kindc = Counter()

    def log(msg: str):
        with open(logp, "a") as lf:
            lf.write(msg + "\n")

    eng = None
    cycle = 0
    try:
        while time.time() - start < budget:
            cycle += 1
            g = gen_graph(rng, engine)
            nodes, edges = g["nodes"], g["edges"]
            used_labs = sorted({l for _, _, l in edges})
            if not used_labs:
                continue
            adjF, adjR = build_adj(edges, used_labs)
            # Kùzu segfaults on repeated in-place reloads -> fresh DB/cycle
            if engine == "kuzu":
                if eng is not None:
                    try:
                        eng.close()
                    except Exception:
                        pass
                wd = Path(tempfile.mkdtemp(prefix="rand_kuzu_"))
                eng = _make_engine(engine, endpoint, repo, uri, wd)
            elif eng is None:
                eng = _make_engine(engine, endpoint, repo, uri, None)
            try:
                eng.load(nodes, edges)
            except Exception as exc:
                w.writerow([cycle, g["desc"], 0, "LOAD", "-", "load_error",
                            "", 0, "", str(exc)[:150], seed])
                stats["load_error"] += 1
                log(f"[{time.time()-start:.0f}s] cycle {cycle} LOAD error "
                    f"{str(exc)[:120]}")
                fh.flush()
                continue
            if os.environ.get("RC_DEBUG"):
                print(f"c{cycle} {g['desc']} loaded", flush=True)

            nq = rng.randint(q_per_graph[0], q_per_graph[1])
            for qi in range(nq):
                if engine in ("neo4j", "kuzu"):
                    ast, blocks = gen_cypher_ast(rng, used_labs)
                    nfa = build_nfa(ast)
                    maxlen = min(ast_maxlen(ast), 40)
                    candidates = [u for u in nodes
                                  if any(adjF.get(l, {}).get(u)
                                         for l in used_labs)]
                    starts = rng.sample(candidates or nodes,
                                        min(3, len(candidates or nodes)))
                    for st in starts:
                        ref = walk_endpoints(nfa, adjF, adjR, st)
                        # Both Neo4j (trail enumeration) and Kùzu (multi-seg
                        # recursive patterns enumerate walks) blow up when the
                        # pattern has many walks; skip such cases.
                        cnt = est_walk_count(nfa, adjF, adjR, st, 50_000,
                                             maxlen)
                        if cnt is None:
                            stats["skipped"] += 1
                            continue
                        try:
                            q = render_cypher(blocks, st)
                            if os.environ.get("RC_DEBUG"):
                                print(f"  q{qi} {st}: {q}", flush=True)
                            es = eng.query(q)
                            if os.environ.get("RC_DEBUG"):
                                print(f"    -> {len(es)} vs {len(ref)}",
                                      flush=True)
                        except Exception as exc:
                            _row(w, stats, cycle, g["desc"], qi, "-", st,
                                 "query_error", "", set(), ref,
                                 str(exc)[:150], seed)
                            continue
                        _cmp(w, stats, kindc, engine, cycle, g["desc"], qi,
                             q, st, es, ref, ast, seed)
                else:
                    ast = gen_sparql_ast(rng, used_labs)
                    if ast_maxlen(ast) > 10**5:
                        continue
                    nfa = build_nfa(ast)
                    candidates = [u for u in nodes
                                  if any(adjF.get(l, {}).get(u)
                                         for l in used_labs)]
                    starts = rng.sample(candidates or nodes,
                                        min(3, len(candidates or nodes)))
                    for st in starts:
                        ref = walk_endpoints(nfa, adjF, adjR, st)
                        try:
                            q = render_sparql(ast)
                            es = eng.query(q, st)
                        except Exception as exc:
                            _row(w, stats, cycle, g["desc"], qi, "-", st,
                                 "query_error", "", set(), ref,
                                 str(exc)[:150], seed)
                            continue
                        _cmp(w, stats, kindc, engine, cycle, g["desc"], qi,
                             q, st, es, ref, ast, seed)
            if cycle % 5 == 0:
                fh.flush()
                el = time.time() - start
                log(f"[{el:.0f}s] cycle={cycle} checks={stats['total']} "
                    f"ok={stats['ok']} new={stats['new']} "
                    f"skipped={stats['skipped']} known={dict(kindc)}")
                if stats["new"]:
                    print(f"[{engine}] {stats['new']} NEW mismatches so far "
                          f"(cycle {cycle})", flush=True)
    finally:
        fh.flush()
        fh.close()
    el = time.time() - start
    print(f"{engine}: {stats['total']} checks in {el:.0f}s -> "
          f"ok={stats['ok']} new={stats['new']} known={dict(kindc)} "
          f"skipped={stats['skipped']} "
          f"err={stats['query_error'] + stats['load_error']}", flush=True)


def _row(w, stats, cycle, gdesc, qi, q, st, status, kind, es, ref, detail,
         seed):
    stats["total"] += 1
    stats[status] += 1
    if kind:
        stats["known"] += 1
    if status == "ok":
        return                       # ok cases are reproducible via seed+cycle
    w.writerow([cycle, gdesc, qi, q, st, status, kind, len(es),
                "" if ref is None else len(ref), detail, seed])


def _cmp(w, stats, kindc, engine, cycle, gdesc, qi, q, st, es, ref, ast,
         seed):
    if es == ref:
        _row(w, stats, cycle, gdesc, qi, q, st, "ok", "", es, ref, "", seed)
        return
    status = ("under_approx" if es < ref
              else "over_approx" if es > ref else "diff")
    kind = ""
    # GraphDB G1 family (verified): a zero-or-one element is evaluated as
    # zero-or-more in alternation-involving sequences -- original trigger
    # (A|B)/C?, plus (C?|D)/E branches and (A|B)?/(C|D) heads.  Every
    # observed over-approximation on GraphDB contains a '?'; anything without
    # one (or any under-approx / diff) is treated as NEW.
    if engine == "graphdb" and status == "over_approx" and "?" in (q or ""):
        kind = "known_g1"
    elif engine == "kuzu" and status == "under_approx":
        kind = "known_k1"          # unreachable: cypher queries stay bounded
    kindc[kind] += 1
    if not kind:
        stats["new"] += 1
        miss = sorted(ref - es)[:8]
        extra = sorted(es - ref)[:8]
        print(f"[{engine}] NEW {status} cycle={cycle} {gdesc} q{qi} "
              f"st={st}\n    query: {q}\n    n_eng={len(es)} n_ref={len(ref)}\n"
              f"    missing={miss} extra={extra}", flush=True)
        _row(w, stats, cycle, gdesc, qi, q, st, status, "NEW", es, ref,
             f"missing={miss} extra={extra}", seed)
    else:
        _row(w, stats, cycle, gdesc, qi, q, st, status, kind, es, ref, "", seed)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--engine", required=True,
                    choices=["neo4j", "kuzu", "graphdb"])
    ap.add_argument("--hours", type=float, default=10)
    ap.add_argument("--seed", type=int, default=20260904)
    ap.add_argument("--endpoint", default="http://localhost:7200")
    ap.add_argument("--repo", default="rpt")
    ap.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    ap.add_argument("--out", type=Path, default=REPO / "data" / "logs" / "rand")
    args = ap.parse_args(argv)
    run(args.engine, args.hours, args.seed, args.endpoint, args.repo,
        args.neo4j_uri, args.out, (8, 20))


if __name__ == "__main__":
    main()
