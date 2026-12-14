## Linked issue

Closes #<!-- issue number; open an issue first if there is none -->

## What does this change?

<!-- User-visible behaviour: new rule, fixed false positive, new option, docs... -->

## How was it tested?

<!-- Commands you ran, and for rule changes the positive and negative cases you added. -->

## Checklist

- [ ] This PR makes **one** change (one rule, one fix or one feature). Unrelated changes go in a separate PR.
- [ ] It is linked to an issue above.
- [ ] Tests added: positive **and** negative case for rule changes, a regression test for bug fixes.
- [ ] All tests pass: `pytest`
- [ ] Lint passes: `ruff check src tests` and `ruff format --check src tests`
- [ ] `truthlint scan examples/healthy-library` still reports zero findings
- [ ] `CHANGELOG.md` updated under *Unreleased*
- [ ] `python scripts/gen_rules_doc.py` re-run if rules changed
