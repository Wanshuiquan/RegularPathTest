"""Reference evaluator: exact ANY-WALKS reachability of an RPE over a graph.

Builds a Thompson NFA (with epsilon transitions) for the RPE and computes, for
every pair of nodes (u, v), whether there exists a *walk* from u to v whose
edge-label word is accepted by the language.

This is used as the ground-truth oracle:
  * to validate generated test cases offline (L1 o L2 == L1/L2 must hold),
  * to compare MillenniumDB's answers against an exact reachability relation.

Note: atom inverse (``^:label``) traverses the edge backwards (incoming edge
with that label).
"""
from __future__ import annotations

from typing import Dict, List, Sequence, Set, Tuple

from .graph import Graph
from .rpe import RPE, Atom, Alt, Seq, Star, Plus, Opt, Repeat, lower


class NFA:
    def __init__(self):
        self.trans: Dict[int, List[Tuple[str, int]]] = {}   # sym or '' (eps)
        self.starts: Set[int] = set()
        self.accepts: Set[int] = set()

    def new_state(self) -> int:
        sid = len(self.trans)
        self.trans[sid] = []
        return sid

    def add_trans(self, a: int, sym: str, b: int) -> None:
        self.trans[a].append((sym, b))

    def eps_closure(self, states: Set[int]) -> Set[int]:
        seen: Set[int] = set(states)
        stack = list(states)
        while stack:
            s = stack.pop()
            for sym, t in self.trans[s]:
                if sym == "" and t not in seen:
                    seen.add(t)
                    stack.append(t)
        return seen


def build_nfa(e: RPE) -> NFA:
    """Thompson construction. Returns (nfa, start, accept)."""
    nfa = NFA()

    def build(node: RPE) -> Tuple[int, int]:
        # Atom
        if isinstance(node, Atom):
            s = nfa.new_state()
            a = nfa.new_state()
            sym = ("^" if node.inverse else "") + node.label
            nfa.add_trans(s, sym, a)
            return s, a
        # Sequence
        if isinstance(node, Seq):
            if not node.parts:
                # degenerate empty sequence (epsilon); safety net
                s = nfa.new_state()
                nfa.add_trans(s, "", s)
                return s, s
            states = [build(p) for p in node.parts]
            for (_, a), (s, _) in zip(states, states[1:]):
                nfa.add_trans(a, "", s)
            return states[0][0], states[-1][1]
        # Alternation
        if isinstance(node, Alt):
            s = nfa.new_state()
            a = nfa.new_state()
            for p in node.parts:
                ps, pa = build(p)
                nfa.add_trans(s, "", ps)
                nfa.add_trans(pa, "", a)
            return s, a
        # Star / Plus / Opt / Repeat
        if isinstance(node, Star):
            s = nfa.new_state()
            a = nfa.new_state()
            ps, pa = build(node.child)
            nfa.add_trans(s, "", ps)
            nfa.add_trans(pa, "", a)
            nfa.add_trans(s, "", a)     # skip (epsilon)
            nfa.add_trans(a, "", s)     # loop back
            return s, a
        if isinstance(node, Plus):
            s = nfa.new_state()
            a = nfa.new_state()
            ps, pa = build(node.child)
            nfa.add_trans(s, "", ps)
            nfa.add_trans(pa, "", a)
            nfa.add_trans(a, "", s)     # one or more
            return s, a
        if isinstance(node, Opt):
            s = nfa.new_state()
            a = nfa.new_state()
            ps, pa = build(node.child)
            nfa.add_trans(s, "", ps)
            nfa.add_trans(pa, "", a)
            nfa.add_trans(s, "", a)     # skip
            return s, a
        if isinstance(node, Repeat):
            # expand to a sequence of `lo` copies + (hi-lo) optional copies
            assert node.hi is not None, "lower the RPE first"
            parts: List[RPE] = [node.child] * node.lo
            parts += [Opt(node.child)] * (node.hi - node.lo)
            return build(Seq(parts))

    start, accept = build(lower(e))
    nfa.starts = {start}
    nfa.accepts = {accept}
    return nfa


def reachability_pairs(graph: Graph, e: RPE) -> Set[Tuple[str, str]]:
    """Exact ANY-WALKS reachability relation of language(e) over ``graph``."""
    nfa = build_nfa(e)
    # multi-start: (start_nfa, accept)
    start0 = next(iter(nfa.starts))
    pairs: Set[Tuple[str, str]] = set()

    # BFS over the product graph from each start node u.
    for u in graph.nodes:
        # frontier states: set of (graph_node, nfa_state)
        init_eps = nfa.eps_closure({start0})
        visited: Set[Tuple[str, int]] = set()
        frontier: List[Tuple[str, int]] = []
        for q in init_eps:
            if (u, q) not in visited:
                visited.add((u, q))
                frontier.append((u, q))
        if any(q in nfa.accepts for _, q in frontier):
            pairs.add((u, u))

        head = 0
        while head < len(frontier):
            n, q = frontier[head]
            head += 1
            for sym, q2 in nfa.trans[q]:
                if sym == "":
                    # epsilon transition: stay on the same graph node
                    if (n, q2) not in visited:
                        visited.add((n, q2))
                        frontier.append((n, q2))
                        if q2 in nfa.accepts:
                            pairs.add((u, n))
                    continue
                inverse = sym.startswith("^")
                label = sym[1:] if inverse else sym
                targets = graph.bwd(n) if inverse else graph.fwd(n)
                for nxt, lab in targets:
                    if lab != label:
                        continue
                    if (nxt, q2) not in visited:
                        visited.add((nxt, q2))
                        frontier.append((nxt, q2))
                        if q2 in nfa.accepts:
                            pairs.add((u, nxt))
        # note: because BFS continues over epsilon closure only when states
        # are reached, the closure above is applied at expansion time below.
    return pairs


def compose(r1: Set[Tuple[str, str]], r2: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    """Compose two reachability relations R1 o R2."""
    by_dst: Dict[str, Set[str]] = {}
    for a, b in r1:
        by_dst.setdefault(b, set()).add(a)
    out: Set[Tuple[str, str]] = set()
    for b, c in r2:
        for a in by_dst.get(b, ()):
            out.add((a, c))
    return out


def fmt_pairs(pairs: Sequence[Tuple[str, str]]) -> str:
    return "{" + ", ".join(f"({a},{b})" for a, b in sorted(pairs)) + "}"
