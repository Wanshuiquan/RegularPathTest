"""Generalized *sublanguage-inclusion* oracle (see note.md, "more general").

If L(S) ⊆ L(R) then every pattern-walk in S is also a pattern-walk in R, so
for ANY-WALK semantics  R_G(S) ⊆ R_G(R).  We generate a random expression R
and a strict, non-empty sublanguage S of L(R) ("enumerate sublanguages of R,
not empty, not equal to L(R)"), run both single-pattern queries on the same
graph, and check:

  * inclusion:   engine(S) ⊆ engine(R)                 (the oracle)
  * reference:   engine(S) == R_G(S) and engine(R) == R_G(R)
                 (exact Thompson-NFA reference; catches whole-language
                  over-approximations such as GraphDB G1 / MDB Bug 3, and
                  under-approximations such as MDB Bug 2)

Sublanguage constructions (guaranteed strict by construction, S non-empty):
  branch      R = B1|...|Bk,   S = proper non-empty subset of {B1..Bk}
  opt_tail    R = P/(T)?,      S = P              (P, T clean, non-nullable)
  g1          R = (a|b)/M/(x)? , S = (a|b)/M      (alternation then `?` tail)
  bug3        R = (:p+/:q)*,   S = :p+/:q          (MDB Bug-3 shape)
  nl          R = (:p)?/:q,    S = :q              (ε-leading; MDB Bug-2 shape)

For the var-length-only engines (Neo4j, Kùzu) the expressible sublanguages
are single recursive patterns:
  interval    R = T^[lo..hi],  S = T^[lo..hi-1]    (shrink upper bound)
  labelsub    R = (L1|..|Lk)^[lo..hi], S = (subset)^[lo..hi]

Engine adapters: mdb (full RPE, MQL), graphdb (full RPE, SPARQL 1.1),
neo4j / kuzu (restricted var-length, Cypher).

Two generation modes for the full-RPE engines (no z3 anywhere — sublanguages
are obtained by pure structural restriction, per note.md):
  --mode enumerate (default, the note.md pipeline):
      construct a random regex r; enumerate ALL its non-empty proper
      sublanguages S_1..S_k (branch subsets, prefix cuts, shrunk repetition
      ranges, weakened quantifiers, at any depth); test each
      p in L(S_i) => p in L(r).
  --mode kinds: one random S per targeted kind (branch/opt_tail/g1/bug3/nl/gen).

Usage:
    python -m rpathtest.sublang_tester --engine graphdb --graphs 6 \
        --per-graph 30 --seed 1 --out OUT.csv --mismatch-dir OUT/
    python -m rpathtest.sublang_tester --engine mdb --mdb /tmp/mdb/build/bin/mdb ...
    python -m rpathtest.sublang_tester --engine neo4j ...
    python -m rpathtest.sublang_tester --engine kuzu ...
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import tempfile
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .graph import Graph, gen_graph_varied
from .ref import reachability_pairs
from .rpe import (Alt, Atom, Opt, Plus, RPE, Repeat, Seq, Star,
                  gen_clean_half, min_len, to_mql)

REPO = Path(__file__).resolve().parent.parent
ALPHABET = ["a", "b", "c", "d", "e", "f"]

# ---------------------------------------------------------------------------
# full-RPE sublanguage case generation (MillenniumDB / GraphDB)
# ---------------------------------------------------------------------------

def _clean_piece(alpha, rng, depth=1) -> RPE:
    return gen_clean_half(alpha, depth, rng, allow_inverse=True,
                          allow_rep=False)


def _two_labels(alpha, rng):
    if len(alpha) >= 2:
        return rng.sample(alpha, 2)
    return [alpha[0], alpha[0]]


# ---------------------------------------------------------------------------
# general structural restriction: sublanguages of arbitrary sub-expressions
# ---------------------------------------------------------------------------

def _paths(e: RPE, prefix=()):
    """Yield (path, node) over the whole AST. path steps are (attr, index)."""
    yield prefix, e
    if isinstance(e, Seq) or isinstance(e, Alt):
        for i, p in enumerate(e.parts):
            yield from _paths(p, prefix + (("parts", i),))
    elif isinstance(e, (Star, Plus, Opt, Repeat)):
        yield from _paths(e.child, prefix + (("child", None),))


def _get_at(root, path):
    obj = root
    for attr, idx in path:
        obj = getattr(obj, attr)
        if idx is not None:
            obj = obj[idx]
    return obj


def _replace_at(root, path, new_node):
    import copy
    root = copy.deepcopy(root)
    if not path:
        return new_node
    parent = _get_at(root, path[:-1])
    attr, idx = path[-1]
    if idx is None:
        setattr(parent, attr, new_node)
    else:
        getattr(parent, attr)[idx] = new_node
    return root


def _strict_of(node: RPE, rng: random.Random):
    """A random strict-sublanguage expression of ``node`` (or None)."""
    if isinstance(node, Alt) and len(node.parts) >= 2:
        texts = [to_mql(p) for p in node.parts]
        idxs = list(range(len(node.parts)))
        rng.shuffle(idxs)
        keep_n = rng.randint(1, len(node.parts) - 1)
        keep, drop = sorted(idxs[:keep_n]), idxs[keep_n:]
        kept_texts = {texts[i] for i in keep}
        if any(texts[i] not in kept_texts for i in drop):
            parts = [node.parts[i] for i in keep]
            return Alt(parts) if len(parts) > 1 else parts[0]
        return None
    if isinstance(node, Repeat) and node.hi is not None and node.hi > node.lo:
        lo, hi = node.lo, node.hi
        mode = rng.choice(["drop_hi", "drop_lo", "both"])
        if mode == "drop_hi":
            slo, shi = lo, hi - 1
        elif mode == "drop_lo":
            slo, shi = lo + 1, hi
        else:
            slo, shi = lo + 1, hi - 1
        if shi < slo:            # keep it a valid, still-strict interval
            slo, shi = lo, hi - 1
        if (slo, shi) == (lo, hi):
            return None
        return Repeat(node.child, slo, shi)
    if isinstance(node, Star):
        return Opt(node.child) if rng.random() < 0.5 else Plus(node.child)
    if isinstance(node, Plus):
        return node.child
    if isinstance(node, Opt):
        return node.child
    return None


def general_restrict(R: RPE, rng: random.Random):
    """S = R with one random sub-expression replaced by a strict sublanguage."""
    nodes = list(_paths(R))
    rng.shuffle(nodes)
    for path, node in nodes:
        s = _strict_of(node, rng)
        if s is not None and to_mql(s) != to_mql(node):
            return _replace_at(R, path, s)
    return None


# ---------------------------------------------------------------------------
# note.md pipeline: enumerate ALL sublanguages of a random regex r and test
#   p in L(S) => p in L(r)   for each S (no z3 — pure structural restriction)
# ---------------------------------------------------------------------------

def _strict_options(node: RPE) -> List[RPE]:
    """All one-step strict-sublanguage expressions of ``node`` (bounded)."""
    opts: List[RPE] = []
    if isinstance(node, Alt) and 2 <= len(node.parts) <= 4:
        n = len(node.parts)
        for mask in range(1, (1 << n) - 1):        # all non-empty proper subsets
            keep = [node.parts[i] for i in range(n) if (mask >> i) & 1]
            o = Alt(keep) if len(keep) > 1 else keep[0]
            if to_mql(o) != to_mql(node):
                opts.append(o)
        return opts
    if isinstance(node, Seq) and len(node.parts) >= 2:
        # drop any single non-nullable trailing part -> strict prefix language
        for j in range(len(node.parts) - 1, 0, -1):
            if min_len(node.parts[j]) > 0:
                o = Seq(node.parts[:j]) if j > 1 else node.parts[0]
                if to_mql(o) != to_mql(node):
                    opts.append(o)
                break
        return opts
    if isinstance(node, Repeat) and node.hi is not None and node.hi > node.lo:
        lo, hi = node.lo, node.hi
        for slo in range(lo, hi + 1):
            for shi in range(slo, hi + 1):
                if (slo, shi) == (lo, hi):
                    continue
                opts.append(Repeat(node.child, slo, shi))
        return opts[:24]
    if isinstance(node, Repeat) and node.hi is None:   # unbounded {lo,}
        for hi in range(node.lo, node.lo + 3):          # bounded subsets
            opts.append(Repeat(node.child, node.lo, hi))
        return opts
    if isinstance(node, Star):
        return [Opt(node.child), Plus(node.child)]
    if isinstance(node, Plus):
        return [node.child]
    if isinstance(node, Opt):
        return [node.child]
    return opts


def enumerate_sublanguages(R: RPE, limit: int = 60) -> List[RPE]:
    """All strict non-empty sublanguages of L(R) by one-step restriction at
    any depth (deduped by text). Returns up to ``limit`` of them."""
    out: List[RPE] = []
    seen = {to_mql(R)}
    for path, node in _paths(R):
        for opt in _strict_options(node):
            S = _replace_at(R, path, opt)
            t = to_mql(S)
            if t not in seen:
                seen.add(t)
                out.append(S)
                if len(out) >= limit:
                    return out
    return out


def gen_enumerate(n_graphs: int, per_graph: int, seed: int,
                  allow_rep: bool = False, max_subs: int = 60):
    """Pipeline: for each random clean R, enumerate all sublanguages S and
    emit one test case per (S, R). Returns (cases, {gid: Graph})."""
    rng = random.Random(seed)
    cases: List[dict] = []
    graphs: Dict[int, Graph] = {}
    case_id = 0
    for gid in range(n_graphs):
        g = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = g
        if not g.edge_types:
            continue
        used = sorted(g.edge_types)
        alpha = used + [x for x in ALPHABET if x not in used][:1]
        depth = rng.randint(2, 3)
        for _ in range(per_graph):
            R = gen_clean_half(alpha, depth, rng, allow_inverse=True,
                               allow_nullable_leading=False, allow_rep=allow_rep)
            subs = enumerate_sublanguages(R, limit=max_subs)
            for S in subs:
                case_id += 1
                if not (set(reachability_pairs(g, S))
                        <= set(reachability_pairs(g, R))):
                    continue          # defensive: must hold by construction
                cases.append({"case_id": case_id, "graph_id": gid,
                              "kind": "enum", "S": S, "R": R,
                              "ref_S": sorted(reachability_pairs(g, S)),
                              "ref_R": sorted(reachability_pairs(g, R)),
                              "S_text": to_mql(S), "R_text": to_mql(R)})
    return cases, graphs


def build_full_case(rng: random.Random, alpha: List[str], kind: str,
                    case_id: int, gid: int, present: Optional[List[str]] = None,
                    nl_pair=None, bug3_pair=None, allow_rep: bool = False) -> Optional[dict]:
    """Build one (S, R) case of the given kind. None if not applicable."""
    if kind in ("branch", "opt_tail", "g1"):
        def piece():
            return _clean_piece(alpha, rng)
        if kind == "branch":
            k = rng.randint(2, 3)
            branches = [piece() for _ in range(k)]
            # ensure at least two textually distinct branches
            seen = {to_mql(b) for b in branches}
            while len(seen) < 2 and len(branches) < 5:
                branches.append(piece())
                seen.add(to_mql(branches[-1]))
            if len(seen) < 2:
                return None
            R = Alt(branches)
            m = rng.randint(1, len(branches) - 1)
            chosen = rng.sample(branches, m)
            S = Alt(chosen) if len(chosen) > 1 else chosen[0]
        elif kind == "opt_tail":
            P = piece()
            T = piece()
            R = Seq([P, Opt(T)])
            S = P
        else:  # g1
            a, b = _two_labels(alpha, rng)
            mid = piece()
            x = rng.choice(alpha)
            R = Seq([Alt([Atom(a), Atom(b)]), mid, Opt(Atom(x))])
            S = Seq([Alt([Atom(a), Atom(b)]), mid])
        return {"case_id": case_id, "graph_id": gid, "kind": kind,
                "S": S, "R": R, "ref_S": None, "ref_R": None}
    if kind == "bug3":            # MDB Bug-3 shape: nullable star prefix
        if bug3_pair:
            p, q = bug3_pair
        else:
            p, q = _two_labels(alpha, rng)
        body = Seq([Plus(Atom(p)), Atom(q)])
        R = Star(body)
        S = body
        return {"case_id": case_id, "graph_id": gid, "kind": kind,
                "S": S, "R": R, "ref_S": None, "ref_R": None}
    if kind == "nl":              # MDB Bug-2 shape: WHOLE-nullable free start
        if nl_pair:
            p, q = nl_pair
        else:
            pool = present or alpha
            p, q = rng.sample(pool, 2) if len(pool) >= 2 else (pool[0], pool[0])
        # R = (p?)/(q?) is whole-nullable: free-start seeding (first atom p)
        # drops ε self-pairs and q-only matches at nodes without a p-out edge.
        R = Seq([Opt(Atom(p)), Opt(Atom(q))])
        S = Atom(q)                 # {q} is a strict sublanguage of L(R)
        return {"case_id": case_id, "graph_id": gid, "kind": kind,
                "S": S, "R": R, "ref_S": None, "ref_R": None}
    if kind == "gen":             # general regex + general structural S ⊆ R
        # R is drawn from the FULL grammar (with bounded repetition when
        # allow_rep) but kept clean (min_len>=1, leading concrete) so single
        # free-start patterns are exact on both MDB and GraphDB.
        depth = rng.randint(2, 3)
        for _ in range(80):
            R = gen_clean_half(alpha, depth, rng, allow_inverse=True,
                               allow_nullable_leading=False,
                               allow_rep=allow_rep)
            if to_mql(R).count("{") > 0 and not allow_rep:
                continue            # {m,n} not expressible in SPARQL
            S = general_restrict(R, rng)
            if S is not None and to_mql(S) != to_mql(R):
                return {"case_id": case_id, "graph_id": gid, "kind": kind,
                        "S": S, "R": R, "ref_S": None, "ref_R": None}
        return None
    raise ValueError(kind)


def gen_full(n_graphs: int, per_graph: int, seed: int, kinds: List[str],
             allow_rep: bool = False):
    """Generate full-RPE (S, R) cases. Returns (cases, {gid: Graph})."""
    rng = random.Random(seed)
    cases: List[dict] = []
    graphs: Dict[int, Graph] = {}
    case_id = 0
    for gid in range(n_graphs):
        g = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = g
        if not g.edge_types:
            continue
        used = sorted(g.edge_types)
        alpha = used + [x for x in ALPHABET if x not in used][:1]
        # per-label edge counts (for Bug-2 "rare prefix label" biasing)
        counts: Dict[str, int] = {}
        for _, _, lab in g.edges:
            counts[lab] = counts.get(lab, 0) + 1
        for _ in range(per_graph):
            case_id += 1
            kind = kinds[(case_id - 1) % len(kinds)]
            nl_pair = bug3_pair = None
            if kind == "nl" and used:
                # p = rarest present label, q = any other present label
                rare = min(counts, key=counts.get)
                others = [x for x in used if x != rare]
                q = rng.choice(others) if others else rare
                nl_pair = (rare, q)
            elif kind == "bug3" and len(used) >= 2:
                p, q = rng.sample(used, 2)
                bug3_pair = (p, q)
            c = build_full_case(rng, alpha, kind, case_id, gid, present=used,
                                nl_pair=nl_pair, bug3_pair=bug3_pair,
                                allow_rep=allow_rep)
            if c is None:
                case_id -= 1
                continue
            c["ref_S"] = sorted(reachability_pairs(g, c["S"]))
            c["ref_R"] = sorted(reachability_pairs(g, c["R"]))
            c["S_text"] = to_mql(c["S"])
            c["R_text"] = to_mql(c["R"])
            cases.append(c)
    return cases, graphs


# ---------------------------------------------------------------------------
# restricted var-length case generation (Neo4j / Kùzu)
# ---------------------------------------------------------------------------

def build_restricted_case(rng: random.Random, used: List[str], kind: str,
                          case_id: int, gid: int, max_hi: int = 4):
    if kind == "labelsub" and len(used) < 2:
        return None
    lab = rng.choice(used)
    lo = rng.randint(0, 1)
    hi = lo + rng.randint(1, 3)
    hi = min(hi, max_hi)
    if hi <= lo:
        return None
    if kind == "interval":
        labels = [lab]
        slo, shi = lo, hi - 1            # strict: drop the top length
    else:  # labelsub: same interval, fewer allowed labels per step
        k = min(len(used), 3)
        big = sorted(rng.sample(used, k))
        small = sorted(rng.sample(big, rng.randint(1, k - 1)))
        if not small or len(small) == len(big):
            small = big[:1]
        labels_big, labels_small = big, small
        slo, shi = lo, hi
        labels = None                    # handled below
    if kind == "interval":
        S = Repeat(Atom(labels[0]), slo, shi)
        R = Repeat(Atom(labels[0]), lo, hi)
        lab_S, lab_R = labels[0], labels[0]
    else:
        S = Repeat(Alt([Atom(x) for x in labels_small]), slo, shi)
        R = Repeat(Alt([Atom(x) for x in labels_big]), lo, hi)
        lab_S, lab_R = "|".join(labels_small), "|".join(labels_big)
    return {"case_id": case_id, "graph_id": gid, "kind": kind,
            "S": S, "R": R, "ref_S": None, "ref_R": None,
            "lab_S": lab_S, "lab_R": lab_R,
            "I_S": f"[{slo},{shi}]", "I_R": f"[{lo},{hi}]"}


def gen_restricted(n_graphs: int, per_graph: int, seed: int,
                   kinds: List[str], max_hi: int = 4):
    rng = random.Random(seed)
    cases: List[dict] = []
    graphs: Dict[int, Graph] = {}
    case_id = 0
    for gid in range(n_graphs):
        g = gen_graph_varied(rng, ALPHABET)
        graphs[gid] = g
        if not g.edge_types:
            continue
        used = sorted(g.edge_types)
        for _ in range(per_graph):
            case_id += 1
            kind = kinds[(case_id - 1) % len(kinds)]
            c = build_restricted_case(rng, used, kind, case_id, gid, max_hi)
            if c is None:
                case_id -= 1
                continue
            c["ref_S"] = sorted(reachability_pairs(g, c["S"]))
            c["ref_R"] = sorted(reachability_pairs(g, c["R"]))
            c["S_text"] = f"{c['lab_S']}^{c['I_S']}"
            c["R_text"] = f"{c['lab_R']}^{c['I_R']}"
            cases.append(c)
    return cases, graphs


# ---------------------------------------------------------------------------
# status bookkeeping
# ---------------------------------------------------------------------------

def status_for(S_eng, R_eng, ref_S, ref_R, flag_spurious_only: bool):
    """Return (status, detail). ref_* are sets."""
    flags = []
    extra_S = S_eng - ref_S
    miss_S = ref_S - S_eng
    extra_R = R_eng - ref_R
    miss_R = ref_R - R_eng
    if flag_spurious_only:            # trail engines: under-approx is normal
        if extra_S:
            flags.append("s_ref_mismatch")
        if extra_R:
            flags.append("r_ref_mismatch")
    else:
        if extra_S or miss_S:
            flags.append("s_ref_mismatch")
        if extra_R or miss_R:
            flags.append("r_ref_mismatch")
    if not (S_eng <= R_eng):
        flags.append("inclusion_mismatch")
    detail = (f"s_extra={sorted(extra_S)[:6]} s_miss={sorted(miss_S)[:6]} "
              f"r_extra={sorted(extra_R)[:6]} r_miss={sorted(miss_R)[:6]} "
              f"S_notin_R={sorted(S_eng - R_eng)[:6]}")
    return ("ok" if not flags else "_".join(flags)), detail


def write_rows(out_csv: Path, rows: List[dict]):
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["case_id", "graph_id", "kind",
                                          "S", "R", "status", "detail"])
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in
                        ["case_id", "graph_id", "kind", "S", "R",
                         "status", "detail"]})


# ---------------------------------------------------------------------------
# engine runners
# ---------------------------------------------------------------------------

def run_mdb(cases, graphs, out_csv, mismatch_dir, mdb_exe, work_dir, port):
    from .mdb import MDB, MdbError

    def pairs(rows):
        out = set()
        for row in rows:
            if len(row) >= 2:
                out.add((row[0], row[1]))
        return out

    by_g: Dict[int, list] = {}
    for c in cases:
        by_g.setdefault(c["graph_id"], []).append(c)
    rows = []
    mismatch_dir.mkdir(parents=True, exist_ok=True)
    for gid, group in sorted(by_g.items()):
        db = MDB(exe=mdb_exe, port=port, work_dir=work_dir)
        try:
            db.import_qm(gid, graphs[gid].to_qm())
            db.start_server()
        except MdbError as exc:
            print(f"[g{gid}] db setup failed: {exc}")
            db.close()
            continue
        try:
            for c in group:
                qS = f"MATCH (?a)=[{c['S_text']}]=>(?c) RETURN DISTINCT ?a,?c"
                qR = f"MATCH (?a)=[{c['R_text']}]=>(?c) RETURN DISTINCT ?a,?c"
                res = {}
                for lab, q in (("S", qS), ("R", qR)):
                    try:
                        _, rowsq = db.run_query(q)
                        res[lab] = pairs(rowsq)
                    except MdbError as exc:
                        if not db.is_alive():
                            db.stop_server()
                            try:
                                db.start_server()
                            except MdbError:
                                res[lab] = None
                            res.setdefault("crash", []).append(lab)
                        else:
                            res[lab] = None
                            res.setdefault("qerr", []).append((lab, str(exc)[:120]))
                if "crash" in res or "qerr" in res:
                    rows.append({"case_id": c["case_id"], "graph_id": gid,
                                 "kind": c["kind"], "S": c["S_text"],
                                 "R": c["R_text"], "status": "query_error",
                                 "detail": str(res)[:200]})
                    continue
                status, detail = status_for(
                    res["S"], res["R"], set(c["ref_S"]), set(c["ref_R"]),
                    flag_spurious_only=False)
                if status != "ok":
                    print(f"  [{c['case_id']}] {c['kind']} {status}: "
                          f"{detail[:180]}")
                    (mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({"case_id": c["case_id"], "graph_id": gid,
                                    "kind": c["kind"], "S": c["S_text"],
                                    "R": c["R_text"],
                                    "eng_S": sorted(res["S"]),
                                    "eng_R": sorted(res["R"]),
                                    "ref_S": sorted(set(c["ref_S"])),
                                    "ref_R": sorted(set(c["ref_R"])),
                                    "detail": detail}, indent=1),
                        encoding="utf-8")
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "kind": c["kind"], "S": c["S_text"],
                             "R": c["R_text"], "status": status,
                             "detail": detail if status != "ok" else ""})
        finally:
            db.close()
    write_rows(out_csv, rows)


def run_graphdb(cases, graphs, out_csv, mismatch_dir, endpoint, repo):
    from .sparql_tester import SparqlEndpoint, graph_to_turtle
    ep = SparqlEndpoint(endpoint, repo)
    by_g: Dict[int, list] = {}
    for c in cases:
        by_g.setdefault(c["graph_id"], []).append(c)
    rows = []
    mismatch_dir.mkdir(parents=True, exist_ok=True)
    pre = ep  # noqa - placeholder
    for gid, group in sorted(by_g.items()):
        ep.clear()
        ep.load(graph_to_turtle(graphs[gid]))
        for c in group:
            PREFIX = "http://rpt.example.org#"
            qS = (f"PREFIX : <{PREFIX}> SELECT ?a ?c WHERE "
                  f"{{ ?a {c['S_text']} ?c }}")
            qR = (f"PREFIX : <{PREFIX}> SELECT ?a ?c WHERE "
                  f"{{ ?a {c['R_text']} ?c }}")
            res = {}
            ok = True
            for lab, q in (("S", qS), ("R", qR)):
                try:
                    res[lab] = ep.select(q)
                except Exception as exc:  # noqa: BLE001
                    res[lab] = None
                    ok = False
                    res.setdefault("qerr", []).append(f"{lab}: {str(exc)[:120]}")
            if not ok:
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "kind": c["kind"], "S": c["S_text"],
                             "R": c["R_text"], "status": "query_error",
                             "detail": str(res.get("qerr"))[:200]})
                continue
            status, detail = status_for(
                res["S"], res["R"], set(c["ref_S"]), set(c["ref_R"]),
                flag_spurious_only=False)
            if status != "ok":
                print(f"  [{c['case_id']}] {c['kind']} {status}: {detail[:180]}")
                (mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                    json.dumps({"case_id": c["case_id"], "graph_id": gid,
                                "kind": c["kind"], "S": c["S_text"],
                                "R": c["R_text"],
                                "eng_S": sorted(res["S"]),
                                "eng_R": sorted(res["R"]),
                                "ref_S": sorted(set(c["ref_S"])),
                                "ref_R": sorted(set(c["ref_R"])),
                                "detail": detail}, indent=1), encoding="utf-8")
            rows.append({"case_id": c["case_id"], "graph_id": gid,
                         "kind": c["kind"], "S": c["S_text"],
                         "R": c["R_text"], "status": status,
                         "detail": detail if status != "ok" else ""})
    write_rows(out_csv, rows)


def graph_to_cypher_plain(graph: Graph, type_map: Dict[str, str]) -> str:
    parts = []
    for n in graph.nodes:
        parts.append(f"CREATE (:N{{id:'{n}'}})")
    for s, d, lab in graph.edges:
        t = type_map[lab]
        parts.append(f"MATCH (a:N{{id:'{s}'}}),(b:N{{id:'{d}'}})"
                     f" CREATE (a)-[:{t}]->(b)")
    return "\n".join(parts)


def var_rel_str(lab: str, lo: int, hi: int, upper: bool = False) -> str:
    toks = [x.upper() if upper else x for x in lab.split("|")]
    return ":" + "|".join(toks) + f"*{lo}..{hi}"


def run_neo4j(cases, graphs, out_csv, mismatch_dir, uri):
    from .neo4j_tester import TYPE_MAP

    class N4:
        def __init__(self):
            from neo4j import GraphDatabase
            self.driver = GraphDatabase.driver(uri, auth=None)
        def clear(self):
            with self.driver.session() as s:
                s.run("MATCH (n) DETACH DELETE n")
        def load(self, cy):
            with self.driver.session() as s:
                for stmt in cy.splitlines():
                    if stmt.strip():
                        s.run(stmt)
        def reach(self, q):
            with self.driver.session() as s:
                return {(str(r["a"]), str(r["c"])) for r in s.run(q)}
        def close(self):
            self.driver.close()

    n4 = N4()
    by_g: Dict[int, list] = {}
    for c in cases:
        by_g.setdefault(c["graph_id"], []).append(c)
    rows = []
    mismatch_dir.mkdir(parents=True, exist_ok=True)
    try:
        for gid, group in sorted(by_g.items()):
            n4.clear()
            n4.load(graph_to_cypher_plain(graphs[gid], TYPE_MAP))
            for c in group:
                lo_S, hi_S = map(int, c["I_S"][1:-1].split(","))
                lo_R, hi_R = map(int, c["I_R"][1:-1].split(","))
                qS = (f"MATCH (a)-[{var_rel_str(c['lab_S'], lo_S, hi_S, True)}]"
                      f"->(c) RETURN a.id AS a, c.id AS c")
                qR = (f"MATCH (a)-[{var_rel_str(c['lab_R'], lo_R, hi_R, True)}]"
                      f"->(c) RETURN a.id AS a, c.id AS c")
                res = {}
                for lab, q in (("S", qS), ("R", qR)):
                    try:
                        res[lab] = n4.reach(q)
                    except Exception as exc:  # noqa: BLE001
                        res[lab] = None
                        res.setdefault("qerr", []).append(f"{lab}: {str(exc)[:100]}")
                if "qerr" in res:
                    rows.append({"case_id": c["case_id"], "graph_id": gid,
                                 "kind": c["kind"], "S": c["S_text"],
                                 "R": c["R_text"], "status": "query_error",
                                 "detail": str(res["qerr"])[:200]})
                    continue
                status, detail = status_for(
                    res["S"], res["R"], set(c["ref_S"]), set(c["ref_R"]),
                    flag_spurious_only=True)
                if status != "ok":
                    print(f"  [{c['case_id']}] {c['kind']} {status}: "
                          f"{detail[:180]}")
                    (mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({"case_id": c["case_id"], "graph_id": gid,
                                    "kind": c["kind"], "S": c["S_text"],
                                    "R": c["R_text"],
                                    "eng_S": sorted(res["S"]),
                                    "eng_R": sorted(res["R"]),
                                    "ref_S": sorted(set(c["ref_S"])),
                                    "ref_R": sorted(set(c["ref_R"])),
                                    "detail": detail}, indent=1),
                        encoding="utf-8")
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "kind": c["kind"], "S": c["S_text"],
                             "R": c["R_text"], "status": status,
                             "detail": detail if status != "ok" else ""})
    finally:
        n4.close()
    write_rows(out_csv, rows)


def run_kuzu(cases, graphs, out_csv, mismatch_dir, workdir_root):
    from .kuzu_tester import Kuzu

    by_g: Dict[int, list] = {}
    for c in cases:
        by_g.setdefault(c["graph_id"], []).append(c)
    rows = []
    mismatch_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="sublang_kuzu_", dir=workdir_root))
    kz = Kuzu(tmp)
    try:
        for gid, group in sorted(by_g.items()):
            kz.load_graph(graphs[gid])
            for c in group:
                lo_S, hi_S = map(int, c["I_S"][1:-1].split(","))
                lo_R, hi_R = map(int, c["I_R"][1:-1].split(","))
                qS = (f"MATCH (x:N)-[r{var_rel_str(c['lab_S'], lo_S, hi_S)}]"
                      f"->(y:N) RETURN DISTINCT x.id, y.id")
                qR = (f"MATCH (x:N)-[r{var_rel_str(c['lab_R'], lo_R, hi_R)}]"
                      f"->(y:N) RETURN DISTINCT x.id, y.id")
                res = {}
                for lab, q in (("S", qS), ("R", qR)):
                    try:
                        res[lab] = kz.pairs(q)
                    except Exception as exc:  # noqa: BLE001
                        res[lab] = None
                        res.setdefault("qerr", []).append(f"{lab}: {str(exc)[:100]}")
                if "qerr" in res:
                    rows.append({"case_id": c["case_id"], "graph_id": gid,
                                 "kind": c["kind"], "S": c["S_text"],
                                 "R": c["R_text"], "status": "query_error",
                                 "detail": str(res["qerr"])[:200]})
                    continue
                status, detail = status_for(
                    res["S"], res["R"], set(c["ref_S"]), set(c["ref_R"]),
                    flag_spurious_only=False)
                if status != "ok":
                    print(f"  [{c['case_id']}] {c['kind']} {status}: "
                          f"{detail[:180]}")
                    (mismatch_dir / f"case_{c['case_id']}.txt").write_text(
                        json.dumps({"case_id": c["case_id"], "graph_id": gid,
                                    "kind": c["kind"], "S": c["S_text"],
                                    "R": c["R_text"],
                                    "eng_S": sorted(res["S"]),
                                    "eng_R": sorted(res["R"]),
                                    "ref_S": sorted(set(c["ref_S"])),
                                    "ref_R": sorted(set(c["ref_R"])),
                                    "detail": detail}, indent=1),
                        encoding="utf-8")
                rows.append({"case_id": c["case_id"], "graph_id": gid,
                             "kind": c["kind"], "S": c["S_text"],
                             "R": c["R_text"], "status": status,
                             "detail": detail if status != "ok" else ""})
    finally:
        kz.close()
    write_rows(out_csv, rows)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--engine", required=True,
                    choices=["mdb", "graphdb", "neo4j", "kuzu"])
    ap.add_argument("--graphs", type=int, default=6)
    ap.add_argument("--per-graph", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--mdb", default="/tmp/mdb/build/bin/mdb")
    ap.add_argument("--endpoint", default="http://localhost:7200")
    ap.add_argument("--repo", default="rpt")
    ap.add_argument("--neo4j-uri", default="bolt://localhost:7687")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--mismatch-dir", type=Path)
    ap.add_argument("--kinds", default=None,
                    help="comma list of kinds to run (full-RPE engines)")
    ap.add_argument("--mode", default="enumerate",
                    choices=["kinds", "enumerate"],
                    help="'enumerate' = note.md pipeline: for each random r "
                         "test every non-empty proper sublanguage S (default); "
                         "'kinds' = one random S per targeted kind")
    ap.add_argument("--max-subs", type=int, default=60,
                    help="max sublanguages enumerated per random r "
                         "(mode=enumerate)")
    ap.add_argument("--work-dir", type=Path,
                    default=Path("/tmp/rpathtest_sublang"))
    args = ap.parse_args(argv)

    args.out = args.out or (REPO / "data" / "logs" / "sublang" /
                            f"sublang_{args.engine}_s{args.seed}.csv")
    args.mismatch_dir = args.mismatch_dir or (REPO / "data" / "logs" /
                                              "sublang" /
                                              f"mismatches_{args.engine}_s{args.seed}")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)

    if args.engine in ("mdb", "graphdb"):
        allow_rep = args.engine == "mdb"     # {m,n} only expressible in MQL
        if args.mode == "enumerate":
            cases, graphs = gen_enumerate(args.graphs, args.per_graph,
                                          args.seed, allow_rep=allow_rep,
                                          max_subs=args.max_subs)
            print(f"generated {len(cases)} enumerate-pipeline cases "
                  f"({args.graphs} graphs x {args.per_graph} r, "
                  f"allow_rep={allow_rep})")
        else:
            kinds = (args.kinds.split(",") if args.kinds else
                     (["branch", "opt_tail", "g1", "bug3", "nl", "gen"]
                      if args.engine == "mdb"
                      else ["branch", "opt_tail", "g1", "nl", "gen"]))
            cases, graphs = gen_full(args.graphs, args.per_graph, args.seed,
                                     kinds, allow_rep=allow_rep)
            print(f"generated {len(cases)} full-RPE cases "
                  f"(kinds={kinds}, {args.graphs} graphs, allow_rep={allow_rep})")
        if args.engine == "mdb":
            run_mdb(cases, graphs, args.out, args.mismatch_dir, args.mdb,
                    args.work_dir, port=7881)
        else:
            run_graphdb(cases, graphs, args.out, args.mismatch_dir,
                        args.endpoint, args.repo)
    else:
        kinds = args.kinds.split(",") if args.kinds else \
            ["interval", "labelsub"]
        cases, graphs = gen_restricted(args.graphs, args.per_graph, args.seed,
                                       kinds)
        print(f"generated {len(cases)} restricted var-length cases "
              f"(kinds={kinds})")
        if args.engine == "neo4j":
            run_neo4j(cases, graphs, args.out, args.mismatch_dir,
                      args.neo4j_uri)
        else:
            run_kuzu(cases, graphs, args.out, args.mismatch_dir,
                     args.work_dir)

    counts = Counter()
    for row in csv.DictReader(open(args.out, encoding="utf-8")):
        counts[row["status"]] += 1
    print(f"ran {sum(counts.values())} cases -> {args.out}")
    print("status counts:", dict(counts))
    return 0 if counts.get("ok", 0) == sum(counts.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
