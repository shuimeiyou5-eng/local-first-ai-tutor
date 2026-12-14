# Math grading design

Math grading makes **three separate judgments**. Conflating them was
the root of several bugs found in review (equivalent answers marked
wrong, wrong-form answers marked right, sampling treated as proof).

## (a) Mathematical equivalence — exact where possible

Supported grammar: numbers (integers and decimals), single-letter
variables, `+ - * / ^` (and `**`), parentheses, unary minus, implicit
multiplication (`2x`, `(x-2)(x-3)`), and `sqrt(...)`.

Within that grammar, expressions are normalized to rational functions
whose coefficients are exact: sums of `Fraction * sqrt(squarefree)`.
Decimals are parsed as exact fractions (`0.1` is `1/10`), so
`0` vs `0.0000000001` are correctly **different**, and
`(x-3)(x-2)` vs `x^2-5x+6`, `2^7` vs `128`, `1/2` vs `0.5`,
`sqrt(2)` vs `2^0.5` are correctly **equivalent**. Two rational
functions `A/B` and `C/D` are compared by exact cross-multiplication
(`A*D == C*B` as polynomials); no floating point is involved.

### Domains

Equivalence also requires matching domains. `x/x` agrees with `1`
wherever both are defined, but `x/x` is undefined at `x = 0`, so the
pair is **undecided** (with an explanation), not verified-equal.
Denominators and bases of negative powers contribute domain
restrictions, compared up to a nonzero rational multiple (`2x != 0`
is the same restriction as `x != 0`). Restrictions that cannot be
proven identical (for example `(x-2)^2 != 0` vs `x-2 != 0`) also lead
to undecided — conservative, never a wrong verdict. An expression
undefined everywhere (`1/(x-x)`, `sqrt(-1)`) is undecided.

### Outside the exact grammar: provisional sampling

`sqrt(x)`, fractional or variable exponents, and similar constructs
are compared by deterministic numeric sampling. Sampling is evidence,
not proof: the result is **provisional** (`verified=False`) whether it
says correct or incorrect, and provisional results never count toward
mastery. Numeric sampling alone can never produce `verified=True`.

### Resource caps

Expression length, token count, nesting depth, exponent size,
polynomial terms/degree, and coefficient size are all capped.
Pathological input (`9^9^9`, deep nesting, huge literals) fails fast
as undecided instead of consuming CPU or memory.

## (b) Answer form — judged separately

A problem may set `required_form`:

| Value | Meaning | Example rejection |
| --- | --- | --- |
| `any` (default) | any equivalent form | — |
| `factored` | product of ≥2 variable-containing factors | `x^2-5x+6` for "Factor …" |
| `expanded` | sum/difference of monomial terms | `(x+1)(x+2)` for "Expand …" |
| `value` | plain numeric value, no variables | `2^7` when a value is required |

An equivalent answer in the wrong form is `incorrect` with
`form_ok=False` and a reason saying it is equivalent but not in the
required form. Form is a syntactic judgment on the submitted
expression, independent of equivalence.

## (c) Undecided — a real outcome

Empty answers, unparseable notation, unsupported functions
(`sin(x)`), domain mismatches, and anything beyond the resource caps
are `undecided`: never marked incorrect, never counted in mastery,
and scheduled for early review like a wrong answer.

## Why not SymPy?

| Aspect | SymPy | This project (stdlib only) |
| --- | --- | --- |
| Coverage | Far broader: trig, calculus, equation solving, simplification | School-level polynomial/rational/sqrt-constant expressions only; everything else is undecided/provisional |
| Exactness | Exact symbolic arithmetic | Exact (`Fraction` coefficients) within the supported grammar |
| Install | Third-party dependency (~tens of MB with mpmath); version differences across Windows/macOS/Linux; slower cold start | Zero dependencies; `pip install` works offline from a wheel; identical behavior everywhere Python 3.10+ runs |
| Parsing safety | `sympify` on untrusted text is documented as unsafe (it uses `eval`-like parsing); a safe front-end parser would still be needed | Hand-written recursive-descent parser, no `eval`, explicit caps |
| Failure mode | Simplification can be slow or surprising on adversarial input | Bounded work by construction; caps turn excess into undecided |

Decision: **keep the standard-library-only runtime**. The supported
grammar covers the current problem set exactly, the failure mode
outside it is an honest undecided/provisional, and zero-dependency
install is a core promise of the project (a learner on a school PC
should not need to debug a dependency tree). If the problem set grows
to need trigonometry or calculus, the right move is to widen the exact
grammar deliberately — or revisit SymPy as an *optional* extra behind
the same safe parser — rather than letting a general CAS silently
decide grades.

## Known limits (honest list)

- Inequalities (`x <= 2`), equations (`x = 2`), trig/log functions,
  multi-letter variable names: undecided.
- `sqrt` of non-constants and fractional exponents of non-constants:
  provisional sampling only.
- Domain restrictions are compared conservatively; some equal-domain
  pairs are undecided instead of verified.
- Form detection is syntactic: `2(x+3)` is not "factored" (one
  variable factor) and not "expanded"; `x(x+1)` is factored.
