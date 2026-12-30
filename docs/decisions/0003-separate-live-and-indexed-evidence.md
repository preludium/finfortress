# Keep live observations separate from indexed knowledge

**Status:** accepted

## Context

The application has distinct paths for selected live data, Python calculations, and indexed passages. Its architecture says live results are not indexed; the workflow validates required facts separately from retrieval grades. The USD/PLN pilot also requires exact-date equality and limits “latest” evidence to seven calendar days. See [architecture](../architecture.md), [evaluation protocol](../../eval/README.md), [`agent/nodes/fetch_live.py`](../../agent/nodes/fetch_live.py), and [`agent/evidence.py`](../../agent/evidence.py).

## Decision

Fetch time-sensitive values from their designated live source and attach source identity and effective date to the observation. Do not treat indexed passages, prior conversation, or a nearby date as a substitute for a required live fact. Keep durable explanatory material in retrieval.

## Alternatives

- Index snapshots of rates and query the corpus: simpler at answer time, but freshness and exact-date guarantees depend on re-ingestion.
- Let any retrieved context or conversation fill gaps: broader apparent coverage, but provenance and temporal correctness are not assured.

## Consequences

Live-source failure can result in a refusal even when related passages exist. The design has separate freshness and source-validation responsibilities, in exchange for clearer provenance and fewer silent substitutions.

## Revisit when

Revisit if a source provides a versioned historical archive suitable for explicit dated queries, or if live-source availability makes the current policy unusable. Preserve date matching and provenance in any replacement.
