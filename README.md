# FinFortress

Polish financial figures are date- and category-sensitive. A language model
can return a confident number without the right publication, date, or scope.
FinFortress is a local research assistant that retrieves source passages,
checks evidence, and can abstain when it cannot support an answer.

## Synthetic demo

Install Git, `uv` and `just`. The first install downloads dependencies.
After that, the demo runs with fixed synthetic data and requires no model
server, source corpus or external network access.

```bash
git clone https://github.com/preludium/finfortress.git
cd finfortress
just install
just demo
```

## What it does

For trusted local use, FinFortress can ingest documents you choose, retrieve
and rerank passages, grade evidence, and produce cited answers or scoped
fallbacks. Selected live rates are fetched at query time; supported arithmetic
runs in Python. It does not ship a real source corpus. Review the source and
access terms before indexing anything.

## Runtime flow

```mermaid
flowchart TD
    U[User] --> UI[Open WebUI or API]
    UI --> G[LangGraph workflow]
    G --> C{Classify}
    C -->|Clarify| Q[Ask for details]
    C -->|Profile update| P[Suggest profile update]
    C -->|Other request| L[Fetch selected live data]
    L --> F[Select and run supported calculation]
    F --> E[Add required evidence]
    E --> R[Retrieve indexed passages]
    R --> RR[Rerank passages]
    RR --> GR[Grade relevance and freshness]
    GR -->|Required facts complete or sufficient context| A[Generate cited answer]
    GR -->|Live data or calculation available| A
    GR -->|Required evidence missing or conflicting| AB[Scoped abstention]
    GR -->|Weak evidence and retries left| RW[Rewrite search query]
    RW --> R
    GR -->|Insufficient evidence| FB[Scoped fallback]
```

The graph can use live evidence and retrieval in the same request. Retrieval
uses dense and sparse candidates, reranking, and relevance/freshness grading.
Required facts can receive an additional evidence check. The user question is
not replaced by a rewritten search query.

## Engineering decisions

- **Evidence is explicit:** financial facts carry source identity and effective
  dates; missing or inconsistent required evidence can lead to abstention.
- **Arithmetic is deterministic:** the model selects a supported calculation
  and extracts inputs; Python performs the arithmetic.
- **Live observations stay live:** selected rates and prices are fetched at
  query time, not mixed into the indexed corpus.
- **Local-first, not offline-by-default:** model endpoints and data services
  can make network requests. The synthetic demo separately blocks non-loopback
  access and private profile access.
- **Dense retrieval remains the baseline:** the small paired pilot found no
  hybrid retrieval gain; see the denominator and limits below.

Further rationale is in [design decisions](docs/decisions/README.md).

## Evaluation snapshot

```bash
just check           # Lint and offline tests
just eval-replay     # Replay synthetic scenarios without a model server
just eval-retrieval  # Compare dense and hybrid search with pinned embedding weights
```

The recorded paired retrieval pilot was valid for 12/12 synthetic cases per
arm. On the 7 cases with relevant documents, dense and hybrid both scored
Recall@5 **1.0000** and MRR@5 **0.9286**; paired outcomes were 0 wins, 7 ties,
0 losses. Five cases were tool/refusal cases without a labeled relevant
document and were excluded from ranking metrics. This small synthetic pilot
does not establish general retrieval quality; latency, cost, and reranker
comparisons were not measured.

Offline replay passed twice with no pilot or adversarial findings; its
negative control failed with the expected unsupported-amount finding.
Synthetic compatibility checks passed for the configured model roles in the
recorded single-pass runs. These are replay and interface-compatibility
results, not real-data accuracy or model-quality evidence. Details and
limitations: [evaluation report](eval/report.md).

## Trusted local setup

For the full application, install Git, `uv`, `just`, Docker Compose, and an
OpenAI-compatible chat server. Follow
[Getting started](docs/getting-started.md) to configure the endpoint, start
Qdrant, add a source, and run the API and supported Open WebUI interface.
Review [Architecture](docs/architecture.md), [model setup](docs/models.md),
and [financial calculations](docs/financial-calculations.md) before use.

The API has no login; keep it bound to loopback on a trusted machine. A remote
model endpoint can receive prompts and enabled profile context. Keep profiles,
conversations, credentials, source files, logs, and vector-store data private.
FinFortress is a research tool, not financial, tax, or legal advice.
