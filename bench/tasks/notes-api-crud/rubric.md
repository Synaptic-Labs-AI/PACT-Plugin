# Rubric - notes-api-crud

Blind quality rubric for reviewers of the agent-under-test patch. Keep the
verifier outcome (hidden tests) as the primary signal; use this rubric to
describe quality where the verifier passes.

## Gate

- PASS only if all hidden tests pass and the untouched seed tests still pass.
- FAIL if existing public functions changed behavior, if new third-party
  dependencies were added, or if `notes_api.update_note` /
  `notes_api.delete_note` are not importable from the package root.

## Dimensions (score 0-4 each)

### 1. Functional contract (weight 40%)

4 - Update and delete behave exactly as specified, including keyword-only
    optional fields, copy-on-return, and refreshed `updated_at`.
3 - Contract met; a minor unspecified detail differs (e.g. extra keys or a
    different but descriptive error message).
2 - Main paths work; one edge case is missing or wrong.
1 - Operations exist but a central behavior is wrong (wrong return shape,
    missing id raises the wrong error, delete does not remove from listing).
0 - Not implemented or does not run.

### 2. Validation and error semantics (weight 25%)

4 - All invalid inputs raise the documented error classes, state is unchanged
    after each error, and conflict-vs-validation-vs-not-found cases are
    distinguished correctly.
3 - One minor validation gap.
2 - Validation mostly present but not-found and validation errors are
    conflated somewhere.
1 - Most invalid inputs are accepted or raise the wrong class.
0 - No validation.

### 3. Preserved behavior and API stability (weight 15%)

4 - Existing signatures, return shapes, title uniqueness, and error hierarchy
    untouched; seed tests pass.
3 - Seed tests pass with a cosmetic change a reviewer would accept.
2 - Seed tests pass only after tweaking them.
1 - Seed tests were weakened or skipped.
0 - Existing behavior broken.

### 4. Tests added (weight 10%)

4 - New tests cover update/delete happy paths, validation, conflicts, and
    not-found cases, deterministically and without relying on wall-clock
    timing.
3 - Good coverage with one missing scenario.
2 - Only happy-path tests.
1 - Tests are trivial or assertion-free.
0 - No tests added.

### 5 - Code quality and clarity (weight 10%)

4 - Small, readable, stdlib-only change that follows the existing module
    style; no duplicated validation logic; copies are returned consistently.
3 - Clear change with minor style drift.
2 - Works but repeats logic or is hard to follow.
1 - Confusing or over-engineered for the task.
0 - Unreadable or broad unnecessary refactor.

## Verdict format

`score = sum(weight * dimension_score)` (range 0.0-4.0). Report
`PASS`/`FAIL` from the gate first, then dimension scores, then at most three
concrete evidence lines (file/behavior).

Labels: 3.5-4: excellent, ready to merge. 2.5-3.4: solid, minor gaps. 1.5-2.4:
acceptable internal only. 0.5-1.4: weak. 0-0.4: broken.
