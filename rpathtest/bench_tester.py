"""10-hour benchmark testing on Neo4j / Kùzu / GraphDB with large graphs
imported from the MillenniumDB benchmark repos.

Graphs (faithful to the benchmark repos; sources cloned under /tmp/rpqbench):
  * diamond(scale): the exact diamond generator used by RPQPaper/data and the
    path-query-challenge (Challenge 2): 3*scale+1 nodes N0.. under one label A.
    Long diameter => triggers Kùzu K1 (30-hop truncation) on unbounded A*.
  * wdlike: Wikidata-like graph whose labels are the exact direct properties
    used by the repos' real path queries (path-query-challenge/queries:
    P31,P279,P131,P17,...), Q-entity ids, a long P131 chain + scale-free rest.

Checks (per loaded graph, until a wall-clock budget):
  closure : unbounded 0+ reachability from fixed starts vs exact BFS component
  bounded : [:T*lo..hi] (hi<=12) from starts vs exact level-BFS (Cypher only)
  g1shape : SPARQL alt-then-'?' property paths vs exact level reference
            (GraphDB, wdlike only) - Bug G1 detection on a large graph

Usage:
    python -m rpathtest.bench_tester --engine neo4j --hours 10
    python -m rpathtest.bench_tester --engine kuzu   --hours 10
    python -m rpathtest.bench_tester --engine graphdb --hours 10
"""
from __future__ import annotations

import argparse
import csv
import random
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Set, Tuple

REPO = Path(__file__).resolve().parent.parent
P_LABELS = ["P31", "P279", "P131", "P17", "P40", "P22", "P25", "P1038", "P3373",
            "P37", "P103", "P364", "P407", "P1412", "P2439", "P101", "P425",
            "P641", "P2048", "P2046", "P1083", "P361", "P150", "P106", "P19",
            "P20", "P27", "P26", "P69", "P6", "P4602"]


# ---------------------------------------------------------------------------
# graph builders (benchmark-faithful)
# ---------------------------------------------------------------------------

def build_diamond(scale: int):
    n = 3 * scale + 1
    nodes = [f"N{i}" for i in range(n)]
    edges = []
    for i in range(0, 3 * scale, 3):
        edges += [(f"N{i}", f"N{i+1}", "A"), (f"N{i}", f"N{i+2}", "A"),
                  (f"N{i+1}", f"N{i+3}", "A"), (f"N{i+2}", f"N{i+3}", "A")]
    return nodes, edges


def build_wdlike(rng: random.Random, n_ent: int, chain: int, target: int):
    nodes = [f"Q{i}" for i in range(n_ent)]
    edges = [(f"Q{i}", f"Q{i+1}", "P131") for i in range(chain - 1)]
    while len(edges) < target:
        a = rng.choice(nodes)
        b = a if rng.random() < 0.2 else rng.choice(nodes)
        edges.append((a, b, rng.choice(P_LABELS)))
    return nodes, edges


# ---------------------------------------------------------------------------
# exact references
# ---------------------------------------------------------------------------

def _adj(edges: List[Tuple[str, str, str]], lab: str) -> Dict[str, List[str]]:
    adj: Dict[str, List[str]] = {}
    for s, d, l in edges:
        if l == lab:
            adj.setdefault(s, []).append(d)
    return adj


def full_reach(adj, start: str) -> Set[str]:
    seen, stack = {start}, [start]
    while stack:
        for v in adj.get(stack.pop(), ()):
            if v not in seen:
                seen.add(v)
                stack.append(v)
    return seen


def level_bfs(adj, start: str, lo: int, hi: int) -> Set[str]:
    seen = {start} if lo == 0 else set()
    frontier, dist = {start}, 0
    while frontier and dist < hi:
        nxt = set()
        for u in frontier:
            for v in adj.get(u, ()):
                if dist + 1 >= lo:
                    seen.add(v)
                if dist + 1 < hi:
                    nxt.add(v)
        frontier, dist = nxt, dist + 1
    return seen


# ---------------------------------------------------------------------------
# engines
# ---------------------------------------------------------------------------

class KuzuE:
    def __init__(self, wd: Path):
        import kuzu
        self.wd = Path(wd)
        self.db = kuzu.Database(str(self.wd / "db"))
        self.con = kuzu.Connection(self.db)
        self.con.execute("CREATE NODE TABLE N(id STRING, PRIMARY KEY(id))")
        self._rels: Set[str] = set()

    def load(self, nodes, edges):
        import csv as _csv
        for l in sorted({l for _, _, l in edges}):
            if l not in self._rels:
                self.con.execute(f"CREATE REL TABLE {l}(FROM N TO N)")
                self._rels.add(l)
        self.con.execute("MATCH (n:N) DETACH DELETE n")
        # Cypher CREATE/UNWIND inserts are far too slow at ~1M edges
        # (minutes to tens of minutes); Kuzu's COPY bulk loader is the
        # documented fast path. CSV columns map positionally: node table
        # N(id) <- one col; rel table L(FROM N TO N) <- from,to.
        nd = self.wd / "nodes.csv"
        with open(nd, "w", newline="") as fh:
            for n in nodes:
                fh.write(n + "\n")
        try:
            self.con.execute(f"COPY N FROM '{nd}'")
            by: Dict[str, List[List[str]]] = {}
            for s, d, l in edges:
                by.setdefault(l, []).append([s, d])
            for l, pairs in by.items():
                ef = self.wd / f"edges_{l}.csv"
                with open(ef, "w", newline="") as fh:
                    _csv.writer(fh).writerows(pairs)
                self.con.execute(f"COPY {l} FROM '{ef}'")
        except Exception:
            # fall back to batched Cypher inserts if COPY is unavailable
            for i in range(0, len(nodes), 25_000):
                self.con.execute("UNWIND $ids AS x CREATE (:N {id:x})",
                                 {"ids": nodes[i:i + 25_000]})
            by: Dict[str, List[List[str]]] = {}
            for s, d, l in edges:
                by.setdefault(l, []).append([s, d])
            for l, pairs in by.items():
                for i in range(0, len(pairs), 50_000):
                    self.con.execute(
                        "UNWIND $p AS e MATCH (x:N {id:e[1]}),(y:N {id:e[2]}) "
                        f"CREATE (x)-[:{l}]->(y)",
                        {"p": pairs[i:i + 50_000]})

    def query(self, q):
        res = self.con.execute(q)
        return {str(r[0]) for r in res}

    def close(self):
        try:
            self.db.close()
        except Exception:
            pass
        shutil.rmtree(self.wd, ignore_errors=True)


class Neo4jE:
    def __init__(self, uri):
        from neo4j import GraphDatabase
        self.drv = GraphDatabase.driver(uri, auth=None)

    def load(self, nodes, edges):
        with self.drv.session() as s:
            s.run("MATCH (n) DETACH DELETE n")
            # index on id: without it every edge MATCH is a full label scan
            s.run("CREATE INDEX N_id IF NOT EXISTS FOR (n:N) ON (n.id)")
            for i in range(0, len(nodes), 5000):
                s.run("UNWIND $cs AS x CREATE (:N{id:x})", cs=nodes[i:i+5000])
            by: Dict[str, List[List[str]]] = {}
            for a, b, l in edges:
                by.setdefault(l, []).append([a, b])
            for l, pairs in by.items():
                for i in range(0, len(pairs), 5000):
                    s.run("UNWIND $ps AS p MATCH (x:N{id:p[0]}),(y:N{id:p[1]})"
                          f" CREATE (x)-[:{l}]->(y)", ps=pairs[i:i+5000])

    def query(self, q):
        with self.drv.session() as s:
            return {str(r[0]) for r in s.run(q)}

    def close(self):
        self.drv.close()


class GraphdbE:
    def __init__(self, endpoint: str, repo: str):
        import requests
        self.rq = requests
        self.base = endpoint.rstrip("/")
        self.repo = repo
        self.NS = "http://www.wikidata.org/entity/"
        self.PS = "http://www.wikidata.org/prop/direct/"

    def load(self, nodes, edges):
        r = self.rq.delete(f"{self.base}/repositories/{self.repo}/statements",
                           timeout=1800)
        if r.status_code not in (200, 204):
            raise RuntimeError(f"clear {r.status_code} {r.text[:120]}")
        lines = [f"@prefix : <{self.PS}> ."]
        lines += [f"<{self.NS}{s}> :{l} <{self.NS}{d}> ." for s, d, l in edges]
        # chunk on newline boundaries so each posted turtle is well-formed
        chunk = 200_000
        i = 0
        while i < len(lines):
            part = [f"@prefix : <{self.PS}> ."] + lines[i:i+chunk]
            body = "\n".join(part)
            r = self.rq.post(f"{self.base}/repositories/{self.repo}/statements",
                             data=body.encode(), timeout=1800,
                             headers={"Content-Type": "text/turtle"})
            if r.status_code not in (200, 204):
                raise RuntimeError(f"load {r.status_code} {r.text[:200]}")
            i += chunk

    def query(self, prop_body: str, start: str):
        """?y reachable from <NS+start> by the SPARQL path ``prop_body``,
        where prop_body already uses `:`-prefixed names (e.g. ':A*')."""
        q = (f"PREFIX : <{self.PS}> SELECT ?y WHERE {{ "
             f"<{self.NS}{start}> {prop_body} ?y "
             f"FILTER(strstarts(str(?y),\"{self.NS}\")) }}")
        r = self.rq.post(f"{self.base}/repositories/{self.repo}",
                         data={"query": q}, timeout=1800,
                         headers={"Accept": "application/sparql-results+json"})
        if r.status_code != 200:
            raise RuntimeError(f"query {r.status_code} {r.text[:160]}")
        return {b["y"]["value"].split("/")[-1] for b in r.json()["results"]["bindings"]}


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def run_engine(engine: str, graphs, hours: float, out: Path,
               endpoint: str, repo: str, uri: str):
    start = time.time()
    budget = hours * 3600
    out.mkdir(parents=True, exist_ok=True)
    rows: List[dict] = []
    if engine == "kuzu":
        wd = Path(tempfile.mkdtemp(prefix="bench_kuzu_"))
        eng = KuzuE(wd)
    elif engine == "neo4j":
        eng = Neo4jE(uri)
    else:
        eng = GraphdbE(endpoint, repo)

    def rec(gname, qname, engset, refset, err=""):
        if err:
            status = "query_error"
        elif refset is None:
            status = "ok"
        elif engset == refset:
            status = "ok"
        elif engset < refset:
            status = "under_approx"
        else:
            status = "over_approx" if engset > refset else "diff"
        rows.append({"graph": gname, "query": qname, "engine": engine,
                     "status": status, "n_eng": len(engset),
                     "n_ref": "" if refset is None else len(refset),
                     "detail": err})
        if status != "ok":
            nref = "-" if refset is None else len(refset)
            print(f"  [{gname} {qname}] {status}: eng={len(engset)} "
                  f"ref={nref} {err}")

    def make_eng():
        if engine == "kuzu":
            wd = Path(tempfile.mkdtemp(prefix="bench_kuzu_"))
            return KuzuE(wd)
        if engine == "neo4j":
            return Neo4jE(uri)
        return GraphdbE(endpoint, repo)

    eng = make_eng()
    try:
        cycle = 0
        while time.time() - start < budget:
            gi = graphs[cycle % len(graphs)]
            gname, nodes, edges = gi["name"], gi["nodes"], gi["edges"]
            diamond = gi["diamond"]
            # Kùzu segfaults on repeated in-place reloads; use a fresh DB each
            # time we (re)load a graph.
            if engine == "kuzu" and cycle > 0:
                try:
                    eng.close()
                except Exception:
                    pass
                eng = make_eng()
            try:
                t0 = time.time()
                eng.load(nodes, edges)
                load_ok = True
            except Exception as exc:
                rec(gname, "LOAD", set(), None, str(exc)[:150])
                load_ok = False
            if load_ok:
                lab = "A" if diamond else "P131"
                adj = _adj(edges, lab)
                d_starts = ["N0", f"N{len(nodes)//2}", f"N{len(nodes)-2}"]
                w_starts = [f"Q{i}" for i in (0, 300, 600)]
                # unbounded closure:
                #   * Neo4j  - skipped: [:A*0..] enumerates every trail, and the
                #     benchmark diamonds have exponentially many; it hangs.
                #   * Kùzu   - cheap (30-hop cap, Bug K1); on wdlike only start
                #     on the P131 chain (Q0) to avoid hub walk explosion.
                #   * GraphDB- fine (endpoint-dedup reachability).
                if engine in ("kuzu", "graphdb"):
                    starts = d_starts if diamond else (
                        ["Q0"] if engine == "kuzu" else w_starts)
                    for st in starts:
                        ref = full_reach(adj, st)
                        try:
                            if engine == "graphdb":
                                es = eng.query(f":{lab}*", st)
                            else:
                                es = eng.query(
                                    f"MATCH (x:N)-[r:{lab}*0..]->(y:N) "
                                    f"WHERE x.id='{st}' RETURN DISTINCT y.id")
                            rec(gname, f"closure_{lab}_{st}", es, ref)
                        except Exception as exc:
                            rec(gname, f"closure_{lab}_{st}", set(), ref,
                                str(exc)[:120])
                if engine in ("neo4j", "kuzu"):
                    for st in (d_starts if diamond else w_starts):
                        for lo, hi in [(1, 3), (2, 5), (4, 12)]:
                            ref = level_bfs(adj, st, lo, hi)
                            try:
                                es = eng.query(
                                    f"MATCH (x:N)-[r:{lab}*{lo}..{hi}]->(y:N) "
                                    f"WHERE x.id='{st}' RETURN DISTINCT y.id")
                                rec(gname, f"bounded_{lab}_{st}_{lo}_{hi}",
                                    es, ref)
                            except Exception as exc:
                                rec(gname, f"bounded_{lab}_{st}_{lo}_{hi}",
                                    set(), ref, str(exc)[:120])
                # Neo4j positive control: deep but bounded expansion on the
                # acyclic diamond (no self-loops) - proves no 30-hop cap while
                # staying polynomial (2^(45/3) trails).
                if engine == "neo4j" and diamond and len(nodes) > 45:
                    st, lo, hi = "N0", 0, 45
                    ref = level_bfs(adj, st, lo, hi)
                    try:
                        es = eng.query(
                            f"MATCH (x:N)-[r:{lab}*{lo}..{hi}]->(y:N) "
                            f"WHERE x.id='{st}' RETURN DISTINCT y.id")
                        rec(gname, f"deep_{lab}_{st}_{lo}_{hi}", es, ref)
                    except Exception as exc:
                        rec(gname, f"deep_{lab}_{st}_{lo}_{hi}", set(), ref,
                            str(exc)[:120])
                if engine == "graphdb" and not diamond:
                    for st in [f"Q{i}" for i in (0, 150, 300)]:
                        p0, p1, p2 = P_LABELS[0], P_LABELS[1], P_LABELS[2]
                        a0 = _adj(edges, p0); a1 = _adj(edges, p1)
                        a2 = _adj(edges, p2)
                        set1 = set(a0.get(st, ())) | set(a1.get(st, ()))
                        ref = set(set1)
                        for u in set1:
                            ref |= set(a2.get(u, ()))
                        try:
                            es = eng.query(f"(:{p0}|:{p1})/:{p2}?", st)
                            rec(gname, f"g1_{st}", es, ref)
                        except Exception as exc:
                            rec(gname, f"g1_{st}", set(), ref, str(exc)[:120])
            cycle += 1
            if cycle % 2 == 0:
                with open(out / f"progress_{engine}.log", "a") as fh:
                    fh.write(f"[{time.time()-start:.0f}s] cycles={cycle}\n")
    finally:
        try:
            eng.close()
        except Exception:
            pass

    with open(out / f"bench_{engine}.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["graph", "query", "engine", "status",
                                           "n_eng", "n_ref", "detail"])
        w.writeheader()
        w.writerows(rows)
    c = Counter(r["status"] for r in rows)
    print(f"{engine}: {len(rows)} checks after {time.time()-start:.0f}s -> "
          f"{dict(c)}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--engine", required=True, choices=["neo4j", "kuzu",
                                                        "graphdb"])
    ap.add_argument("--hours", type=float, default=10)
    ap.add_argument("--diamond-scale", type=int, default=50_000)
    ap.add_argument("--wd-entities", type=int, default=120_000)
    ap.add_argument("--wd-edges", type=int, default=900_000)
    ap.add_argument("--wd-chain", type=int, default=45)
    ap.add_argument("--endpoint", default="http://localhost:7200")
    ap.add_argument("--repo", default="rpt")
    ap.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    ap.add_argument("--out", type=Path, default=REPO / "data" / "logs" / "bench")
    args = ap.parse_args(argv)

    rng = random.Random(42)
    graphs = []
    nodes, edges = build_diamond(args.diamond_scale)
    graphs.append({"name": f"diamond_{args.diamond_scale}", "diamond": True,
                   "nodes": nodes, "edges": edges})
    n, e = build_wdlike(rng, args.wd_entities, args.wd_chain, args.wd_edges)
    graphs.append({"name": "wdlike", "diamond": False, "nodes": n, "edges": e})
    for g in graphs:
        print(g["name"], "nodes:", len(g["nodes"]), "edges:", len(g["edges"]),
              flush=True)
    run_engine(args.engine, graphs, args.hours, args.out, args.endpoint,
               args.repo, args.neo4j_uri)


if __name__ == "__main__":
    main()
