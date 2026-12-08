# Note — Concat oracle and word-equation oracle for path-query testing

Let $\Sigma$ be the set of edge labels and $R_G(L)$ the set of endpoint pairs
$(u,v)$ of $G$ connected by a walk whose label word is in the language $L$
(ANY-WALKS semantics).

## 1. Concat oracle (the basic building block)

For $L = L_1 \cdot L_2$ (language concatenation) the *reachability* relation
decomposes and re-composes exactly:

$$R_G(L_1 \cdot L_2) \;=\; R_G(L_1) \circ R_G(L_2)
  \;=\; \{\, (u,w) : \exists v,\ (u,v) \in R_G(L_1) \wedge (v,w) \in R_G(L_2) \,\}$$

which is the conjunction of the two inclusions

* (decomposition) if $v_1 \xrightarrow{L} v_2$, then there is a node $v$ with
  $v_1 \xrightarrow{L_1} v$ and $v \xrightarrow{L_2} v_2$;
* (composition) if $v_1 \xrightarrow{L_1} v$ and $v \xrightarrow{L_2} v_2$,
  then $v_1 \xrightarrow{L_1 \cdot L_2} v_2$.

Both hold under ANY-WALKS semantics, so the two MQL queries must agree:

```mql
MATCH (?a)=[<L1>/<L2>]=>(?c) RETURN DISTINCT ?a,?c          -- combined
MATCH (?a)=[<L1>]=>(?b), (?b)=[<L2>]=>(?c) RETURN DISTINCT ?a,?c  -- split
```

**Soundness caveat (MillenniumDB, recorded as Bug 2).** For a free start
variable `(?a)`, the engine only enumerates nodes that have an outgoing edge
of the *first syntactic atom type* of the pattern. When $L_1$ may *start* with
$\varepsilon$ this makes the single pattern (and therefore the split query)
incomplete: valid $\varepsilon$-prefix matches at other nodes are dropped.
Empirically the engine satisfies **combined ⊇ split** but not the reverse.
Hence:

* the *composition* direction (split result ⇒ combined result) is the **safe**
  one-way oracle for MillenniumDB;
* to use the full equivalence (and the exact reference oracle), keep both
  halves non-nullable with leading concrete labels
  ($\min\mathsf{len}(L_1), \min\mathsf{len}(L_2) \ge 1$ and leading labels
  forced), which is what the fuzzer does.

## 2. Word equation (generalization)

A **word equation** is an identity between a *pattern word* built from edge
labels and unknowns, and a *regular language* (the RHS):

$$\underbrace{c_0\, X_1\, c_1\, X_2\, c_2 \cdots X_m\, c_m}_{\text{LHS pattern}}
  \;=\; R \qquad\text{(or }\ \subseteq R\ \text{)}$$

* each $c_i \in \Sigma$ is a **constant** (a concrete edge label),
* each $X_j$ is a **variable** standing for an unknown sub-path; instantiating
  it with a path language $L_j$ turns the pattern into a regular expression,
* the equation *has a solution* if there are $L_1,\dots,L_m$ with
  $c_0 L_1 c_1 \cdots L_m c_m = R$ (or $\subseteq R$).

*Example.* $a\, x\, y\, b\, c = R$ with $a,b,c \in \Sigma$ constants and $x,y$
variables. Since $x,y$ may range over all of $\Sigma^*$, any $R$ that contains
$a\,\Sigma^*\, b\, c$ (e.g. $R = a\,\Sigma^*\,b\,c$) is a solution.

**Oracle.** If the equation has a solution, instantiate the pattern on the
graph with constants as concrete edges and variables as path patterns:

$$v_0 \xrightarrow{c_0} v_1 \xrightarrow{L_1} v_2 \xrightarrow{c_1}
  v_3 \cdots v_{2m} \xrightarrow{c_m} v_{2m+1}$$

Then any such pattern walk is labeled by a word in $R$, so the pair
$(v_0, v_{2m+1})$ must be returned by the direct query with $R$:

$$\text{multi-pattern query results} \;\subseteq\; R_G(R)\ \text{(single query)}$$

This is tested by issuing (i) the join of the per-constant / per-variable
patterns and (ii) the single `(?a)=[R]=>(?c)` query, and asserting inclusion
in the safe direction. The 2-variable, constant-free case
$L = X_1 \cdot X_2$ (Section 1) is the special case of this framework.

**Generation of splits.** Producing "random enough" test cases is the task of
finding many solutions of such word equations — i.e. many patterns $(L_1,
L_2)$ (or constant/variable instantiations) whose concatenation is contained
in / equal to a target $R$ — which is what `oracle_generate.py` (z3) was
intended for and what the fuzzer (`rpathtest/`) currently does structurally
for the pure-concatenation case.

## 3. Status / findings

Full record in `data/FINDINGS.md`. All engines tested **unmodified**
(record-only). Oracle machinery: NFA reference (`rpathtest.ref`), exact
product-BFS witness search, independent bounded walk search, and for SPARQL
a second engine (RDFLib) on identical query text.

**MillenniumDB** (MQL, dev @ aaf65c0) — 12,520 cases:
* **Bug 1 (crash):** `(X+)*` — Kleene star directly over a `+` expression
  segfaults the server (`PathDenull` infinite recursion). 184 verified cases.
* **Bug 2 (incompleteness):** free-start path patterns with ε-leading
  languages drop valid ε-prefix matches (start-node seeding by first syntactic
  atom type). 1,205 cases.
* **Bug 3 (over-approximation):** nullable `*`/`?` prefixes return spurious
  pairs (e.g. `(:f+/:g)*`). 23 cases. Cross-verified with NFA + Python-`re`
  brute force + live engine.
* **Negative result:** on clean cases (non-nullable halves, leading concrete
  labels) the concat oracle is exact: combined == split == reference
  (no violations on the clean corpora).

**Neo4j** (5-community, Cypher) — 7,697 cases (var-length + QPP/multi-type):
no engine bugs found. Neo4j's *trail* semantics (global relationship
uniqueness) makes the combined/split formulations redundant, so the oracle
there mainly validates soundness (no false positives). Negative result
recorded for the methodology.

**GraphDB** (10.8.14, SPARQL 1.1 property paths) — 4,000 cases, 13
mismatches, **all over-approximations** (no missing pairs):
* **Bug G1 (over-approximation):** a zero-or-one element `X?` is evaluated
  as zero-or-more `X*` whenever the path prefix before it contains an
  alternation `(…|…)` — spurious endpoint pairs with no matching path
  (minimal: `(:f|:g)/:f?` on a 3-edge `:f` chain returns the `(:f|:g)/:f*`
  answer). Exposed by the oracle in two flavours: combined ⊋ split with
  split == reference (3 cases), and combined == split ⊋ reference (10
  cases). Confirmed against the NFA reference, the witness search, and
  RDFLib on identical queries.
* **Caveat (not a logic bug):** `SELECT DISTINCT` over property paths can
  exhaust GraphDB's heap (`NotEnoughMemoryForDistinctGroupBy`, 250 MB
  threshold) once the 2 GB JVM runs low; worked around with no-DISTINCT
  (set semantics) and `GDB_HEAP_SIZE=4g`.

Both MillenniumDB Bug 3 and GraphDB Bug G1 are *false positives* (engine
returns pairs outside the path language); MillenniumDB Bug 2 is a *false
negative*; MillenniumDB Bug 1 is a crash. The concat oracle catches the
combined-vs-split inconsistency directly; the exact reference + witness
search and the second-engine cross-check convert suspicions into confirmed
engine bugs.


----------------- more general ---------------- 

if $L(A) \subseteq $L(B), then $p \in L(A) \implies p \in L(B)$.

construct a random regular expression $r$

enumerate all sublanguages of $r$ and not empty, not equal to $L(r)$.

run testing $p \in L(r') \implies p \in L(r)$ for each sublanguage $L(r')$ of $L(r)$.