# RegularPathTest

## Goal 
Find the logical bugs in graph database path query engine.

## Idea

continue with the idea of paper Finding Logic Bugs in Spatial Database Engines via Affine Equivalent Inputs
If we have (a , r_1 , b), and (b, r_2, c), then we have (a, r_1 r_2, c)

Test Pipeline:

match (a) -[r_1]->(b)
match (b) -[r_2]->(c)

test match (a) -[r_1 /r_2]->(c)  / is concatnation 

true: no problem
false: bug

## Oracle Generate
given a regular expression L
L = x / y \land (len(x) \ge 1 or len(y) \ge 1)
by the get model function of z3  

## Grammar of Regular Path Expression`
r :=  r / r 
    |  r^* 
    |  r^+
    |  r{n}
    |  r{n, m}
    |  r{n,}
    |  r{, m}
    |  r?
    |  a (a is an atomic symbol)


## Test System 
use MillenniumDB MQL Mode https://github.com/MillenniumDB/MillenniumDB as the first attempt, if we can really find bugs, we can extend to other graph database engines.

## Goal:
1. produce testcases that random enough

---

## Status / Progress (2026-09-03)

### Done
- **Random testcase generator** (the stated goal) implemented in `../rpathtest/`:
  - RPE grammar per the spec above, plus `r|r` alternation and inverse atoms `^:a`;
  - MQL lowering for unsupported forms (`r{n}->{n,n}`, `r{n,}->r{n,n}/r*`, `r{,m}->{0,m}`);
  - random directed edge-labelled graphs (`.qm` for MillenniumDB, turtle for
    GraphDB, Cypher-safe encodings for Neo4j);
  - exact Thompson-NFA reference reachability oracle (ANY-WALKS);
  - offline self-check: `R(L1) ∘ R(L2) == R(L1/L2)` held on 2,500+ random cases (0 violations).
- **Engines tested (all unmodified, record-only):**
  1. **MillenniumDB (MQL mode)** — dev @ aaf65c0. 12,520 cases → **Bugs 1–3**.
  2. **Neo4j 5-community** — var-length + QPP/multi-type, 7,697 cases → no
     engine bugs (negative result recorded, trail-semantics note).
  3. **GraphDB 10.8.14 (SPARQL 1.1 property paths)** — 4,000 cases → **Bug G1**
     (`?` after an alternation behaves as `*`; over-approximation).

### Bugs found (full record in `../data/FINDINGS.md`)
- **MillenniumDB Bug 1 (crash):** `(X+)*` segfaults the server — infinite
  recursion in `PathDenull::denull` (`PATH_KLEENE_PLUS` has no dedicated
  overload). 184 verified records.
- **MillenniumDB Bug 2 (incomplete):** free-start ε-leading path patterns drop
  valid ε-prefix matches (start-node seeding by first syntactic atom type).
- **MillenniumDB Bug 3 (over-approximation):** nullable `*`/`?` prefixes
  return spurious pairs (e.g. `(:f+/:g)*`).
- **GraphDB Bug G1 (over-approximation):** `X?` evaluated as `X*` whenever the
  path prefix contains an alternation (minimal `(:f|:g)/:f?` ==
  `(:f|:g)/:f*`); confirmed via NFA reference + witness search + RDFLib.

### Notes / caveats
- Concat-oracle soundness: composition direction (split ⇒ combined) is the
  safe one-way oracle on MillenniumDB for nullable halves; the exact
  reference oracle is used for clean halves. See `../note.md`.
- GraphDB `SELECT DISTINCT` over property paths can exhaust the default 2 GB
  JVM heap (`NotEnoughMemoryForDistinctGroupBy`) — ran without DISTINCT (set
  semantics) with `GDB_HEAP_SIZE=4g`; not a logic bug.
- Rel (RelationalAI) adapter ready but cloud-auth blocked (user must
  `rai connect` in a terminal).

### Remaining / possible extensions
- Full-RPQ candidates ranked for the paper: Neptune > GraphDB > Virtuoso
  (Neo4j excluded: not full walk-RPQ). Virtuoso (open-source, SPARQL 1.1) is a
  natural next target reusing `sparql_tester.py`.
- Broaden grammar (SHORTEST/TRAILS/SIMPLE/ACYCLIC semantics), nullable-half
  corpus for GraphDB with a namespace filter, and larger graph sizes.