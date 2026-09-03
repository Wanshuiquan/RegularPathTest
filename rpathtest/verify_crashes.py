"""Verify each crash-flagged case on a fresh server, one query per server.

Because a crashed server terminates the whole HTTP session, we start a brand
new server for every query under test, so attribution is unambiguous.
"""
from __future__ import annotations

import csv
import glob
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MDB = "/tmp/mdb/build/bin/mdb"
WORK = Path("/tmp/rpathtest_verify")


def find_case(case_id: int, cases_file: str):
    """Return (graph_qm, case dict) looking only inside ``cases_file``."""
    for line in open(cases_file, encoding="utf-8"):
        g = json.loads(line)
        for c in g["cases"]:
            if c["case_id"] == case_id:
                return g["qm"], c
    return None, None


def run_one(query: str, qm: str, tag: str) -> str:
    """Import qm, start server on a fresh port, run query, return outcome."""
    WORK.mkdir(parents=True, exist_ok=True)
    gid = hash(tag) & 0xFFFFFF
    qm_file = WORK / f"{tag}.qm"
    db_dir = WORK / f"db_{tag}"
    qm_file.write_text(qm)
    subprocess.run([MDB, "import", str(qm_file), str(db_dir)],
                   capture_output=True, timeout=120)
    port = 7900 + (gid % 300)
    proc = subprocess.Popen(
        [MDB, "server", str(db_dir), "--timeout", "15000",
         "--port", str(port), "--browser", "false"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # wait for port
        for _ in range(60):
            if proc.poll() is not None:
                return "server_exited_at_startup"
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=0.5).close()
                break
            except Exception:
                time.sleep(0.2)
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/", data=query.encode(),
                headers={"Accept": "text/csv"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode()
            time.sleep(0.3)
            if proc.poll() is None:
                return f"ok ({resp.status}) rows={body.count(chr(10))-1}"
            proc.wait(timeout=5)
            return f"crashed_after_response rc={proc.returncode}"
        except Exception as exc:
            time.sleep(0.5)
            if proc.poll() is not None:
                proc.wait(timeout=5)
                return f"CRASH rc={proc.returncode} ({type(exc).__name__})"
            return f"http_error ({type(exc).__name__})"
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


def main() -> int:
    # map each results csv to the corpus that generated it
    base = "data/logs/mdb"
    pairs = [(f"{base}/results.csv", f"{base}/cases.jsonl")]
    for res in sorted(glob.glob(f"{base}/results_s*.csv")):
        seed = res.split("_s")[1].split(".csv")[0]
        cases_file = f"{base}/cases_s{seed}.jsonl"
        pairs.append((res, cases_file))

    flagged = {}          # (res_file, case_id) -> query text of the crash
    for res, cases_file in pairs:
        with open(res, encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row["status"] == "server_crash":
                    flagged[(res, int(row["case_id"]))] = row["detail"]
    print(f"flagged crash records: {len(flagged)}")

    results = []
    for (res, case_id), detail in sorted(flagged.items()):
        cases_file = dict(pairs)[res]
        qm, case = find_case(case_id, cases_file)
        if case is None:
            print(f"{res} case {case_id}: NOT FOUND in {cases_file}")
            continue
        L = case["l_mql"]
        out_c = run_one(case["q_combined"], qm, f"c{res.split('/')[-1]}_{case_id}_comb")
        print(f"{res:24s} case {case_id:>5d} L={L[:66]:66s} -> {out_c}")
        results.append((res, case_id, out_c))

    n_crash = sum(1 for _, _, o in results if o.startswith("CRASH"))
    print(f"\ntrue crashes: {n_crash}/{len(results)}")
    for res, cid, o in results:
        if o.startswith("CRASH"):
            print(f"  CRASH: {res} case {cid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
