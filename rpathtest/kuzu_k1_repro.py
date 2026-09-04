"""Reproduce Kùzu Bug K1 — silent 30-hop truncation of unbounded recursive
patterns (under-approximation).

For a chain graph of ``n`` nodes with a single label, the exact ANY-WALK
closure of ``[:f*lo..]`` (unbounded) is all pairs within distance >= lo. Kùzu
silently returns only pairs within <= 30 hops, dropping everything farther —
whereas an explicit bound > 30 is rejected with a binder error.

Run:
    python -m rpathtest.kuzu_k1_repro            # table + csv
"""
from __future__ import annotations

import csv
import shutil
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "data" / "logs" / "kuzu" / "k1_repro.csv"


def _setup(con, n: int, label: str):
    con.execute(f"CREATE REL TABLE {label}(FROM N TO N)")
    con.execute("CREATE " + ", ".join(f"(:N {{id:'n{i}'}})" for i in range(n)))
    con.execute("UNWIND range(0,{m}) AS i MATCH (x:N {{id:'n'+TO_STRING(i)}}),"
                "(y:N {{id:'n'+TO_STRING(i+1)}}) "
                f"CREATE (x)-[:{label}]->(y)".format(m=n - 2))


def _count(con, body: str) -> int:
    res = con.execute(body + " RETURN DISTINCT x.id, y.id")
    n = 0
    while res.has_next():
        res.get_next()
        n += 1
    return n


def _closure(n: int, mode: str, lo: int) -> int:
    """Exact ANY-WALK closure pair count over an n-node chain, lower lo."""
    if mode == "fwd":
        return sum(1 for i in range(n) for j in range(i + lo, n))
    if mode == "rev":
        return sum(1 for i in range(n) for j in range(0, i + 1 - lo))
    raise ValueError(mode)


def _cap30(n: int, mode: str, lo: int) -> int:
    """Pairs whose shortest distance is in [lo, 30] (the K1-truncated set)."""
    if mode == "fwd":
        return sum(1 for i in range(n) for j in range(i + lo,
                                                      min(n, i + 31)))
    if mode == "rev":
        return sum(1 for i in range(n)
                   for j in range(max(0, i - 30), i + 1 - lo))
    raise ValueError(mode)


def run() -> list:
    import kuzu
    rows = []
    configs = [
        ("f", 35, "fwd", "f*0..", "unbounded 0+"),
        ("f", 35, "fwd", "f*1..", "unbounded 1+"),
        ("f", 45, "fwd", "f*0..", "unbounded 0+"),
        ("f", 60, "fwd", "f*0..", "unbounded 0+"),
        ("g", 45, "fwd", "g*0..", "unbounded 0+ (label g)"),
        ("f", 45, "rev", "f*0..", "unbounded 0+ reversed"),
        ("f", 45, "fwd", "f*0..30", "control: explicit <=30"),
    ]
    for label, n, mode, pat, note in configs:
        wd = Path(tempfile.mkdtemp(prefix="k1_repro_"))
        try:
            db = kuzu.Database(str(wd / "db"))
            con = kuzu.Connection(db)
            con.execute("CREATE NODE TABLE N(id STRING, PRIMARY KEY(id))")
            _setup(con, n, label)
            if mode == "fwd":
                body = f"MATCH (x:N)-[r:{pat}]->(y:N)"
            elif mode == "rev":
                body = f"MATCH (x:N)<-[r:{pat}]-(y:N)"
            else:
                body = f"MATCH (x:N)-[r:{pat}]-(y:N)"
            try:
                got = _count(con, body)
                eng_note = ""
            except Exception as exc:          # explicit bound > 30 -> binder err
                got = None
                eng_note = str(exc)[:60]
            lo = 1 if pat.split("*")[1].startswith("1") else 0
            bounded = "30" in pat
            exact = _closure(n, mode, lo) if not bounded else _cap30(n, mode, lo)
            cap30 = _cap30(n, mode, lo)
            # unbounded *lo.. => closure; but K1 implies engine returns cap30
            if got is None:
                k1 = "n/a (binder error)"
            elif bounded:
                k1 = "no (control: within cap)"
            else:
                k1 = "YES" if got == cap30 and got < exact else \
                     ("yes" if got < exact else "no")
            print(f"{note:26s} n={n:3d} {pat:8s} {mode:5s} engine={got} "
                  f"exact={exact} cap30={cap30} K1={k1} {eng_note}")
            rows.append({"label": label, "n": n, "mode": mode, "pattern": pat,
                         "note": note, "engine": got, "exact": exact,
                         "cap30": cap30, "K1": k1})
        finally:
            try:
                db.close()
            except Exception:
                pass
            shutil.rmtree(wd, ignore_errors=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print("wrote", OUT)
    return rows


if __name__ == "__main__":
    run()
