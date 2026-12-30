# Evaluation protocol

This directory records reproducible checks for evidence handling, offline
replay, retrieval, and the synthetic demo. Results use synthetic data unless
stated otherwise. They are engineering checks, not financial advice or evidence
of real-world financial accuracy.

## Reproducibility

- Run `just check` for Ruff and the offline test suite.
- Run `just eval-replay` for the nine synthetic pilot cases. Use
  `just eval-replay --negative-control` to confirm that the scorer detects an
  intentionally altered response; this control is expected to exit non-zero.
- Run `just eval-retrieval --manifest eval/retrieval-manifest.json` for the
  paired retrieval experiment. It uses pinned model revisions and a disposable
  in-memory Qdrant collection.
- The replay and UI demo use fixed synthetic inputs and block non-loopback
  network access. The UI demo does not load a personal profile.

Keep the manifest, evaluator version, model revisions, and configuration with
each reported measurement. Compare paired cases using the same inputs and
settings. Report the valid-case count and metric denominator; cases without a
relevant retrieval document are tool or refusal cases, not ranking misses.

## Time and freshness policy

Fixtures set `as_of` explicitly. Convert an injected UTC instant to the
`Europe/Warsaw` calendar date before date-sensitive decisions.

For latest live USD/PLN rates, the demo policy accepts NBP observations no more
than seven calendar days old, inclusive. Show the observation date and reject
future observations. This is a conservative demo policy, not a legal definition
of freshness. Exact historical-date requests require an exact date match,
including on holidays, and historical matches do not expire solely due to age.
Synthetic rates must be labelled as simulated.

## Data and safety rules

- Use synthetic fixtures for replay. Do not read personal profiles,
  conversations, private source documents, or production checkpoints.
- Replay must not access the network, cloud model APIs, or tracing services.
- Retrieval experiments must use a disposable collection. Do not reindex or
  write to a configured user collection.
- Keep generated results and private data out of version control. Publish only
  reviewed, sanitized summaries.
