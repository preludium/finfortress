# Architecture

FinFortress is a Polish personal-finance assistant. The full application
combines retrieved passages from documents you index with selected live data
and Python calculations. The separate synthetic demo substitutes deterministic
providers and does not use a model, real corpus, or external network.

## Ingestion

The repository does not ship a real source corpus. Operators add local PDFs
or source manifests under `data/my_sources/` and run the ingestion commands.
The pipeline extracts text and metadata, splits documents into passages,
embeds them, and stores dense and sparse vectors in Qdrant. Ingestion
identities support safe repeated runs. See the recipes in the `Justfile` and
[Getting started](getting-started.md).

## Runtime flow

```mermaid
flowchart TD
    U[User] --> UI[Open WebUI or API]
    UI --> G[LangGraph workflow]
    G --> C{Classify}
    C -->|Needs clarification| CQ[Clarify]
    C -->|Profile update| PS[Profile suggestion]
    C -->|Other request| L[Fetch selected live data]
    L --> CAL[Select and run calculation when applicable]
    CAL --> E[Add required evidence]
    E --> R[Retrieve passages]
    R --> RR[Rerank]
    RR --> GR[Grade relevance and freshness]
    GR -->|Required facts complete or sufficient context| A[Generate answer]
    GR -->|Live data or calculation available| A
    GR -->|Missing or conflicting required fact| AB[Scoped abstention]
    GR -->|Weak evidence and rewrites remain| RW[Rewrite search query]
    RW --> R
    GR -->|Insufficient evidence| F[Scoped fallback]
    CQ --> END([End])
    PS --> END
    A --> END
    AB --> END
    F --> END
```

`/v1/chat/completions` is the OpenAI-compatible adapter used by Open WebUI.
It returns a completed answer; its SSE mode does not stream answer tokens.
`/query` returns structured fields. `/query/stream` emits node progress and
then the result. Open WebUI is the supported user chat interface.

For ordinary questions, the live-data and calculation nodes run only the
tools the request needs. The graph then retrieves passages. Grading may request a rewritten
search query; the original user question remains the question to answer.
Required-fact validation checks evidence before generation where applicable.

## Retrieval and evidence

At query time, retrieval combines dense and sparse candidates, reranks them,
and grades relevance and freshness. Advice searches can be restricted to
configured blog sources; other query types search the full corpus. If the
sparse index is unavailable, retrieval uses dense results only.

On re-ingestion, the indexer uses a stable document ID and matching URL to find superseded
chunks. It removes them after the replacement vectors have been written.
These writes are not atomic: if indexing stops mid-batch, rerun it before
serving queries. Records without a stable ID or an unambiguous matching URL
need separate cleanup or a rebuild.

Selected NBP exchange rates, government-bond rates, and ETF prices are fetched
at query time, not indexed. WIBOR and WIRON are not fetched. A model selects
supported calculation formulas and extracts inputs; Python performs the
arithmetic without network calls. See
[Financial calculations](financial-calculations.md) for formulas and
assumptions.

## Models

| Role | Use |
| --- | --- |
| `LLM_MODEL` | Answers and profile suggestions |
| `GRADER_MODEL` | Classification, calculation selection, grading, and query rewrites |
| Embedding model | Dense passage and query vectors |
| Cross-encoder reranker | Ordering retrieved passages |

The chat roles share the endpoint configured in `.env`; one chat model can
serve both roles. Embedding and reranking models are separate. See
[Model setup](models.md).

## Synthetic demo boundary

`just demo` starts the Streamlit chat with an injected synthetic graph. Its
provider stubs return fixed data, and retrieval returns placeholder content.
The launcher disables dotenv loading and removes model/tracing environment
variables before importing application code. It blocks non-loopback socket
connections and denies access to `data/user_profile.md`. The demo is useful
for exercising the interface and synthetic paths, not for assessing live
integration, model output, or financial correctness.

## Privacy and security

- Open WebUI stores its chat history in `data/open-webui/`. The chat adapter
  uses prior turns supplied in each request and does not persist API
  checkpoints.
- `/query` uses checkpointed conversation state in `data/memory.sqlite`, keyed
  by `thread_id`.
- Keep profiles, conversations, source documents, credentials, logs, and
  vector-store data private.
- The API has no login. Keep it bound to loopback on a trusted machine.
- Local inference does not prevent ingestion and live-data tools from making
  network requests. A remote model endpoint can receive prompts and profile
  context if remote models are enabled.

Calculations use model-selected formulas and extracted inputs, then run in
Python. Results depend on implemented assumptions and are not financial
advice or a guarantee of future results.
