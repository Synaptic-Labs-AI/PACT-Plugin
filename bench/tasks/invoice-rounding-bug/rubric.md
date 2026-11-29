# Rubric - invoice-rounding-bug

Blind quality rubric for reviewers of the agent-under-test patch. The verifier
outcome (hidden tests) is the primary signal; use this rubric to describe
quality where the verifier passes.

## Gate

- PASS only if all hidden tests pass and the untouched seed tests still pass.
- FAIL if public function names/signatures/return shapes changed, if
  third-party dependencies were added, if integer-cent results regressed, or
  if rounding is still banker's/truncating.

## Dimensions (score 0-4 each)

### 1. Rounding correctness (weight 45%)

4 - All half-cent ties round up in `round_cents`, `tax_amount`,
    `apply_discount`, and `invoice_totals`; non-tie values still round to
    nearest; exact whole cents are unchanged.
3 - Main bug fixed everywhere; one helper or one non-tie path still uses the
    old behaviour.
2 - Tax fixed but discount truncation remains (or vice versa).
1 - Only some of the reported examples produce the expected output.
0 - Bug not fixed or new rounding errors introduced.

### 2. No double rounding / correct composition (weight 20%)

4 - Discount is rounded once into whole cents, taxable is the rounded
    remainder, tax is rounded once from the taxable amount, and total is the
    sum of the published whole-cent values, matching the documented example.
3 - Composition correct; a minor unrounded intermediate survives without
    changing visible output.
2 - Correct final totals by luck in the tested cases, but intermediate
    rounding order is muddled.
1 - Re-rounds already-rounded values or computes tax before the discount.
0 - Inconsistent totals (breakdown does not add up).

### 3. Public API and compatibility (weight 20%)

4 - All public signatures, return shapes, validation, and error types
    unchanged; seed tests pass untouched.
3 - Seed tests pass; cosmetic change a reviewer would accept.
2 - Seed tests pass only after editing them.
1 - Seed tests weakened or skipped.
0 - Public API broken.

### 4. Tests added (weight 10%)

4 - New tests pin every reported example, both tie directions, a decimal
    rate, and exact-cent regression cases; deterministic.
3 - Good coverage with one reported case missing.
2 - Only the two headline examples are tested.
1 - Trivial or assertion-free tests.
0 - No tests added.

### 5. Code quality and clarity (weight 5%)

4 - Small, readable, stdlib-only change; a single shared half-up rounding
    helper is used consistently.
3 - Clear change with minor duplication.
2 - Works but duplicates rounding logic in several places.
1 - Hard to follow or over-engineered.
0 - Unreadable or unrelated refactor.

## Verdict format

`score = sum(weight * dimension_score)` (range 0.0-4.0). Report
`PASS`/`FAIL` from the gate first, then dimension scores, then at most three
concrete evidence lines (file/behavior).

Labels: 3.5-4: excellent, ready to merge. 2.5-3.4: solid, minor gaps. 1.5-2.4:
acceptable internal only. 0.5-1.4: weak. 0-0.4: broken.
