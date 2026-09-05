# RegularPathTest

Find **logic bugs in graph database path-query engines** via *equivalent-input*
testing (concatenation-oracle), following the idea of
*"Finding Logic Bugs in Spatial Database Engines via Affine Equivalent Inputs"*.

## The concat oracle

If a node `v1` reaches `v2` through a path whose label word is in language `L`,
and `L = L1 · L2` (concatenation), then there must exist an intermediate node
`v` such that `v1 --L1--> v --L2--> v2`.

For a regular path language `L = L1 / L2` (with both `L1`, `L2` non-empty and
leading with concrete edge labels), the following two MillenniumDB MQL queries
**must return the same set of endpoint pairs** under ANY-WALKS semantics:

```mql
-- combined: L1/L2 evaluated as one automaton
MATCH (?a)=[<L1>/<L2>]=>(?c) RETURN DISTINCT ?a,?c

-- split: two sequential path patterns joined on the intermediate node ?b
MATCH (?a)=[<L1>]=>(?b), (?b)=[<L2>]=>(?c) RETURN DISTINCT ?a,?c
```

Any difference (or a server crash on one of them) is a **candidate bug**.

A second, independent oracle compares the engine answers against an **exact
reference** ANY-WALKS reachability computed with our own Thompson-NFA evaluator
(`rpathtest/ref.py`). Both oracles together detect:
* composition bugs (combined vs. split disagree), and
* any reachability bug in a single query (engine vs. reference disagree).

## Repository layout

```
rpathtest/
  rpe.py        RPE AST, random generator, MQL lowering
  graph.py      random directed edge-labeled graph generator + QM writer
  ref.py        reference Thompson-NFA ANY-WALKS reachability oracle
  cases.py      oracle test-case construction + JSONL output
  gen.py        CLI: generate test-case corpora (diversity report)
  mdb.py        MillenniumDB process wrapper (import / server / queries)
  run.py        CLI: run a corpus against MillenniumDB, report mismatches
  verify_crashes.py  re-verify crash-flagged cases on fresh servers
  bug_regression.py  assert the harness detects the recorded bugs (crash +
                     epsilon incompleteness, over-approximation) + clean control
  verify_ground_truth.py  independent ground truth (NFA + python-re brute +
                     live engine) for suspicious cases
  neo4j_tester.py   Neo4j var-length adaptation (no alternation; `[:T*0..]`
                     bounds; same-type interval concat oracle)
  neo4j_qpp.py      Neo4j QPP + multi-type chains; cross-feature checks
  rel_tester.py     RelationalAI (Rel) readiness check + campaign skeleton
                     (cloud auth required — run `rai connect` yourself)
  sparql_tester.py  GraphDB SPARQL 1.1 property-path campaign (full RPQ)
  kuzu_tester.py    Kùzu recursive-pattern (variable-length) campaign
  sublang_tester.py generalized sublanguage-inclusion oracle (note.md
                     "more general"): engine(S) ⊆ engine(R) for L(S) ⊊ L(R)
data/
  FINDINGS.md            master bug-record document (MillenniumDB, Neo4j, GraphDB)
  all_results_summary.csv       aggregate MillenniumDB results (ok/crash/bug counts)
  graphdb_all_results_summary.csv  aggregate GraphDB results
  logs/                  raw experiment logs (gitignored, regenerable)
    mdb/                 corpora `cases*.jsonl`, `results*.csv`, `report_*.json`,
                         `run_*.log`, `mismatches*/` per-case reports
    neo4j/               `neo4j_results*.csv`, `neo4j_mismatches*/`
    neo4j_qpp/           `neo4j_qpp_*.csv`, `neo4j_qpp_mismatches*/`
    graphdb/             `graphdb_s*.csv`, `graphdb_mismatches*/`
    kuzu/                `kuzu_s*.csv`, `kuzu_mismatches*/`
```

## How to use

Prerequisites: a MillenniumDB `mdb` binary (test target — never modified).

```bash
# 1. generate a corpus (12 graphs x 30 cases) with a diversity report
python -m rpathtest.gen --seed 42 --graphs 12 --per-graph 30

# 2. offline sanity check of the generator (concat oracle must hold exactly)
python -m rpathtest.gen --selftest-only --seed 1 --graphs 8 --per-graph 60

# 3. run the corpus against MillenniumDB
python -m rpathtest.run --mdb /path/to/mdb \
    --cases data/logs/mdb/cases.jsonl --out data/logs/mdb/results.csv \
    --mismatch-dir data/logs/mdb/mismatches
```

Statuses in `results*.csv`:
* `ok` — engine combined == engine split == reference
* `server_crash` — the query killed the server process (bug: crash)
* `oracle_mismatch` — combined != split (bug: logic)
* `ref_mismatch` — engine result != exact reference (bug: logic)
* `query_error` — HTTP-level failure, server stayed up

## Generation strategy ("random enough")

* random directed edge-labelled graphs, varied size (4–12 nodes) and density
* RPE grammar: `r := r/r | r* | r+ | r{n} | r{n,m} | r{n,} | r{,m} | r? | r|r | (r) | a`
  (unbounded counts lowered to MQL-supported forms: `r{n,} -> r{n,n}/r*`, etc.)
* nested operators up to a bounded depth, plus inverse atoms `^:a`
* both halves of every split are *clean*: `min_len >= 1` and leading concrete
  labels (keeps MillenniumDB's start-node enumeration well-defined, so both
  oracles are exact)
* every generated case is self-checked offline:
  `R(L1) ∘ R(L2) == R(L1/L2)` (reference oracle, 0 violations on 2500+ cases)

## Findings

See [`data/FINDINGS.md`](data/FINDINGS.md) for the bug records found so far
(MillenniumDB, commit `aaf65c0`, v1.0.0, dev branch):

* **Bug 1 — crash:** `(X+)*` (star over plus) segfaults MillenniumDB
  (`PathDenull` infinite recursion); 184 verified crash records.
* **Bug 2 — incomplete:** free-start path patterns with ε-leading languages
  drop valid ε-prefix matches (start-node seeding); 1,205 records.
* **Bug 3 — over-approximation:** nullable `*`/`?` prefixes (esp. over
  sequences starting with `+`) make the engine return spurious endpoint pairs;
  23 verified records + minimal reproducer `(:f+/:g)*`.
* **Bug 4 — crash:** bounded repetition `{0,0}` (e.g. `:a{0,0}`, `^:a{0,0}`)
  crashes the server (found by the general-regex sublanguage campaign, which
  can generate `{0,0}` via range shrink; old corpora avoided it). Controls
  `:a{0,1}`, `:a{1,1}` are fine.
* **Neo4j campaign:** 4,800 same-type interval-concat cases, all consistent;
  the two formulations coincide under Neo4j's global relationship uniqueness.
  QPP/multi-type campaign: 2,897 more cases (QPP == var-length, no false
  positives). Combined: **7,697 Neo4j cases, no engine bugs** in these shapes
  (see FINDINGS.md for the methodological note).
* **GraphDB campaign (SPARQL 1.1 property paths):** 4,000 cases (10 seeds),
  13 mismatches — **all over-approximations**, no missing pairs.
  **Bug G1:** a zero-or-one element `X?` is evaluated as zero-or-more `X*`
  whenever the path prefix before it contains an alternation `(…|…)`
  (minimal: `(:f|:g)/:f?` on a 3-edge `:f` chain == `(:f|:g)/:f*`).
  Exposed as combined ⊋ split with split == reference (3 cases) and as
  combined == split ⊋ reference (10 cases). Confirmed against the NFA
  reference, an exact product-BFS witness search, and a second SPARQL
  engine (RDFLib) on identical query text.
* **Rel (RelationalAI):** adapter ready (`rpathtest/rel_tester.py`); engine is
  cloud-only — authenticate yourself with `.venv/bin/rai connect`, then the
  campaign can run.
* **Kùzu campaign:** 4,800 recursive-pattern cases (10 seeds), all consistent
  (combined == chain == singles == exact walk reference). Kùzu is **ANY-WALK**
  (unlike Neo4j's trail), so the composition oracle is not redundant there;
  no engine bugs found in this fragment (see FINDINGS.md).
* **Kùzu Bug K1 (under-approximation):** unbounded recursive patterns silently
  truncate at 30 hops. `[:f*0..]` on a 60-node `:f` chain returns 1395 pairs
  (the exact ≤30 closure) instead of the full ANY-WALK closure (1830) — e.g.
  `n0→n39` is missing. Explicit `*0..31` raises a binder error, but unbounded
  `*0..`/`*1..` silently drop everything beyond 30 hops. Found by using an
  exact closure reference on graphs with diameter > 30 (earlier ≤12-node
  graphs never reached the cap). Reproducible across lengths/labels/directions
  via `python -m rpathtest.kuzu_k1_repro` (table in FINDINGS.md).
* **Semantics-exact references for var-length-only engines:** Neo4j was tested
  against an exact TRAIL reference (edge-distinct walks) incl. self-loops /
  parallel edges / cycles, undirected patterns, and separate-MATCH trail
  composition — all exact (224 checks); Kùzu against exact WALK/closure on
  large-diameter graphs (→ Bug K1). See FINDINGS.md for what to probe next.
* **General sublanguage-inclusion oracle** (`rpathtest/sublang_tester.py`):
  for L(S) ⊊ L(R) assert engine(S) ⊆ engine(R) + exact-reference equality.
  MillenniumDB: reproduces Bugs 2 & 3 (126/320 cases, S exact, R wrong);
  GraphDB: reproduces Bug G1 (44/900, all `?`-after-alternation R
  over-approximations); Neo4j & Kùzu: 993 cases each, all consistent
  (interval/label-subset inclusion is soundness-only for them).
* **More-general regex campaign** (`--kinds gen`, full grammar incl. `{m,n}`,
  sublanguages by arbitrary-depth restriction): found **MDB Bug 4** (crash on
  `{0,0}`) and re-triggered MDB Bug 1 via `(X+)*`; extended **GraphDB G1** to a
  second trigger — `X?` as a branch of an alternation reached after a prefix
  (`:a/(:f?|:e)` == `:a/(:f*|:e)`, minimal reproducer confirmed vs RDFLib).
* **Randomized 10h campaigns** (`rpathtest/rand_campaign.py`, 2026-09-05):
  ~13.95M random checks (new random graph + new random path queries per
  cycle, exact NFA reference cross-validated 5000× against an independent
  relational interpreter). Kuzu 3.0M / Neo4j 2.8M: **all exact, no new
  bugs**; GraphDB 8.1M: 32,869 mismatches, **all `?`-containing
  over-approximations of the G1 family** (no `?`-free over-approx, no
  under-approx) — extends G1 to a third trigger batch (optional as an
  alternation branch at the path head with a continuation, and
  `(A|B)?/(C|D)` heads). Known-bug signatures are auto-classified; the
  campaigns are built to *maximize random coverage* rather than replay
  known bugs. Details + minimal witnesses in `data/FINDINGS.md`.
