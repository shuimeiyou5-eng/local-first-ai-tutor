"""Core building blocks for a local-first AI tutor and study agent.

Design principles (see docs/architecture.md and PRIVACY.md):

- Answers stay on the learner's own machine by default. Summary sync
  is designed but not implemented yet, and a summary never contains
  the submitted answer.
- The AI is a drafting partner, never the grading gatekeeper. A result is
  "verified" only when it passes a check that does not depend on the AI.
- When a check cannot decide, the result is ``undecided`` — never silently
  marked incorrect.
- Everything works with no AI connected. AI help is an add-on, not a
  prerequisite.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
import uuid
from fractions import Fraction
from math import gcd
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

ProblemKind = Literal["math", "english", "exact"]
GradeStatus = Literal["correct", "incorrect", "undecided"]
RequiredForm = Literal["any", "factored", "expanded", "value"]

_KINDS = ("math", "english", "exact")
_REQUIRED_FORMS = ("any", "factored", "expanded", "value")
_STATUSES = ("correct", "incorrect", "undecided")


def _require_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


@dataclass(frozen=True)
class Problem:
    """A single practice problem.

    ``kind`` selects the grading rule:

    - ``"math"``: mathematical equivalence (``(x-3)(x-2)`` equals
      ``x^2-5x+6``; ``2^7`` equals ``128``; ``1/2`` equals ``0.5``).
    - ``"english"``: text comparison that only trims and collapses
      whitespace. Case-sensitive unless ``case_sensitive`` is False.
      Internal spaces and punctuation are significant.
    - ``"exact"``: exact text comparison after trimming outer whitespace.

    ``accepted_answers`` lists additional answers that are also correct.

    ``required_form`` (math only) judges the answer's form separately
    from equivalence: ``"factored"`` rejects an equivalent expanded
    polynomial, ``"expanded"`` rejects a product of brackets, and
    ``"value"`` requires a plain numeric value. ``"any"`` (default)
    accepts any equivalent form.
    """

    id: str
    unit_id: str
    prompt: str
    expected_answer: str
    hints: tuple[str, ...] = ()
    kind: ProblemKind = "exact"
    accepted_answers: tuple[str, ...] = ()
    case_sensitive: bool = True
    required_form: RequiredForm = "any"

    def __post_init__(self) -> None:
        _require_non_empty_str(self.id, "id")
        _require_non_empty_str(self.unit_id, "unit_id")
        _require_non_empty_str(self.prompt, "prompt")
        _require_non_empty_str(self.expected_answer, "expected_answer")
        if self.kind not in _KINDS:
            raise ValueError(f"kind must be one of {_KINDS}, got {self.kind!r}")
        if not isinstance(self.case_sensitive, bool):
            raise ValueError("case_sensitive must be a bool")
        if self.required_form not in _REQUIRED_FORMS:
            raise ValueError(
                f"required_form must be one of {_REQUIRED_FORMS}, "
                f"got {self.required_form!r}"
            )
        if self.required_form != "any" and self.kind != "math":
            raise ValueError("required_form applies to math problems only")
        for name in ("hints", "accepted_answers"):
            value = getattr(self, name)
            if isinstance(value, list):
                value = tuple(value)
                object.__setattr__(self, name, value)
            if not isinstance(value, tuple) or not all(
                isinstance(item, str) and item.strip() for item in value
            ):
                raise ValueError(f"{name} must be a tuple of non-empty strings")

    @property
    def all_expected(self) -> tuple[str, ...]:
        return (self.expected_answer, *self.accepted_answers)


@dataclass(frozen=True)
class GradeResult:
    """Outcome of grading one answer.

    ``status`` is ``"correct"``, ``"incorrect"`` or ``"undecided"``.
    ``verified`` is True only when an exact, AI-independent check
    decided the result; numeric sampling is provisional and never
    verified. ``form_ok`` reports the separate answer-form judgment
    for math problems with a ``required_form`` (True when no form is
    required, None when form does not apply). An undecided or
    provisional result never counts toward mastery.
    """

    status: GradeStatus
    verified: bool
    method: str
    reason: str = ""
    form_ok: Optional[bool] = None

    def __post_init__(self) -> None:
        if self.status not in _STATUSES:
            raise ValueError(f"status must be one of {_STATUSES}")
        if self.status == "undecided" and self.verified:
            raise ValueError("an undecided result cannot be verified")

    @property
    def correct(self) -> bool:
        return self.status == "correct"

    @property
    def provisional(self) -> bool:
        """Decided only by sampling: evidence, not proof."""
        return self.status != "undecided" and not self.verified


# ---------------------------------------------------------------------------
# Safe math expression parsing and grading (no eval/exec).
#
# Grading separates three judgments (see docs/grading.md):
#   (a) mathematical equivalence — decided exactly, where the supported
#       grammar allows, by rational-function normalization with Fraction
#       coefficients. Numeric sampling is only a fallback and is always
#       provisional (verified=False).
#   (b) answer form — e.g. a factoring problem requires factored form;
#       an equivalent expanded polynomial is not correct there.
#   (c) provisional / undecided — anything the checker cannot decide
#       exactly (unsupported notation, domain mismatch, resource caps)
#       is undecided or provisional, never silently incorrect, and never
#       counts toward mastery.
# ---------------------------------------------------------------------------


class _MathError(ValueError):
    """Expression cannot be parsed, or exceeds resource caps."""


class _UnsupportedMath(_MathError):
    """Parseable, but outside the exact-normalization grammar."""


class _DomainError(_MathError):
    """Expression is undefined (everywhere, or on a differing domain)."""


_TOKEN_RE = re.compile(
    r"\s*(?:(?P<number>\d+(?:\.\d*)?|\.\d+)|(?P<func>sqrt)|"
    r"(?P<var>[A-Za-z])|(?P<op>\*\*|[-+*/^()]))"
)

# AST nodes are tuples: ("num", Fraction), ("var", name),
# ("neg", child), ("sqrt", child),
# ("add"|"sub"|"mul"|"div"|"pow", left, right).
_Node = tuple

_MAX_EXPRESSION_CHARS = 500
_MAX_TOKENS = 200
_MAX_NUMBER_CHARS = 30
_MAX_DEPTH = 60
_MAX_EXPONENT = 64
_MAX_POLY_TERMS = 256
_MAX_POLY_DEGREE = 64
_MAX_COEFF_BITS = 4096


def _tokenize(text: str) -> list[tuple[str, str]]:
    if len(text) > _MAX_EXPRESSION_CHARS:
        raise _MathError("expression is too long")
    # Words and unsupported function names (sin, "the answer is...") are
    # not supported notation. Without this check, "sin(x)" would be
    # misread as s*i*n*(x) and marked incorrect instead of undecided.
    # "sqrt(...)" is the one supported function.
    for word in re.findall(r"[A-Za-z]{3,}", text):
        if word != "sqrt":
            raise _MathError("words and unsupported functions are not supported")
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        match = _TOKEN_RE.match(text, pos)
        if not match:
            raise _MathError(f"unsupported character: {text[pos]!r}")
        kind = match.lastgroup or ""
        value = match.group(kind)
        if kind == "number" and len(value) > _MAX_NUMBER_CHARS:
            raise _MathError("number is too large")
        tokens.append((kind, value))
        pos = match.end()
    if not tokens:
        raise _MathError("empty expression")
    if len(tokens) > _MAX_TOKENS:
        raise _MathError("expression is too complex")
    return tokens


class _Parser:
    """Recursive-descent parser for school-level math expressions.

    Supports numbers, single-letter variables, ``+ - * / ^`` (and ``**``),
    parentheses, unary minus, ``sqrt(...)``, and implicit multiplication
    such as ``2x`` or ``(x-2)(x-3)``. Anything else is rejected, which
    the grader turns into ``undecided`` rather than ``incorrect``.
    Nesting depth is capped so pathological input fails fast.
    """

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self._tokens = tokens
        self._pos = 0
        self._depth = 0

    def parse(self) -> _Node:
        node = self._expr()
        if self._pos != len(self._tokens):
            raise _MathError("unexpected trailing input")
        return node

    def _peek(self) -> Optional[tuple[str, str]]:
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return None

    def _next(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise _MathError("unexpected end of expression")
        self._pos += 1
        return token

    def _enter(self) -> None:
        self._depth += 1
        if self._depth > _MAX_DEPTH:
            raise _MathError("expression is nested too deeply")

    def _expr(self) -> _Node:
        node = self._term()
        while True:
            token = self._peek()
            if token and token[0] == "op" and token[1] in "+-":
                self._next()
                rhs = self._term()
                node = ("add" if token[1] == "+" else "sub", node, rhs)
            else:
                return node

    def _term(self) -> _Node:
        node = self._unary()
        while True:
            token = self._peek()
            if token is None:
                return node
            if token[0] == "op" and token[1] in "*/":
                self._next()
                rhs = self._unary()
                node = ("mul" if token[1] == "*" else "div", node, rhs)
            elif token[0] in ("number", "var", "func") or token == ("op", "("):
                # Implicit multiplication: 2x, 3(x+1), (x-2)(x-3), 2sqrt(2).
                node = ("mul", node, self._unary())
            else:
                return node

    def _unary(self) -> _Node:
        token = self._peek()
        if token == ("op", "-"):
            self._next()
            self._enter()
            try:
                return ("neg", self._unary())
            finally:
                self._depth -= 1
        if token == ("op", "+"):
            self._next()
            self._enter()
            try:
                return self._unary()
            finally:
                self._depth -= 1
        return self._power()

    def _power(self) -> _Node:
        base = self._primary()
        token = self._peek()
        if token and token[0] == "op" and token[1] in ("^", "**"):
            self._next()
            self._enter()
            try:
                # Right-associative; exponent may itself be unary (2^-2).
                return ("pow", base, self._unary())
            finally:
                self._depth -= 1
        return base

    def _primary(self) -> _Node:
        kind, value = self._next()
        if kind == "func":  # sqrt(...)
            if self._next() != ("op", "("):
                raise _MathError("sqrt must be followed by parentheses")
            self._enter()
            try:
                node = self._expr()
            finally:
                self._depth -= 1
            if self._next() != ("op", ")"):
                raise _MathError("missing closing parenthesis")
            return ("sqrt", node)
        if kind == "number":
            # Fraction parses decimal strings exactly: 0.1 is 1/10,
            # not a binary approximation. This is what makes
            # 0 vs 0.0000000001 correctly *different*.
            return ("num", Fraction(value))
        if kind == "var":
            return ("var", value)
        if (kind, value) == ("op", "("):
            self._enter()
            try:
                node = self._expr()
            finally:
                self._depth -= 1
            if self._next() != ("op", ")"):
                raise _MathError("missing closing parenthesis")
            return node
        raise _MathError(f"unexpected token: {value!r}")


def _parse_math(text: str) -> _Node:
    return _Parser(_tokenize(text)).parse()


def _variables(node: _Node, found: Optional[set[str]] = None) -> set[str]:
    if found is None:
        found = set()
    if node[0] == "var":
        found.add(node[1])
    for child in node[1:]:
        if isinstance(child, tuple):
            _variables(child, found)
    return found


# --- Exact coefficients: sums of Fraction * sqrt(squarefree) ---------------
# A coefficient is a dict {squarefree_int: Fraction}; {1: Fraction(3, 2)}
# is 3/2 and {2: Fraction(1)} is sqrt(2). This ring is closed under
# +, -, * and integer powers, which is all normalization needs (rational
# functions are compared by cross-multiplication, never by inverting a
# coefficient).

_Coeff = dict  # dict[int, Fraction]
_Monomial = tuple  # tuple[tuple[str, int], ...] sorted by variable
_Poly = dict  # dict[_Monomial, _Coeff]


def _coeff_clean(coeff: _Coeff) -> _Coeff:
    cleaned = {d: c for d, c in coeff.items() if c != 0}
    for c in cleaned.values():
        if (
            c.numerator.bit_length() > _MAX_COEFF_BITS
            or c.denominator.bit_length() > _MAX_COEFF_BITS
        ):
            raise _MathError("expression is too large to check exactly")
    return cleaned


def _coeff_rational(value: Fraction) -> _Coeff:
    return _coeff_clean({1: value})


def _coeff_add(a: _Coeff, b: _Coeff) -> _Coeff:
    out = dict(a)
    for d, c in b.items():
        out[d] = out.get(d, Fraction(0)) + c
    return _coeff_clean(out)


def _coeff_neg(a: _Coeff) -> _Coeff:
    return {d: -c for d, c in a.items()}


def _squarefree_decomp(n: int) -> tuple[int, int]:
    """Return (k, d) with n == k*k*d and d squarefree. n must be > 0."""
    k, d, p = 1, n, 2
    while p * p <= d:
        while d % (p * p) == 0:
            d //= p * p
            k *= p
        p += 1 if p == 2 else 2
    return k, d


def _coeff_mul(a: _Coeff, b: _Coeff) -> _Coeff:
    out: _Coeff = {}
    for da, ca in a.items():
        for db, cb in b.items():
            k, d = _squarefree_decomp(da * db)
            out[d] = out.get(d, Fraction(0)) + ca * cb * k
    return _coeff_clean(out)


def _coeff_as_rational(coeff: _Coeff) -> Optional[Fraction]:
    if not coeff:
        return Fraction(0)
    if set(coeff) == {1}:
        return coeff[1]
    return None


# --- Polynomials over those coefficients -----------------------------------


def _poly_clean(poly: _Poly) -> _Poly:
    cleaned = {m: c for m, c in poly.items() if c}
    if len(cleaned) > _MAX_POLY_TERMS:
        raise _MathError("expression is too large to check exactly")
    for monomial in cleaned:
        if sum(exp for _, exp in monomial) > _MAX_POLY_DEGREE:
            raise _MathError("expression degree is too large to check exactly")
    return cleaned


def _poly_const(coeff: _Coeff) -> _Poly:
    return _poly_clean({(): coeff}) if coeff else {}


def _poly_add(a: _Poly, b: _Poly) -> _Poly:
    out = dict(a)
    for monomial, coeff in b.items():
        out[monomial] = _coeff_add(out.get(monomial, {}), coeff)
    return _poly_clean(out)


def _poly_neg(a: _Poly) -> _Poly:
    return {m: _coeff_neg(c) for m, c in a.items()}


def _monomial_mul(a: _Monomial, b: _Monomial) -> _Monomial:
    powers: dict[str, int] = dict(a)
    for var, exp in b:
        powers[var] = powers.get(var, 0) + exp
    return tuple(sorted(powers.items()))


def _poly_mul(a: _Poly, b: _Poly) -> _Poly:
    if not a or not b:
        return {}
    if len(a) * len(b) > _MAX_POLY_TERMS * 4:
        raise _MathError("expression is too large to check exactly")
    out: _Poly = {}
    for ma, ca in a.items():
        for mb, cb in b.items():
            monomial = _monomial_mul(ma, mb)
            out[monomial] = _coeff_add(
                out.get(monomial, {}), _coeff_mul(ca, cb)
            )
    return _poly_clean(out)


def _poly_pow(a: _Poly, exponent: int) -> _Poly:
    result = _poly_const(_coeff_rational(Fraction(1)))
    base = a
    remaining = exponent
    while remaining:
        if remaining & 1:
            result = _poly_mul(result, base)
        remaining >>= 1
        if remaining:
            base = _poly_mul(base, base)
    return result


def _poly_constant_value(poly: _Poly) -> Optional[_Coeff]:
    """The coefficient if the polynomial is constant, else None."""
    if not poly:
        return {}
    if set(poly) == {()}:
        return poly[()]
    return None


def _poly_canonical_key(poly: _Poly) -> tuple:
    """Key identifying a polynomial up to a nonzero rational multiple.

    Used to compare domain restrictions: ``2x != 0`` and ``x != 0`` are
    the same restriction. With sqrt coefficients only exact equality is
    recognized (conservative: a mismatch leads to undecided, never to a
    wrong verdict).
    """
    items = sorted(poly.items())
    if all(_coeff_as_rational(c) is not None for _, c in items):
        rationals = [(m, _coeff_as_rational(c)) for m, c in items]
        # Scale to coprime integers, sign-normalized on the first term.
        scale = 1
        for _, c in rationals:
            scale = scale * c.denominator // gcd(scale, c.denominator)
        integers = [(m, int(c * scale)) for m, c in rationals]
        divisor = 0
        for _, value in integers:
            divisor = gcd(divisor, abs(value))
        if divisor > 1:
            integers = [(m, v // divisor) for m, v in integers]
        if integers and integers[0][1] < 0:
            integers = [(m, -v) for m, v in integers]
        return ("rational", tuple(integers))
    return (
        "general",
        tuple((m, tuple(sorted(c.items()))) for m, c in items),
    )


# --- Rational functions with domain restrictions ---------------------------
# A normalized expression is (numerator, denominator, restrictions) where
# restrictions is a frozenset of canonical keys of polynomials that must
# be nonzero for the expression to be defined (denominators, bases of
# negative powers). Equivalence of A/B and C/D is A*D == C*B exactly,
# plus matching restrictions: x/x is *not* plainly 1, because it is
# undefined at x = 0.


class _Rational:
    __slots__ = ("num", "den", "restrictions")

    def __init__(self, num: _Poly, den: _Poly, restrictions: frozenset):
        self.num = num
        self.den = den
        self.restrictions = restrictions


def _restriction_for(poly: _Poly) -> frozenset:
    """Restriction ``poly != 0``; empty for nonzero constants."""
    constant = _poly_constant_value(poly)
    if constant is not None:
        if not constant:
            raise _DomainError("division by zero")
        return frozenset()
    return frozenset({_poly_canonical_key(poly)})


def _normalize(node: _Node) -> _Rational:
    """Normalize an AST to a rational function, exactly.

    Raises _UnsupportedMath for constructs outside the exact grammar
    (sqrt of a non-constant, non-integer or variable exponents) and
    _DomainError for expressions undefined everywhere.
    """
    op = node[0]
    one = _poly_const(_coeff_rational(Fraction(1)))
    if op == "num":
        return _Rational(_poly_const(_coeff_rational(node[1])), one, frozenset())
    if op == "var":
        return _Rational({((node[1], 1),): _coeff_rational(Fraction(1))},
                         one, frozenset())
    if op == "neg":
        inner = _normalize(node[1])
        return _Rational(_poly_neg(inner.num), inner.den, inner.restrictions)
    if op == "sqrt":
        return _normalize_sqrt(node[1])
    left = _normalize(node[1])
    right = _normalize(node[2])
    restrictions = left.restrictions | right.restrictions
    if op == "add":
        num = _poly_add(_poly_mul(left.num, right.den),
                        _poly_mul(right.num, left.den))
        return _Rational(num, _poly_mul(left.den, right.den), restrictions)
    if op == "sub":
        num = _poly_add(_poly_mul(left.num, right.den),
                        _poly_neg(_poly_mul(right.num, left.den)))
        return _Rational(num, _poly_mul(left.den, right.den), restrictions)
    if op == "mul":
        return _Rational(_poly_mul(left.num, right.num),
                         _poly_mul(left.den, right.den), restrictions)
    if op == "div":
        restrictions = restrictions | _restriction_for(right.num)
        return _Rational(_poly_mul(left.num, right.den),
                         _poly_mul(left.den, right.num), restrictions)
    if op == "pow":
        return _normalize_pow(left, right, restrictions)
    raise _UnsupportedMath(f"unsupported operation {op!r}")  # pragma: no cover


def _constant_rational_value(value: _Rational) -> Optional[Fraction]:
    num = _poly_constant_value(value.num)
    den = _poly_constant_value(value.den)
    if num is None or den is None:
        return None
    num_r = _coeff_as_rational(num)
    den_r = _coeff_as_rational(den)
    if num_r is None or den_r is None or den_r == 0:
        return None
    return num_r / den_r


def _sqrt_of_fraction(value: Fraction) -> _Coeff:
    if value < 0:
        raise _DomainError("square root of a negative number")
    if value == 0:
        return {}
    # sqrt(p/q) = sqrt(p*q)/q, with the square part extracted exactly.
    k, d = _squarefree_decomp(value.numerator * value.denominator)
    return _coeff_clean({d: Fraction(k, value.denominator)})


def _normalize_sqrt(child: _Node) -> _Rational:
    inner = _normalize(child)
    value = _constant_rational_value(inner)
    if value is None:
        raise _UnsupportedMath(
            "sqrt of a non-constant or irrational expression"
        )
    one = _poly_const(_coeff_rational(Fraction(1)))
    return _Rational(
        _poly_const(_sqrt_of_fraction(value)), one, inner.restrictions
    )


def _normalize_pow(base: _Rational, exponent: _Rational,
                   restrictions: frozenset) -> _Rational:
    exp_value = _constant_rational_value(exponent)
    if exp_value is None:
        raise _UnsupportedMath("non-constant exponent")
    if exp_value.denominator == 2 and exp_value.numerator == 1:
        # x^(1/2) is sqrt(x): exact only for constant bases.
        base_value = _constant_rational_value(base)
        if base_value is None:
            raise _UnsupportedMath("fractional exponent of a non-constant")
        one = _poly_const(_coeff_rational(Fraction(1)))
        return _Rational(
            _poly_const(_sqrt_of_fraction(base_value)), one, restrictions
        )
    if exp_value.denominator != 1:
        raise _UnsupportedMath("non-integer exponent")
    power = int(exp_value)
    if abs(power) > _MAX_EXPONENT:
        raise _MathError("exponent is too large to check exactly")
    if power == 0:
        if not base.num:
            raise _DomainError("zero to the power zero is undefined")
        one = _poly_const(_coeff_rational(Fraction(1)))
        return _Rational(one, one, restrictions)
    if power > 0:
        return _Rational(_poly_pow(base.num, power),
                         _poly_pow(base.den, power), restrictions)
    restrictions = restrictions | _restriction_for(base.num)
    return _Rational(_poly_pow(base.den, -power),
                     _poly_pow(base.num, -power), restrictions)


# --- Numeric sampling fallback (provisional only) --------------------------

_SAMPLE_VALUES = (0.7, 1.3, -1.7, 2.9, -0.4, 3.7, -2.3, 1.9)
_MAX_SAMPLE_MAGNITUDE = 1e100


def _evaluate(node: _Node, env: dict[str, float]) -> float:
    op = node[0]
    if op == "num":
        return float(node[1])
    if op == "var":
        return env[node[1]]
    if op == "neg":
        return -_evaluate(node[1], env)
    if op == "sqrt":
        inner = _evaluate(node[1], env)
        if inner < 0:
            raise _DomainError("square root of a negative number")
        return math.sqrt(inner)
    left = _evaluate(node[1], env)
    right = _evaluate(node[2], env)
    try:
        if op == "add":
            result = left + right
        elif op == "sub":
            result = left - right
        elif op == "mul":
            result = left * right
        elif op == "div":
            if right == 0:
                raise _DomainError("division by zero")
            result = left / right
        elif op == "pow":
            if abs(right) > _MAX_EXPONENT:
                raise _MathError("exponent too large")
            if left < 0 and right != int(right):
                raise _DomainError("negative base with fractional exponent")
            if left == 0 and right <= 0:
                raise _DomainError("zero to a non-positive power")
            result = left**right
        else:  # pragma: no cover - parser only builds known nodes
            raise _UnsupportedMath(f"unknown operation {op!r}")
    except OverflowError as exc:
        raise _MathError("numeric overflow") from exc
    if not math.isfinite(result) or abs(result) > _MAX_SAMPLE_MAGNITUDE:
        raise _MathError("value too large to sample safely")
    return result


def _sampling_equivalence(submitted_node: _Node,
                          expected_node: _Node) -> GradeResult:
    """Provisional comparison by deterministic sample evaluation.

    Sampling can never verify: agreement at sample points is evidence,
    not proof, so both outcomes carry ``verified=False`` and do not
    count toward mastery.
    """
    variables = sorted(
        _variables(submitted_node) | _variables(expected_node)
    )
    valid_points = 0
    for i in range(len(_SAMPLE_VALUES)):
        env = {
            name: _SAMPLE_VALUES[(i + offset) % len(_SAMPLE_VALUES)]
            for offset, name in enumerate(variables)
        }
        try:
            got = _evaluate(submitted_node, env)
            want = _evaluate(expected_node, env)
        except _MathError:
            continue
        valid_points += 1
        if not math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-12):
            return GradeResult(
                "incorrect", False, "math_sampling_provisional",
                "expressions differ at a sample point "
                "(provisional: outside the exact-checking grammar)",
            )
    if valid_points < 3:
        return GradeResult(
            "undecided", False, "math_sampling_provisional",
            "too few sample points could be evaluated to decide",
        )
    return GradeResult(
        "correct", False, "math_sampling_provisional",
        f"expressions agree at {valid_points} sample points "
        "(provisional: numeric sampling does not verify)",
    )


# --- Answer-form judgment ---------------------------------------------------


def _contains_variable(node: _Node) -> bool:
    return bool(_variables(node))


def _is_factored(node: _Node) -> bool:
    """True for a product of at least two variable-containing factors.

    ``(x-2)(x-3)``, ``x(x+1)`` and ``(x-2)^2`` are factored;
    ``x^2-5x+6`` and ``2(x+3)`` (one variable factor) are not.
    """
    if node[0] == "neg":
        return _is_factored(node[1])
    if node[0] == "pow":
        exponent = node[2]
        return (
            _contains_variable(node[1])
            and exponent[0] == "num"
            and exponent[1] >= 2
            and exponent[1].denominator == 1
        )
    if node[0] != "mul":
        return False
    factors: list[_Node] = []

    def collect(n: _Node) -> None:
        if n[0] == "mul":
            collect(n[1])
            collect(n[2])
        else:
            factors.append(n)

    collect(node)
    variable_factors = [f for f in factors if _contains_variable(f)]
    return len(variable_factors) >= 2


def _is_monomial(node: _Node) -> bool:
    if node[0] in ("num", "var"):
        return True
    if node[0] == "neg":
        return _is_monomial(node[1])
    if node[0] == "pow":
        exponent = node[2]
        return (
            node[1][0] == "var"
            and exponent[0] == "num"
            and exponent[1].denominator == 1
            and exponent[1] >= 0
        )
    if node[0] in ("mul", "div"):
        # Products/quotients of numbers and variable powers only; a
        # parenthesized sum anywhere makes it not a monomial. Division
        # by a variable is a monomial too (e.g. 1/x), but see
        # _is_expanded: expanded form excludes it.
        return _is_monomial(node[1]) and _is_monomial(node[2])
    return False


def _is_expanded(node: _Node) -> bool:
    """True for a sum/difference of monomial terms (a polynomial).

    ``x^2-5x+6`` and ``2x+6`` are expanded; ``(x+1)(x+2)``, ``2(x+3)``
    and ``1/x`` are not.
    """
    if node[0] in ("add", "sub"):
        return _is_expanded(node[1]) and _is_monomial(node[2]) and not (
            node[2][0] == "div" and _contains_variable(node[2][2])
        )
    if node[0] == "neg":
        return _is_expanded(node[1])
    if node[0] == "div" and _contains_variable(node[2]):
        return False
    return _is_monomial(node)


def _is_plain_value(node: _Node) -> bool:
    """A literal number or simple fraction: 128, -3, 0.5, 1/2.

    ``2^7`` and ``sqrt(2)`` are expressions, not plain values.
    """
    if node[0] == "num":
        return True
    if node[0] == "neg":
        return node[1][0] == "num"
    if node[0] == "div":
        return node[1][0] == "num" and node[2][0] == "num"
    return False


def _form_ok(required_form: str, node: _Node) -> bool:
    if required_form == "any":
        return True
    if required_form == "factored":
        return _is_factored(node)
    if required_form == "expanded":
        return _is_expanded(node)
    if required_form == "value":
        return _is_plain_value(node)
    raise ValueError(f"unknown required_form {required_form!r}")  # pragma: no cover


_FORM_DESCRIPTIONS = {
    "factored": "factored form (a product of factors)",
    "expanded": "expanded form (a sum of terms)",
    "value": "a plain numeric value",
}


def _grade_math(problem: Problem, submitted: str, expected: str) -> GradeResult:
    try:
        submitted_node = _parse_math(submitted)
    except _MathError as exc:
        return GradeResult(
            "undecided", False, "math_equivalence",
            f"could not parse the submitted answer ({exc})",
        )
    try:
        expected_node = _parse_math(expected)
    except _MathError:
        # No detail here: anything derived from the expected answer
        # must not reach the browser through an error message.
        return GradeResult(
            "undecided", False, "math_equivalence",
            "the expected answer could not be parsed; "
            "this is a problem-configuration issue, not a wrong answer",
        )

    form_ok = _form_ok(problem.required_form, submitted_node)

    # (a) Mathematical equivalence, exact where possible.
    try:
        submitted_norm = _normalize(submitted_node)
    except _DomainError as exc:
        return GradeResult(
            "undecided", False, "math_equivalence",
            f"the submitted expression is undefined ({exc})",
            form_ok=form_ok,
        )
    except _UnsupportedMath:
        submitted_norm = None
    except _MathError as exc:
        return GradeResult(
            "undecided", False, "math_equivalence",
            f"could not check the submitted answer exactly ({exc})",
            form_ok=form_ok,
        )
    try:
        expected_norm = _normalize(expected_node)
    except _DomainError:
        return GradeResult(
            "undecided", False, "math_equivalence",
            "the expected answer is undefined; "
            "this is a problem-configuration issue, not a wrong answer",
            form_ok=form_ok,
        )
    except _UnsupportedMath:
        expected_norm = None
    except _MathError:
        return GradeResult(
            "undecided", False, "math_equivalence",
            "the expected answer could not be checked exactly; "
            "this is a problem-configuration issue, not a wrong answer",
            form_ok=form_ok,
        )
    if submitted_norm is None or expected_norm is None:
        equivalence = _sampling_equivalence(submitted_node, expected_node)
    else:
        cross_left = _poly_mul(submitted_norm.num, expected_norm.den)
        cross_right = _poly_mul(expected_norm.num, submitted_norm.den)
        if cross_left != cross_right:
            equivalence = GradeResult(
                "incorrect", True, "math_exact",
                "expressions are not mathematically equivalent",
            )
        elif submitted_norm.restrictions != expected_norm.restrictions:
            return GradeResult(
                "undecided", False, "math_exact",
                "expressions agree where both are defined, but their "
                "domains differ (for example x/x is undefined at x = 0, "
                "unlike 1), so this cannot be verified as equal",
                form_ok=form_ok,
            )
        else:
            equivalence = GradeResult(
                "correct", True, "math_exact",
                "expressions are exactly equivalent",
            )

    # (b) Answer form, judged separately from equivalence.
    if equivalence.status == "correct" and not form_ok:
        return GradeResult(
            "incorrect", equivalence.verified, "math_form",
            "mathematically equivalent, but not in the required "
            f"{_FORM_DESCRIPTIONS[problem.required_form]}",
            form_ok=False,
        )
    return GradeResult(
        equivalence.status, equivalence.verified, equivalence.method,
        equivalence.reason, form_ok=form_ok,
    )


def preview_math(text: str) -> dict:
    """Preview how a math answer will be read before submitting it.

    Returns whether the expression parses, which variables it uses, and
    its exact value for variable-free expressions in the exact grammar
    (otherwise a sample value with all variables set to 2). This lets a
    learner catch notation mistakes before grading.
    """
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "message": "nothing to preview yet",
                "message_code": "empty"}
    try:
        node = _parse_math(text)
    except _MathError as exc:
        return {"ok": False,
                "message": f"cannot read this notation ({exc})",
                "message_code": "unparseable"}
    variables = sorted(_variables(node))
    exact_text: Optional[str] = None
    value: Optional[float] = None
    try:
        normalized = _normalize(node)
        constant = _constant_rational_value(normalized)
        if constant is not None:
            exact_text = (
                str(constant.numerator)
                if constant.denominator == 1
                else f"{constant.numerator}/{constant.denominator}"
            )
            try:
                value = float(constant)
            except OverflowError:
                value = None  # exact_text still carries the value
    except _MathError:
        pass
    if value is None:
        env = {name: 2.0 for name in variables}
        try:
            value = _evaluate(node, env)
        except _MathError:
            value = None
    if not variables:
        if exact_text is not None:
            message = f"read as the exact value {exact_text}"
            code = "exact_value"
        elif value is not None:
            message = f"read as a number: {value}"
            code = "number"
        else:
            message = "read as an expression, but its value is undefined"
            code = "undefined"
    else:
        message = (
            f"read as an expression in {', '.join(variables)}; "
            "it will be compared by exact equivalence where possible"
        )
        code = "expression"
        if value is not None:
            message += f" (for example, {value} when each variable is 2)"
    return {
        "ok": True,
        "variables": variables,
        "value": value,
        "exact_value": exact_text,
        "message": message,
        "message_code": code,
    }


def _normalize_english(text: str, case_sensitive: bool) -> str:
    # Trim and collapse whitespace runs to a single space. Internal spaces
    # and punctuation stay significant; case is significant by default.
    collapsed = re.sub(r"\s+", " ", text.strip())
    return collapsed if case_sensitive else collapsed.casefold()


def grade(problem: Problem, submitted: str) -> GradeResult:
    """Grade one answer without any AI involvement.

    Returns ``undecided`` for empty answers and for math answers that
    cannot be parsed or decided, so a learner is never told a correct
    idea was wrong just because the checker could not read it.
    """
    if not isinstance(problem, Problem):
        raise TypeError("problem must be a Problem")
    if not isinstance(submitted, str):
        raise TypeError("submitted answer must be a string")
    if not submitted.strip():
        return GradeResult(
            "undecided", False, "empty_answer", "no answer was submitted"
        )

    results: list[GradeResult] = []
    for expected in problem.all_expected:
        if problem.kind == "math":
            result = _grade_math(problem, submitted, expected)
        elif problem.kind == "english":
            match = _normalize_english(
                submitted, problem.case_sensitive
            ) == _normalize_english(expected, problem.case_sensitive)
            result = GradeResult(
                "correct" if match else "incorrect", True, "english_text",
                "text matches" if match else "text differs",
            )
        else:  # exact
            match = submitted.strip() == expected.strip()
            result = GradeResult(
                "correct" if match else "incorrect", True, "exact_match",
                "text matches" if match else "text differs",
            )
        if result.status == "correct":
            return result
        results.append(result)

    undecided = [r for r in results if r.status == "undecided"]
    if undecided:
        return undecided[0]
    return results[0]


@dataclass(frozen=True)
class AttemptSummary:
    """The only thing that may leave the learner's machine.

    Note what is *not* here: the submitted answer itself, free-text work,
    recordings, or any other raw learning data.
    """

    attempt_id: str
    problem_id: str
    unit_id: str
    correct: bool
    hints_used: int
    attempted_at: str
    status: GradeStatus = "incorrect"
    verified: bool = True
    # Optional context, recorded separately from correctness. ``mode`` is
    # "study" (hints allowed), "practice" (unaided) or "mock" (timed,
    # unaided). Support use is self-declared by the learner.
    duration_seconds: Optional[int] = None
    mode: str = "practice"
    first_attempt: bool = True
    diagram_viewed: bool = False
    self_declared_support: bool = False
    self_evaluation: Optional[int] = None  # learner's own 1-3 rating

    def __post_init__(self) -> None:
        _require_non_empty_str(self.attempt_id, "attempt_id")
        _require_non_empty_str(self.problem_id, "problem_id")
        _require_non_empty_str(self.unit_id, "unit_id")
        _require_non_empty_str(self.attempted_at, "attempted_at")
        if self.status not in _STATUSES:
            raise ValueError(f"status must be one of {_STATUSES}")
        if self.correct != (self.status == "correct"):
            raise ValueError("correct must agree with status")
        if not isinstance(self.verified, bool):
            raise ValueError("verified must be a bool")
        if self.status == "undecided" and self.verified:
            raise ValueError("an undecided attempt cannot be verified")
        _require_int(self.hints_used, "hints_used")
        if self.hints_used < 0:
            raise ValueError("hints_used must be >= 0")
        if self.mode not in ("study", "practice", "mock"):
            raise ValueError("mode must be 'study', 'practice' or 'mock'")
        if self.duration_seconds is not None:
            _require_int(self.duration_seconds, "duration_seconds")
            if self.duration_seconds < 0:
                raise ValueError("duration_seconds must be >= 0")
        for name in ("first_attempt", "diagram_viewed", "self_declared_support"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a bool")
        if self.self_evaluation is not None:
            _require_int(self.self_evaluation, "self_evaluation")
            if self.self_evaluation not in (1, 2, 3):
                raise ValueError("self_evaluation must be 1, 2 or 3")

    @classmethod
    def from_attempt(
        cls,
        problem: Problem,
        result: GradeResult,
        hints_used: int = 0,
        duration_seconds: Optional[int] = None,
        mode: str = "practice",
        first_attempt: bool = True,
        diagram_viewed: bool = False,
        self_declared_support: bool = False,
        self_evaluation: Optional[int] = None,
    ) -> "AttemptSummary":
        return cls(
            attempt_id=f"attempt-{uuid.uuid4()}",
            problem_id=problem.id,
            unit_id=problem.unit_id,
            correct=result.correct,
            hints_used=hints_used,
            attempted_at=datetime.now(timezone.utc).isoformat(),
            status=result.status,
            verified=result.verified,
            duration_seconds=duration_seconds,
            mode=mode,
            first_attempt=first_attempt,
            diagram_viewed=diagram_viewed,
            self_declared_support=self_declared_support,
            self_evaluation=self_evaluation,
        )

    def to_sync_payload(self) -> dict:
        """Summary-only payload. Sync is off by default in the app; this
        payload is what *would* be sent, and the learner can preview it.
        It never contains the submitted answer."""
        return {
            "attempt_id": self.attempt_id,
            "problem_id": self.problem_id,
            "unit_id": self.unit_id,
            "correct": self.correct,
            "status": self.status,
            "verified": self.verified,
            "hints_used": self.hints_used,
            "attempted_at": self.attempted_at,
            "duration_seconds": self.duration_seconds,
            "mode": self.mode,
            "first_attempt": self.first_attempt,
            "diagram_viewed": self.diagram_viewed,
            "self_declared_support": self.self_declared_support,
            "self_evaluation": self.self_evaluation,
        }


@dataclass
class UnitProgress:
    unit_id: str
    attempts: int = 0
    correct: int = 0

    def __post_init__(self) -> None:
        _require_non_empty_str(self.unit_id, "unit_id")
        _require_int(self.attempts, "attempts")
        _require_int(self.correct, "correct")
        if self.attempts < 0 or self.correct < 0:
            raise ValueError("attempts and correct must be >= 0")
        if self.correct > self.attempts:
            raise ValueError("correct cannot exceed attempts")

    @property
    def mastery(self) -> float:
        if self.attempts == 0:
            return 0.0
        return self.correct / self.attempts

    def record(self, status: GradeStatus, verified: bool = True) -> None:
        """Record a graded attempt.

        Undecided and provisional (sampling-only) attempts are not
        counted: the checker could not prove the verdict, so it must
        not lower (or raise) mastery.
        """
        if status not in _STATUSES:
            raise ValueError(f"status must be one of {_STATUSES}")
        if status == "undecided" or not verified:
            return
        self.attempts += 1
        if status == "correct":
            self.correct += 1


@dataclass(frozen=True)
class QuestItem:
    unit_id: str
    minutes: int
    reason: str
    # Machine-readable rationale so UIs can localize it.
    reason_code: str = "keep_fresh"
    attempts: int = 0
    correct: int = 0


def plan_quest(
    units: list[UnitProgress], minutes_budget: int = 50, item_minutes: int = 25
) -> list[QuestItem]:
    """Build today's quest with deterministic rules (no AI required).

    Weakest units first; ties broken by fewer attempts, then unit id, so
    the same input always produces the same quest. Short budgets still
    produce a plan: a 10-minute budget yields one 10-minute item. The
    budget is split as evenly as possible across items of at most
    ``item_minutes`` (so 60 minutes becomes 20+20+20, not 25+25+10).
    If there are fewer units than items, the leftover time is unused
    rather than stretching an item past ``item_minutes``.
    """
    _require_int(minutes_budget, "minutes_budget")
    _require_int(item_minutes, "item_minutes")
    if minutes_budget < 0:
        raise ValueError("minutes_budget must be >= 0")
    if item_minutes <= 0:
        raise ValueError("item_minutes must be > 0")
    if minutes_budget == 0 or not units:
        return []
    seen: set[str] = set()
    for unit in units:
        if not isinstance(unit, UnitProgress):
            raise TypeError("units must contain UnitProgress items")
        if unit.unit_id in seen:
            raise ValueError(f"duplicate unit_id: {unit.unit_id}")
        seen.add(unit.unit_id)

    item_count = -(-minutes_budget // item_minutes)  # ceil
    base, extra = divmod(minutes_budget, item_count)
    sizes = [base + 1] * extra + [base] * (item_count - extra)
    # Drop any zero-length items (possible only for tiny budgets).
    sizes = [size for size in sizes if size > 0]

    ordered = sorted(units, key=lambda u: (u.mastery, u.attempts, u.unit_id))
    quest: list[QuestItem] = []
    for unit, minutes in zip(ordered, sizes):
        if unit.attempts == 0:
            reason, code = "not started yet", "not_started"
        elif unit.mastery < 0.6:
            reason = (
                f"weak unit ({unit.correct}/{unit.attempts} correct), "
                "needs review"
            )
            code = "weak_unit"
        else:
            reason = (
                f"keep it fresh ({unit.correct}/{unit.attempts} correct)"
            )
            code = "keep_fresh"
        quest.append(QuestItem(
            unit_id=unit.unit_id, minutes=minutes, reason=reason,
            reason_code=code, attempts=unit.attempts, correct=unit.correct,
        ))
    return quest


def route_tier(task_kind: str, disagreement: bool = False) -> str:
    """Pick a local-model tier for a task.

    - ``light``: small model fully in VRAM; everyday questions and marking
      drafts. Unknown task kinds also fall back to ``light``.
    - ``medium``: mid-size MoE split across VRAM/RAM; explanations and
      material creation.
    - ``giant``: very large MoE; slow, so it only ever runs as an async
      background job, and its output is still a draft, never a verdict.

    Routing is never decided by a model's self-reported confidence alone:
    a disagreement between tiers (or an explicit learner request)
    escalates.
    """
    if not isinstance(task_kind, str):
        raise TypeError("task_kind must be a string")
    if disagreement or task_kind == "deep_verification":
        return "giant"
    if task_kind in {"explanation", "material_creation"}:
        return "medium"
    return "light"


@dataclass
class CopyPasteAdapter:
    """AI adapter for when no local model is connected yet.

    Builds a request the learner can paste into any AI chat. Privacy: by
    default the learner's submitted answer is **not** included, because
    pasting the request into an external AI service would send the answer
    outside the learner's machine. Including it requires the explicit
    ``include_answer=True`` opt-in, which adds a clear warning.
    """

    def build_request(
        self,
        problem: Problem,
        submitted: Optional[str] = None,
        include_answer: bool = False,
        language: Optional[str] = None,
    ) -> str:
        if include_answer and (submitted is None or not submitted.strip()):
            raise ValueError(
                "include_answer=True requires a non-empty submitted answer"
            )
        if language not in (None, "en", "ja"):
            raise ValueError("language must be 'en' or 'ja'")
        lines = [
            "You are a tutor. Explain the fundamental reason behind the "
            "solution, show the intermediate steps, and use simple words "
            "with a concrete example. Do not just give the final answer; "
            "show how to discover it. Your reply is a draft for the "
            "learner to check, not a final grade.",
            "",
            f"Problem: {problem.prompt}",
        ]
        if language == "ja":
            lines += ["", "Answer in Japanese."]
        elif language == "en":
            lines += ["", "Answer in English."]
        if include_answer:
            lines += [
                "",
                "WARNING: you chose to include your answer below. Pasting "
                "this request into an external AI service sends your "
                "answer to that service.",
                f"Learner's answer: {submitted}",
            ]
        return "\n".join(lines) + "\n"


class OllamaUnavailableError(RuntimeError):
    """Raised when the local Ollama server cannot be used.

    Callers must show this to the learner as "unavailable"; never fake a
    successful AI reply.
    """


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a loopback request cannot be bounced outside."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        raise OllamaUnavailableError(
            f"refused redirect from local Ollama server to {newurl!r}"
        )


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_MAX_RESPONSE_BYTES = 1_000_000


@dataclass
class OllamaAdapter:
    """Talk to a local Ollama server. Loopback only, by design.

    Hardening: only loopback literal hosts are accepted (``0.0.0.0`` and
    any non-loopback host are rejected), environment proxies are disabled
    so traffic cannot be forwarded elsewhere, redirects are refused, and
    responses are size-capped. The opener is injectable for tests.
    """

    model: str
    host: str = "127.0.0.1"
    port: int = 11434
    timeout: float = 120.0
    opener: object = field(default=None, repr=False)

    def __post_init__(self) -> None:
        _require_non_empty_str(self.model, "model")
        if self.host not in _LOOPBACK_HOSTS:
            raise ValueError(
                "OllamaAdapter is loopback-only (127.0.0.1, localhost or "
                "::1): learner data must not be sent to a remote AI "
                "endpoint through this adapter."
            )
        _require_int(self.port, "port")
        if not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or self.timeout <= 0
        ):
            raise ValueError("timeout must be a positive number")
        if self.opener is None:
            self.opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),  # ignore env proxies
                _NoRedirectHandler(),
            )

    @property
    def _base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def _request_json(self, path: str, payload: Optional[dict]) -> dict:
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._base_url + path, data=data, headers=headers
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except OllamaUnavailableError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            raise OllamaUnavailableError(
                f"local Ollama server is unavailable ({exc})"
            ) from exc
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise OllamaUnavailableError(
                "local Ollama response exceeded the size limit"
            )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaUnavailableError(
                "local Ollama server returned an unreadable response"
            ) from exc
        if not isinstance(parsed, dict):
            raise OllamaUnavailableError(
                "local Ollama server returned an unexpected response"
            )
        return parsed

    def is_available(self) -> bool:
        """Return True only if the local server actually answers."""
        try:
            self._request_json("/api/tags", None)
        except OllamaUnavailableError:
            return False
        return True

    def generate(self, prompt: str) -> str:
        """Generate a draft reply. Raises OllamaUnavailableError on failure."""
        _require_non_empty_str(prompt, "prompt")
        payload = self._request_json(
            "/api/generate",
            {"model": self.model, "prompt": prompt, "stream": False},
        )
        return str(payload.get("response", ""))
