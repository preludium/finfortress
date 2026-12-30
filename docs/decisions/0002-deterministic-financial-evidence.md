# Keep financial evidence and arithmetic deterministic

**Status:** accepted

## Context

The workflow uses language models to classify requests and select formulas, but financial answers need traceable required facts. The project already represents those facts as typed evidence and validates source, date, unit, category, and conflicts before an answer is accepted. Python calculators perform arithmetic; unsupported annual-limit years return no limit. See [architecture](../architecture.md), [calculation assumptions](../financial-calculations.md), [`agent/evidence.py`](../../agent/evidence.py), and [`agent/tools/calculator.py`](../../agent/tools/calculator.py).

## Decision

Use models for language interpretation and formula/input selection, not as the authority for numeric results or required evidence. Python performs supported calculations. Missing, stale, conflicting, or mismatched evidence cannot be repaired by confident generated prose.

## Alternatives

- Let the model generate and calculate the final figure: simpler flow, but arithmetic and unsupported claims become harder to validate.
- Accept any sufficiently graded passage as support: keeps one retrieval-based rule, but an unrelated or stale passage could satisfy a required fact.

## Consequences

Answers can clarify or abstain when evidence is incomplete, and supported formulas need explicit code and source metadata. This trades answer coverage for reproducibility and safer financial claims.

## Revisit when

Revisit if the supported calculation domain or evidence contract changes. Any expansion must retain deterministic verification and tests for missing and conflicting evidence.
