"""Regular Path Expression (RPE): AST, random generator, and MQL lowering.

Grammar targeted by the project (see copilot-work/plan.md):
    r := r/r | r* | r+ | r{n} | r{n,m} | r{n,} | r{,m} | r? | r|r | (r) | a

MillenniumDB MQL supports a *subset* of that grammar for path queries:
    pathAlternatives := pathSequence ('|' pathSequence)*
    pathSequence     := pathAtom ('/' pathAtom)*
    pathAtom         := '^'? TYPE pathSuffix?
                      | '^'? '(' pathAlternatives ')' pathSuffix?
    pathSuffix       := '*' | '+' | '?'
                      | '{' min ',' max '}'        (both bounds required)

so unbounded repetitions ({n,}, {,m}) and exact counts ({n}) are *lowered*
into MQL-supported forms before printing:
    r{n}   -> (r){n,n}
    r{n,}  -> (r){n,n}/(r)*     (n >= 1)   ;  r{0,} -> (r)*
    r{,m}  -> (r){0,m}

An expression that is used as one half of the concat-oracle split should be
"clean", i.e.:
  * min_len >= 1            (never matches the empty word as a whole)
  * leading non-nullable    (its first symbol is a concrete edge label)
so that the two formulations (`L1/L2` evaluated as one automaton vs. two
sequential path patterns joined on an intermediate node) are exactly equal in
MillenniumDB's ANY-WALKS enumeration model.
"""
from __future__ import annotations

from dataclasses import dataclass
import random
from typing import List, Optional, Sequence


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
class RPE:
    __slots__ = ()


@dataclass
class Atom(RPE):
    label: str
    inverse: bool = False          # '^' inverse direction


@dataclass
class Seq(RPE):                    # concatenation  a/b/c
    parts: List[RPE]


@dataclass
class Alt(RPE):                    # alternation  a|b|c
    parts: List[RPE]


@dataclass
class Star(RPE):
    child: RPE


@dataclass
class Plus(RPE):
    child: RPE


@dataclass
class Opt(RPE):                    # r?
    child: RPE


@dataclass
class Repeat(RPE):                 # r{lo,hi}; hi=None means unbounded {lo,}
    child: RPE
    lo: int
    hi: Optional[int]


def atom(label: str, inverse: bool = False) -> Atom:
    return Atom(label, inverse)


def is_nullable(e: RPE) -> bool:
    """Whether the language of e contains the empty word."""
    if isinstance(e, Atom):
        return False
    if isinstance(e, Seq):
        return all(is_nullable(p) for p in e.parts)
    if isinstance(e, Alt):
        return any(is_nullable(p) for p in e.parts)
    if isinstance(e, Star):
        return True
    if isinstance(e, Plus):
        return is_nullable(e.child)
    if isinstance(e, Opt):
        return True
    if isinstance(e, Repeat):
        return e.lo == 0 or is_nullable(e.child)
    raise TypeError(e)


def min_len(e: RPE) -> int:
    """Minimum length (in edges) of a word in the language of e."""
    if isinstance(e, Atom):
        return 1
    if isinstance(e, Seq):
        return sum(min_len(p) for p in e.parts)
    if isinstance(e, Alt):
        return min(min_len(p) for p in e.parts)
    if isinstance(e, Star):
        return 0
    if isinstance(e, Plus):
        return min_len(e.child)
    if isinstance(e, Opt):
        return 0
    if isinstance(e, Repeat):
        return e.lo * min_len(e.child)
    raise TypeError(e)


def leading_nonnullable(e: RPE) -> bool:
    """True if the *first* symbol consumed by any word of the language is a
    concrete edge label (i.e. the automaton cannot start with epsilon
    transitions). Keeps MillenniumDB's start-node enumeration well defined."""
    if isinstance(e, Atom):
        return True
    if isinstance(e, Seq):
        return len(e.parts) > 0 and leading_nonnullable(e.parts[0])
    if isinstance(e, Alt):
        return (len(e.parts) > 0 and not is_nullable(e)
                and all(leading_nonnullable(p) for p in e.parts))
    if isinstance(e, Star):
        return False
    if isinstance(e, Plus):
        return leading_nonnullable(e.child)
    if isinstance(e, Opt):
        return False
    if isinstance(e, Repeat):
        return e.lo >= 1 and leading_nonnullable(e.child)
    raise TypeError(e)


def clean_half(e: RPE) -> bool:
    """An RPE usable as one half of the concat-oracle split."""
    return min_len(e) >= 1 and leading_nonnullable(e)


def nullable_leading(e: RPE) -> bool:
    """True if the language can *start* by matching epsilon first (the first
    symbol is not forced), while the whole expression still has min length
    >= 1. This is the regime where MillenniumDB's split query is known to be
    incomplete (Bug 2) but the single automaton query stays exact."""
    return min_len(e) >= 1 and not leading_nonnullable(e)


# --------------------------------------------------------------------------
# MQL lowering + printing
# --------------------------------------------------------------------------
def lower(e: RPE) -> RPE:
    """Rewrite unbounded repetitions into MQL-supported forms."""
    if isinstance(e, Atom):
        return e
    if isinstance(e, Seq):
        return Seq([lower(p) for p in e.parts])
    if isinstance(e, Alt):
        return Alt([lower(p) for p in e.parts])
    if isinstance(e, Star):
        return Star(lower(e.child))
    if isinstance(e, Plus):
        return Plus(lower(e.child))
    if isinstance(e, Opt):
        return Opt(lower(e.child))
    if isinstance(e, Repeat):
        c = lower(e.child)
        if e.hi is not None:
            return Repeat(c, e.lo, e.hi)
        if e.lo == 0:
            return Star(c)
        return Seq([Repeat(c, e.lo, e.lo), Star(c)])
    raise TypeError(e)


def _atom_str(e: Atom) -> str:
    return ("^" if e.inverse else "") + ":" + e.label


def _suffix(e: RPE) -> str:
    if isinstance(e, Star):
        return "*"
    if isinstance(e, Plus):
        return "+"
    if isinstance(e, Opt):
        return "?"
    if isinstance(e, Repeat):
        assert e.hi is not None
        return "{%d,%d}" % (e.lo, e.hi)
    raise TypeError(e)


def _flatten_alt(e: Alt) -> List[RPE]:
    out: List[RPE] = []
    for p in e.parts:
        if isinstance(p, Alt):
            out.extend(_flatten_alt(p))
        else:
            out.append(p)
    return out


def _quant_text(e: RPE) -> str:
    """Render a quantifier node as a single MQL path atom (with suffix)."""
    child = e.child
    suf = _suffix(e)
    if isinstance(child, Atom):
        return _atom_str(child) + suf
    return "(" + _body(child) + ")" + suf


def _path_atom_text(e: RPE) -> str:
    """Render an expression as something usable inside a pathSequence."""
    if isinstance(e, Atom):
        return _atom_str(e)
    if isinstance(e, Alt):
        return "(" + _body(e) + ")"
    if isinstance(e, Seq):
        # a sequence may be used as an atom of an outer sequence; flatten it
        return _seq_body(e)
    # quantifier node
    return _quant_text(e)


def _seq_body(e: Seq) -> str:
    return "/".join(_path_atom_text(p) for p in e.parts)


def _body(e: RPE) -> str:
    """Valid MQL pathAlternatives body (no outer parens needed)."""
    if isinstance(e, Atom):
        return _atom_str(e)
    if isinstance(e, Seq):
        return _seq_body(e)
    if isinstance(e, Alt):
        return "|".join(_alternative_text(p) for p in _flatten_alt(e))
    # quantifier node as a whole path expression
    return _quant_text(e)


def _alternative_text(e: RPE) -> str:
    """One alternative of an alternation (a pathSequence)."""
    if isinstance(e, Seq):
        return _seq_body(e)
    return _body(e)


def to_mql(e: RPE) -> str:
    """Lower + print an RPE as the content of an MQL path bracket ``[...]``."""
    return _body(lower(e))


# --------------------------------------------------------------------------
# Random generator
# --------------------------------------------------------------------------
def _rand_bounds(rng: random.Random, allow_unbounded: bool):
    """Random bounded repetition bounds, small enough for MDB expansion.

    ``{0,0}`` is never produced (it is a degenerate empty path atom); the
    maximum is always >= 1.
    """
    lo = rng.randint(0, 2)
    hi = rng.randint(max(1, lo), lo + 2)
    if rng.random() < 0.15 and allow_unbounded:
        return lo, None          # {lo,}
    return lo, hi


def gen_expr(alphabet: Sequence[str], depth: int, rng: random.Random,
             allow_inverse: bool = True, allow_rep: bool = True) -> RPE:
    """Generate a random RPE over the given alphabet (labels).

    ``allow_rep=False`` skips bounded repetitions ``{m,n}`` (needed for SPARQL
    property paths, which have no bounded-repetition syntax).
    """
    if depth <= 0:
        return atom(rng.choice(alphabet), allow_inverse and rng.random() < 0.2)

    # operator weights -- prefer structure at low depth, atoms otherwise
    choices: List[str] = []
    weights: List[float] = []
    if depth >= 1:
        for name, w in (("seq", 2.2), ("alt", 1.8), ("star", 0.9),
                        ("plus", 0.9), ("opt", 0.7), ("rep", 1.6),
                        ("atom", 1.6)):
            if name == "rep" and not allow_rep:
                continue
            choices.append(name)
            weights.append(w)

    op = rng.choices(choices, weights=weights, k=1)[0]
    if op == "atom":
        return atom(rng.choice(alphabet), allow_inverse and rng.random() < 0.2)

    if op == "seq":
        n = rng.randint(2, 3)
        return Seq([gen_expr(alphabet, depth - 1, rng, allow_inverse,
                             allow_rep) for _ in range(n)])
    if op == "alt":
        n = rng.randint(2, 3)
        return Alt([gen_expr(alphabet, depth - 1, rng, allow_inverse,
                             allow_rep) for _ in range(n)])
    if op == "star":
        return Star(gen_expr(alphabet, depth - 1, rng, allow_inverse, allow_rep))
    if op == "plus":
        return Plus(gen_expr(alphabet, depth - 1, rng, allow_inverse, allow_rep))
    if op == "opt":
        return Opt(gen_expr(alphabet, depth - 1, rng, allow_inverse, allow_rep))
    if op == "rep":
        lo, hi = _rand_bounds(rng, allow_unbounded=depth >= 2)
        return Repeat(gen_expr(alphabet, depth - 1, rng, allow_inverse,
                               allow_rep), lo, hi)
    raise AssertionError(op)


def gen_clean_half(alphabet: Sequence[str], depth: int, rng: random.Random,
                   allow_inverse: bool = True,
                   max_tries: int = 200,
                   allow_nullable_leading: bool = False,
                   allow_rep: bool = True) -> RPE:
    """Random RPE usable as one half of the concat oracle.

    With ``allow_nullable_leading=True`` the half only needs ``min_len >= 1``
    (it may start with an optional/starred/0-repeat group); otherwise it must
    also start with a concrete label (fully "clean").
    """
    for _ in range(max_tries):
        e = gen_expr(alphabet, depth, rng, allow_inverse, allow_rep)
        if allow_nullable_leading:
            if min_len(e) >= 1 and not leading_nonnullable(e):
                return e
        else:
            if clean_half(e):
                return e
    # fallback: construct a nullable-leading expression explicitly, or a clean
    # single atom when a fully clean half was requested.
    if allow_nullable_leading:
        a = atom(rng.choice(alphabet), allow_inverse and rng.random() < 0.2)
        front = rng.choice([Star(a), Opt(a), Repeat(a, 0, rng.randint(1, 2))])
        back = gen_clean_half(alphabet, max(1, depth - 1), rng, allow_inverse,
                              allow_nullable_leading=False, allow_rep=allow_rep)
        return Seq([front, back])
    return atom(rng.choice(alphabet), allow_inverse and rng.random() < 0.2)


def random_expr_stats(e: RPE) -> dict:
    """Small structural summary, used to report generator diversity."""
    counts = {"atom": 0, "seq": 0, "alt": 0, "star": 0,
              "plus": 0, "opt": 0, "rep": 0, "inverse": 0}
    stack = [e]
    while stack:
        cur = stack.pop()
        if isinstance(cur, Atom):
            counts["atom"] += 1
            if cur.inverse:
                counts["inverse"] += 1
        elif isinstance(cur, Seq):
            counts["seq"] += 1
            stack.extend(cur.parts)
        elif isinstance(cur, Alt):
            counts["alt"] += 1
            stack.extend(cur.parts)
        elif isinstance(cur, Star):
            counts["star"] += 1
            stack.append(cur.child)
        elif isinstance(cur, Plus):
            counts["plus"] += 1
            stack.append(cur.child)
        elif isinstance(cur, Opt):
            counts["opt"] += 1
            stack.append(cur.child)
        elif isinstance(cur, Repeat):
            counts["rep"] += 1
            stack.append(cur.child)
    return counts


# --------------------------------------------------------------------------
# Parser for the MQL path-body subset we generate (for re-testing/ground truth)
# --------------------------------------------------------------------------
def parse_path_mql(s: str) -> RPE:
    """Parse the content of MQL path brackets ``[...]`` into an RPE AST.

    Supports the subset the generator emits: atoms ``:label`` / ``^:label``,
    sequences ``a/b``, alternations ``a|b``, groups ``(...)`` and suffixes
    ``* + ? {m,n}``.
    """
    toks = _tokenize(s)
    pos = [0]

    def peek() -> str:
        return toks[pos[0]] if pos[0] < len(toks) else ""

    def next_tok() -> str:
        t = peek()
        pos[0] += 1
        return t

    def parse_alt() -> RPE:
        parts = [parse_seq()]
        while peek() == "|":
            next_tok()
            parts.append(parse_seq())
        return parts[0] if len(parts) == 1 else Alt(parts)

    def parse_seq() -> RPE:
        parts = [parse_atom()]
        while peek() == "/":
            next_tok()
            parts.append(parse_atom())
        return parts[0] if len(parts) == 1 else Seq(parts)

    def parse_atom() -> RPE:
        inverse = False
        if peek() == "^":
            next_tok()
            inverse = True
        if peek() == "(":
            next_tok()
            inner = parse_alt()
            assert next_tok() == ")", "expected ')'"
            node = inner
        else:
            assert next_tok() == ":", "expected ':'"
            label = next_tok()          # the type name, e.g. `e` in `:e`
            node = Atom(label, inverse)
        return _apply_suffix(node)

    def _apply_suffix(node: RPE) -> RPE:
        t = peek()
        if t == "*":
            next_tok()
            return Star(node)
        if t == "+":
            next_tok()
            return Plus(node)
        if t == "?":
            next_tok()
            return Opt(node)
        if t == "{":
            next_tok()
            lo = int(next_tok())
            assert peek() == ","
            next_tok()
            hi = int(next_tok())
            assert peek() == "}"
            next_tok()
            return Repeat(node, lo, hi)
        return node

    out = parse_alt()
    if pos[0] != len(toks):
        raise ValueError(f"trailing tokens at {pos[0]}: {toks[pos[0]:]}")
    return out


def _tokenize(s: str) -> List[str]:
    toks: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in "^()/|*+?{},:":
            toks.append(ch)
            i += 1
        elif ch.isalnum() or ch == "_":
            j = i
            while j < n and (s[j].isalnum() or s[j] == "_"):
                j += 1
            toks.append(s[i:j])
            i = j
        elif ch.isspace():
            i += 1
        else:
            raise ValueError(f"unexpected char {ch!r} at {i}")
    return toks
