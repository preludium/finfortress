# Retain dense retrieval as the baseline

**Status:** accepted

## Context

The paired retrieval pilot compared dense and weighted dense-plus-sparse retrieval over the same frozen 12-case synthetic manifest. Both arms were valid on all 12 cases. Seven had relevant documents and were eligible for ranking metrics; both scored Recall@5 1.0000 and MRR@5 0.9286, with zero wins, seven ties, and zero losses. The five excluded cases were tool or refusal cases without relevant retrieval documents. Latency and cost were not measured. See the [pilot report](../../eval/report.md#paired-retrieval-pilot) and [`agent/nodes/retrieve.py`](../../agent/nodes/retrieve.py).

## Decision

Use dense retrieval as the baseline for experiments. At runtime, collections with sparse vectors use hybrid search; dense-only collections use dense search. The pilot does not justify changing that routing or claiming a quality gain.

## Alternatives

- Require hybrid retrieval for every collection: this would force existing dense-only collections to add a sparse index without a measured gain in this pilot.
- Remove sparse retrieval: simpler runtime, but gives up a ready comparison path and possible benefits on a broader corpus.

## Consequences

The current choice accepts that hybrid may help queries absent from the small synthetic pilot. The seven eligible ties are not evidence of general equivalence; the result supports only deferring a default change.

## Revisit when

Re-run paired retrieval on a larger reviewed corpus with relevant documents for the measured questions. Report eligible denominators, ties, losses, latency, and cost; invalidate runs with missing sparse-index coverage.
