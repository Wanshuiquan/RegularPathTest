"""Run the generated oracle test cases against a MillenniumDB engine.

Reads ``data/cases.jsonl`` (from :mod:`rpathtest.gen`), imports each graph,
starts a MillenniumDB server, executes the *combined* and the *split* query
for every case, and compares:

  1. engine combined  == engine split          (the concat oracle)
  2. engine combined  == exact reference R(L)  (ground truth)
  3. engine split     == exact reference R(L)

Discrepancies are written to ``data/results.csv`` and detailed reports under
``data/mismatches/``.

Usage:
    python -m rpathtest.run --mdb /tmp/mdb/build/bin/mdb \
        --cases data/cases.jsonl --limit 50
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import List, Optional, Set, Tuple

from .mdb import MDB, MdbError

REPO = Path(__file__).resolve().parent.parent
DEFAULT_MDB = "/tmp/mdb/build/bin/mdb"


def _pairs(rows: Set[Tuple[str, ...]]) -> Set[Tuple[str, str]]:
    out = set()
    for row in rows:
        if len(row) >= 2:
            out.add((row[0], row[1]))
    return out


def _diff_str(name: str, got: Set[Tuple[str, str]],
              expect: Set[Tuple[str, str]]) -> str:
    only_got = got - expect
    only_exp = expect - got
    msg = f"{name}: sizes got={len(got)} expected={len(expect)}"
    if only_got:
        msg += f"; only-in-got({len(only_got)})={sorted(only_got)[:8]}"
    if only_exp:
        msg += f"; missing({len(only_exp)})={sorted(only_exp)[:8]}"
    return msg


def load_cases(path: Path) -> List[dict]:
    groups = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            groups.append(json.loads(line))
    return groups


def run_all(cases_path: Path, mdb_exe: str, out_csv: Path, out_dir: Path,
            limit: Optional[int], seed_filter: Optional[int],
            work_dir: Path, port: int) -> int:
    groups = load_cases(cases_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: List[dict] = []
    n_run = 0

    for group in groups:
        if seed_filter is not None and group["graph_id"] != seed_filter:
            continue
        graph_id = group["graph_id"]
        db = MDB(exe=mdb_exe, port=port, work_dir=work_dir)
        try:
            db.import_qm(graph_id, group["qm"])
            db.start_server()
        except MdbError as exc:
            print(f"[graph {graph_id}] DB setup failed: {exc}")
            db.close()
            continue

        try:
            for case in group["cases"]:
                if limit is not None and n_run >= limit:
                    break
                n_run += 1
                cid = case["case_id"]
                q_c = case["q_combined"]
                q_s = case["q_split"]
                ref_r = set()
                for pair in case.get("ref_r", []):
                    a, b = pair.split(",")
                    ref_r.add((a, b))

                # run each query with crash detection; restart server on crash
                def exec_query(label: str, q: str):
                    try:
                        _, rows = db.run_query(q)
                        return _pairs(rows), "ok", ""
                    except MdbError as exc:
                        if not db.is_alive():
                            db.stop_server()
                            try:
                                db.start_server()
                            except MdbError as start_exc:
                                return None, "server_crash", (
                                    f"{label} crashed server; restart failed: "
                                    f"{start_exc}")
                            print(f"  [{cid}] server CRASHED on {label} "
                                  f"(restarted): {str(exc)[:120]}")
                            return None, "server_crash", (
                                f"{label} crashed MillenniumDB server\n"
                                f"query: {q}\nerror: {exc}")
                        return None, "query_error", f"{label}: {exc}"

                sc, st_c, dt_c = exec_query("q_combined", q_c)
                ss, st_s, dt_s = exec_query("q_split", q_s)

                if st_c != "ok" or st_s != "ok":
                    status = "server_crash" if ("crash" in st_c
                                                or "crash" in st_s) \
                        else "query_error"
                    detail = " ; ".join(x for x in (dt_c, dt_s) if x)
                    rows.append({
                        "case_id": cid, "graph_id": graph_id,
                        "L": case["l_mql"],
                        "L1": case["l1_mql"], "L2": case["l2_mql"],
                        "status": status, "detail": detail,
                    })
                    if status == "server_crash":
                        print(f"  [{cid}] {status}")
                    continue

                oracle_mismatch = sc != ss
                ref_c_ok = sc == ref_r
                ref_s_ok = ss == ref_r

                # epsilon-aware mode: nullable-leading halves
                l1_nl = case.get("l1_nl", False)
                l2_nl = case.get("l2_nl", False)
                eps_mode = l1_nl or l2_nl

                if eps_mode:
                    # sound checks for epsilon-leading halves:
                    #   (a) single automaton query == exact reference (combined)
                    #   (b) split result must be a subset of combined result
                    split_subset = ss <= sc
                    if not ref_c_ok:
                        status = "combined_ref_mismatch"
                        detail = _diff_str("combined-vs-ref", sc, ref_r)
                        print(f"  [{cid}] {status}: {detail[:300]}")
                    elif not split_subset:
                        status = "oracle_mismatch"
                        detail = _diff_str("split-vs-combined(⊆)", ss, sc)
                        print(f"  [{cid}] {status}: {detail[:300]}")
                    elif ss == sc:
                        status = "ok"
                        detail = ""
                    else:
                        # combined == reference but split is strictly smaller:
                        # epsilon-seeding incompleteness of the split query
                        status = "incomplete_split"
                        missing = sorted(sc - ss)
                        detail = (f"split missing {len(missing)} pairs that "
                                  f"combined/reference have, e.g. "
                                  f"{missing[:6]}")
                        print(f"  [{cid}] {status}: {detail}")
                elif oracle_mismatch or not (ref_c_ok and ref_s_ok):
                    # candidate bug / unexpected behavior
                    detail_parts = []
                    if oracle_mismatch:
                        detail_parts.append(_diff_str("combined-vs-split",
                                                      sc, ss))
                    if not ref_c_ok:
                        detail_parts.append(_diff_str("combined-vs-ref",
                                                      sc, ref_r))
                    if not ref_s_ok:
                        detail_parts.append(_diff_str("split-vs-ref",
                                                      ss, ref_r))
                    detail = "; ".join(detail_parts)
                    status = ("oracle_mismatch" if oracle_mismatch
                              else "ref_mismatch")
                    print(f"  [{cid}] {status}: {detail[:300]}")
                    # write full detail for manual inspection
                    (out_dir / f"case_{cid}.txt").write_text(
                        f"case_id: {cid}\ngraph_id: {graph_id}\n"
                        f"L1: {case['l1_mql']}\nL2: {case['l2_mql']}\n"
                        f"L:  {case['l_mql']}\n"
                        f"q_combined: {case['q_combined']}\n"
                        f"q_split: {case['q_split']}\n\n"
                        f"engine combined ({len(sc)}): "
                        f"{sorted(sc)}\n"
                        f"engine split ({len(ss)}): "
                        f"{sorted(ss)}\n"
                        f"reference R(L) ({len(ref_r)}): "
                        f"{sorted(ref_r)}\n"
                        f"detail: {detail}\n"
                        f"graph:\n{group['qm']}\n",
                        encoding="utf-8")
                else:
                    status = "ok"
                    detail = ""

                rows.append({
                    "case_id": cid, "graph_id": graph_id,
                    "L": case["l_mql"],
                    "L1": case["l1_mql"], "L2": case["l2_mql"],
                    "status": status,
                    "detail": detail,
                })
        finally:
            db.close()

    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "case_id", "graph_id", "L1", "L2", "L", "status", "detail"])
        writer.writeheader()
        writer.writerows(rows)

    from collections import Counter
    counts = Counter(r["status"] for r in rows)
    print(f"\nran {len(rows)} cases -> {out_csv}")
    print(f"status counts: {dict(counts)}")
    return 0 if counts.get("ok", 0) == len(rows) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mdb", default=DEFAULT_MDB)
    ap.add_argument("--cases", type=Path,
                    default=REPO / "data" / "logs" / "mdb" / "cases.jsonl")
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "mdb" / "results.csv")
    ap.add_argument("--mismatch-dir", type=Path,
                    default=REPO / "data" / "logs" / "mdb" / "mismatches")
    ap.add_argument("--work-dir", type=Path, default=Path("/tmp/rpathtest_mdb"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--graph", type=int, default=None,
                    help="only run this graph id")
    ap.add_argument("--port", type=int, default=7899)
    args = ap.parse_args(argv)

    t0 = time.time()
    rc = run_all(args.cases, args.mdb, args.out, args.mismatch_dir,
                 args.limit, args.graph, args.work_dir, args.port)
    print(f"elapsed: {time.time() - t0:.1f}s")
    return rc


if __name__ == "__main__":
    sys.exit(main())
