# Evaluation results

## Offline replay

The replay suite contains nine synthetic pilot cases. Repeated network-denied
runs produced matching actions, tool calls, evidence, citations, and score
findings. The standard replay had no findings. The negative control intentionally
altered a scored response and produced the expected single finding:
`usd-timeout-v1 / unsupported_amount`.

Run `just check` for the offline test suite and `just eval-replay` for the
scored scenarios. The [protocol](README.md) includes a negative control.

## Synthetic UI and API

Three synthetic prompts were exercised in the UI on 2026-12-30:

| Request | Expected behavior |
| --- | --- |
| Latest USD rate | A clearly marked simulated value and synthetic citation |
| IKZE limit with missing personal category | Ask whether the user operates a business |
| USD rate for an unavailable exact date | Abstain without a numeric amount or citation |

Earlier UI and API checks observed these outcomes. The positive example used a
simulated USD rate of 4.1234 PLN dated 2026-12-24, labelled as synthetic and not
an NBP observation. The exact-date refusal contained no numeric characters and
no citation. A separate earlier loopback API exercise observed matching
`answer`, `clarify`, and `abstain` decisions for the same three request types.

These are synthetic application checks. They do not establish live-data
availability, financial validity, or user-facing quality on real personal data.

## Paired retrieval pilot

The evaluator compares dense and hybrid retrieval against the same frozen
12-case manifest. It uses a disposable in-memory Qdrant collection, pinned model
revisions, and identical inputs for both arms. Reranking is not part of this
dense-versus-hybrid comparison.

The recorded run was valid for all 12 cases in each arm. Seven cases had a
labelled relevant document and were eligible for ranking metrics; five tool or
refusal cases had no relevant retrieval document.

| Arm | Valid cases | Eligible | Recall@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: |
| Dense | 12/12 | 7 | 1.0000 | 0.9286 |
| Hybrid | 12/12 | 7 | 1.0000 | 0.9286 |

Paired results on the seven eligible cases: zero wins, seven ties, zero losses.
For `retrieval-exact-plx-204a-v1`, both arms ranked the superseded
`bond-PLX-204A-old` above the relevant `bond-PLX-204A`, which remained in the
top five.

The pilot supports retaining dense retrieval as the simpler baseline; it shows
no quality gain from hybrid retrieval. Seven eligible synthetic cases are too
few for a general performance claim. Latency and cost were not measured, and
reranking was not compared.

## Local model compatibility pilot

Synthetic prompts were used to check whether configured local model roles
returned valid structured JSON or plain text as required. The baseline 12B
configuration passed one check per role. A one-role-change run with the E4B
candidate passed four grader-role checks; the remaining two roles stayed on the
baseline model.

This is compatibility evidence, not a model-quality comparison. The local API
did not expose immutable artifact revisions or context-window limits. Controlled
cold/warm repetitions and a combined-graph run were not completed. No default
change is supported by this pilot.

## Local graph smoke test

On 2026-12-30, `gemma-4-12B-it-qat-4bit` ran the LangGraph workflow on
three synthetic questions. The run used an empty profile, the 11 documents
in [the synthetic corpus](corpus.jsonl), in-memory Qdrant, multilingual E5
embeddings, hybrid search and a BGE reranker. The graph graded one passage
per question and allowed one rewrite. The clock was fixed to 2026-12-28.
The exchange-rate provider returned a fixture, without contacting NBP.

| Question | Observed result |
| --- | --- |
| Settlement period for fictional LUMA savings | 30 days, citing `savings-LUMA` |
| Latest USD rate | Matched the fixture value, date and evidence ID |
| USD rate on 2026-12-20 | Abstained with no amount or citation |

This was a separate, single-pass integration check with eight chat requests
and two model-list requests, including one rejected authentication attempt.
It used local inference only. The scripted demo and offline replay do not
reproduce this run. The USD observation was simulated, even though the graph
rendered the provider's NBP citation.

## Scope and limitations

The checks cover synthetic inputs and a small retrieval pilot. They do not
measure financial correctness on real user data, deployment behavior, broad
retrieval quality, or model quality. The three demo scenarios were also
verified in a browser. See the [synthetic demo walkthrough](t011-run.md).
