"""Regression checks tying the harness to the two recorded bugs.

Runs against a live MillenniumDB binary (never modifies it) and asserts that
the harness *detects* each documented bug:

  * Bug 1 (crash):  path expression `(:f+)*` (star over plus) must segfault
                    the server process -> the runner must flag it.
  * Bug 2 (incomplete): free-start pattern `(?a)=[:x?]=>(?c)` with an
                    epsilon-leading language must miss nodes without an edge
                    of the leading type (vs. the exact NFA reference).
  * Negative control: a clean case (both halves min_len>=1, leading concrete)
                    must satisfy combined == split == reference.

Usage:
    python -m rpathtest.bug_regression --mdb /tmp/mdb/build/bin/mdb
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .graph import Graph
from .mdb import MDB, MdbError
from .rpe import Atom, Opt, Plus, Seq, Star
from .ref import reachability_pairs

REPO = Path(__file__).resolve().parent.parent


def tiny_f_graph() -> Graph:
    return Graph(["X", "Y", "Z"], [("X", "Y", "f"), ("Y", "Z", "f")])


def dir_graph() -> Graph:
    return Graph(["A", "B", "C", "D"],
                 [("A", "B", "x"), ("B", "C", "y"), ("D", "C", "y")])


def check_bug1_crash(mdb: MDB, graph_id: int) -> bool:
    """A `(X+)*` query must kill the server (Bug 1)."""
    g = tiny_f_graph()
    db = MDB(exe=mdb.exe, port=mdb.port + 1, work_dir=mdb.work_dir / "b1")
    try:
        db.import_qm(graph_id, g.to_qm())
        db.start_server()
        q = "MATCH (?a)=[(:f+)*]=>(?c) RETURN DISTINCT ?a,?c"
        try:
            db.run_query(q)
            crashed = False
        except MdbError:
            crashed = not db.is_alive()
        print(f"  Bug 1 crash `(:f+)*`: server crashed = {crashed}")
        return crashed
    finally:
        db.close()


def check_bug2_incomplete(mdb: MDB, graph_id: int) -> bool:
    """Free-start epsilon-leading pattern must be incomplete (Bug 2)."""
    g = dir_graph()
    db = MDB(exe=mdb.exe, port=mdb.port + 2, work_dir=mdb.work_dir / "b2")
    try:
        db.import_qm(graph_id, g.to_qm())
        db.start_server()
        q = "MATCH (?a)=[:x?]=>(?c) RETURN DISTINCT ?a,?c"
        _, rows = db.run_query(q)
        got = {(r[0], r[1]) for r in rows}
        # exact ANY-WALKS reference for :x? (includes epsilon pairs everywhere)
        from .rpe import Opt
        ref = reachability_pairs(g, Opt(Atom("x")))
        missing = sorted(ref - got)
        print(f"  Bug 2 incomplete `[:x?]`: engine={sorted(got)}")
        print(f"      reference={sorted(ref)} missing={missing}")
        # Bug 2 = engine misses valid epsilon matches at non-seed nodes
        return ("B", "B") in missing or ("D", "D") in missing
    finally:
        db.close()


def check_clean_negative_control(mdb: MDB, graph_id: int) -> bool:
    """Clean corpus case: combined == split == reference (no false positive)."""
    # A->B:x ; B->C:y ; D->C:y   L1=:x  L2=:y
    g = dir_graph()
    db = MDB(exe=mdb.exe, port=mdb.port + 3, work_dir=mdb.work_dir / "b3")
    try:
        db.import_qm(graph_id, g.to_qm())
        db.start_server()
        q_c = "MATCH (?a)=[:x/:y]=>(?c) RETURN DISTINCT ?a,?c"
        q_s = ("MATCH (?a)=[:x]=>(?b), (?b)=[:y]=>(?c) "
               "RETURN DISTINCT ?a,?c")
        _, rc = db.run_query(q_c)
        _, rs = db.run_query(q_s)
        sc = {(r[0], r[1]) for r in rc}
        ss = {(r[0], r[1]) for r in rs}
        ref = reachability_pairs(g, Seq([Atom("x"), Atom("y")]))
        ok = sc == ss == ref
        print(f"  clean control `:x/:y`: combined={sorted(sc)} "
              f"split={sorted(ss)} ref={sorted(ref)} -> ok={ok}")
        return ok
    finally:
        db.close()


def check_bug3_overapprox(mdb: MDB, graph_id: int) -> bool:
    """`(:f+/:g)*` must return spurious pairs (over-approximation, Bug 3)."""
    g = Graph(["A", "B", "C", "D", "E"],
              [("A", "B", "f"), ("B", "C", "g"),
               ("C", "D", "f"), ("D", "E", "g")])
    db = MDB(exe=mdb.exe, port=mdb.port + 4, work_dir=mdb.work_dir / "b4")
    try:
        db.import_qm(graph_id, g.to_qm())
        db.start_server()
        q = "MATCH (?a)=[(:f+/:g)*]=>(?c) RETURN DISTINCT ?a,?c"
        _, rows = db.run_query(q)
        eng = {(r[0], r[1]) for r in rows}
        ref = reachability_pairs(g, Star(Seq([Plus(Atom("f")), Atom("g")])))
        spurious = sorted(eng - ref)
        print(f"  Bug 3 overapprox `(:f+/:g)*`: engine={sorted(eng)}")
        print(f"      reference={sorted(ref)} spurious={spurious}")
        return bool(spurious)          # false positives present = bug observed
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mdb", default="/tmp/mdb/build/bin/mdb")
    ap.add_argument("--port", type=int, default=7899)
    ap.add_argument("--work-dir", type=Path, default=Path("/tmp/rpathtest_reg"))
    args = ap.parse_args(argv)

    mdb = MDB(exe=args.mdb, port=args.port, work_dir=args.work_dir)

    print("Regression checks against recorded bugs:\n")
    b1 = check_bug1_crash(mdb, 900)
    b2 = check_bug2_incomplete(mdb, 901)
    b3 = check_bug3_overapprox(mdb, 903)
    clean = check_clean_negative_control(mdb, 902)

    print("\nSummary:")
    print(f"  Bug 1 detected (crash on `(:f+)*`):     {b1}")
    print(f"  Bug 2 detected (epsilon incompleteness): {b2}")
    print(f"  Bug 3 detected (over-approximation):     {b3}")
    print(f"  clean control passes (no false positive): {clean}")
    all_ok = b1 and b2 and b3 and clean
    print("\nRESULT:", "ALL CHECKS PASS" if all_ok else "SOME CHECKS FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
