"""Random directed edge-labeled graph generation + MillenniumDB QM writer.

The QM (quad-model) data format used by MillenniumDB for import is simply one
directed edge per line::

    N1->N2 :e1
    N2->N3 :e23

Nodes referenced by edges are created implicitly. Parallel edges with
different types are allowed. Self loops are allowed.
"""
from __future__ import annotations

import random
from typing import Dict, List, Sequence, Tuple


class Graph:
    def __init__(self, nodes: Sequence[str], edges: Sequence[Tuple[str, str, str]]):
        self.nodes = list(nodes)
        # edges: (src, dst, label)
        self.edges = list(edges)
        self._fwd: Dict[str, List[Tuple[str, str]]] = {}
        self._bwd: Dict[str, List[Tuple[str, str]]] = {}
        for s, d, l in self.edges:
            self._fwd.setdefault(s, []).append((d, l))
            self._bwd.setdefault(d, []).append((s, l))
        self._edge_types = sorted({l for _, _, l in self.edges})

    @property
    def edge_types(self) -> List[str]:
        return self._edge_types

    def fwd(self, node: str) -> List[Tuple[str, str]]:
        """Outgoing edges (dst, label)."""
        return self._fwd.get(node, [])

    def bwd(self, node: str) -> List[Tuple[str, str]]:
        """Incoming edges (src, label)."""
        return self._bwd.get(node, [])

    def to_qm(self) -> str:
        lines = [f"{s}->{d} :{l}" for s, d, l in self.edges]
        return "\n".join(lines) + ("\n" if lines else "")


def gen_graph(n_nodes: int, alphabet: Sequence[str], rng: random.Random,
              edge_prob: float = 0.22, allow_self_loop: bool = True) -> Graph:
    """Generate a random directed graph with edge labels over ``alphabet``.

    Each ordered pair has at most one edge (single-label pair), which keeps
    generated data simple and unambiguous while labels vary across the graph.
    """
    nodes = [f"N{i}" for i in range(n_nodes)]
    edges: List[Tuple[str, str, str]] = []
    for s in nodes:
        for d in nodes:
            if s == d and not allow_self_loop:
                continue
            if rng.random() < edge_prob:
                edges.append((s, d, rng.choice(list(alphabet))))
    return Graph(nodes, edges)


def gen_graph_varied(rng: random.Random, alphabet: Sequence[str]) -> Graph:
    """Random graph with varied size / density for test diversity."""
    n = rng.randint(4, 12)
    p = rng.choice([0.08, 0.15, 0.22, 0.32, 0.45])
    g = gen_graph(n, alphabet, rng, edge_prob=p,
                  allow_self_loop=rng.random() < 0.6)
    # Avoid fully empty graphs; keep them interesting.
    tries = 0
    while len(g.edges) == 0 and tries < 50:
        g = gen_graph(n, alphabet, rng, edge_prob=max(p, 0.2),
                      allow_self_loop=True)
        tries += 1
    return g
