"""Prepare the real-world soc-Pokec graph with RANDOM edge labels.

soc-Pokec (SNAP, https://snap.stanford.edu/data/soc-Pokec.html): ~1.6M users,
~30M directed follow edges, NO labels.  We sub-sample to ``--edges`` edges
(deterministic reservoir sample) and assign every edge a random label from a
small alphabet, so the result is a large real-world graph with artificial
labels — exactly what the sublanguage-inclusion campaigns need.

Writes (gitignored, under data/logs/pokec/):
  pokec_edges.csv   src,dst,label   (one per line)
  pokec_nodes.csv   node id per line (endpoints actually used)

Usage:
    python -m rpathtest.prep_pokec --edges 3000000 --seed 1 --labels 10
"""
from __future__ import annotations

import argparse
import gzip
import random
import shutil
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
URL = "https://snap.stanford.edu/data/soc-pokec-relationships.txt.gz"


def ensure_download(gz: Path) -> Path:
    if gz.exists() and gz.stat().st_size > 1_000_000:
        return gz
    gz.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {URL} -> {gz}", flush=True)
    tmp = gz.with_suffix(".part")
    urllib.request.urlretrieve(URL, tmp)
    shutil.move(tmp, gz)
    print(f"downloaded {gz.stat().st_size/1e6:.1f} MB", flush=True)
    return gz


def prep(edges_target: int, seed: int, n_labels: int,
         out_dir: Path, gz: Path):
    alpha = [chr(ord("a") + i) for i in range(n_labels)]
    rng = random.Random(seed)
    ensure_download(gz)
    picked: list = []            # reservoir of (src, dst)
    seen_nodes: set = set()
    t0 = time.time()
    with gzip.open(gz, "rt", encoding="utf-8") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            try:
                s, d = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            if i < edges_target:
                picked.append((s, d))
            else:
                j = rng.randrange(i + 1)
                if j < edges_target:
                    picked[j] = (s, d)
            if i % 5_000_000 == 0 and i:
                print(f"  scanned {i} lines...", flush=True)
    print(f"scanned {i+1} lines in {time.time()-t0:.0f}s", flush=True)
    # random labels + node set
    rng2 = random.Random(seed + 1)
    edges = []
    for s, d in picked:
        edges.append((str(s), str(d), rng2.choice(alpha)))
        seen_nodes.add(str(s))
        seen_nodes.add(str(d))
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "pokec_edges.csv", "w", encoding="utf-8") as fh:
        for s, d, l in edges:
            fh.write(f"{s},{d},{l}\n")
    with open(out_dir / "pokec_nodes.csv", "w", encoding="utf-8") as fh:
        for n in seen_nodes:
            fh.write(n + "\n")
    from collections import Counter
    dist = Counter(l for _, _, l in edges)
    print(f"edges={len(edges)} nodes={len(seen_nodes)} labels={alpha}")
    print("label dist:", dict(sorted(dist.items())))
    print(f"wrote {out_dir}/pokec_edges.csv + pokec_nodes.csv")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--edges", type=int, default=3_000_000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--labels", type=int, default=10)
    ap.add_argument("--out", type=Path,
                    default=REPO / "data" / "logs" / "pokec")
    ap.add_argument("--gz", type=Path, default=Path("/tmp/pokec/soc-pokec-relationships.txt.gz"))
    args = ap.parse_args()
    prep(args.edges, args.seed, args.labels, args.out, args.gz)


if __name__ == "__main__":
    main()
