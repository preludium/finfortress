# FinFortress

FinFortress is a self-correcting RAG assistant for Polish personal finance.
It uses indexed Polish sources instead of general LLM knowledge.

---

## The problem

Generic LLMs give unreliable answers to Polish financial questions.
They do not have reliable data for current IKE/IKZE contribution limits, WIBOR/WIRON rates, Belka tax rules, or BGK housing programs.
They can give specific answers that are not correct.
This information is Poland-specific.
It changes each year.
LLM training data contains little of this information.

FinFortress builds answers from indexed Polish sources.
The source list includes KNF, NBP, podatki.gov.pl, inwestomat.eu, and marciniwuc.com.
A grader LLM scores each retrieved chunk for relevance.
A low score triggers a query rewrite.

The system retrieves data again with the rewritten query.
The system fetches current rates for each query.
The system never indexes current rates.

---

## System operation

```
Question
   │
   ▼
┌──────────┐
│ Classify │  → query_type (factual | calculation | comparison | advice)
└──────────┘    needs_live_data flag
   │
   ▼
┌────────────┐
│ Fetch live │  → calls NBP API or obligacje scraper when needed
└────────────┘
   │
   ▼
┌──────────┐
│ Retrieve │  → dense (e5-large / Qdrant) + sparse (Qdrant native), merged with RRF
└──────────┘    returns top-6 chunks
   │
   ▼
┌──────────┐
│  Grade   │  → scores each chunk 0–1 for relevance, detects stale docs
└──────────┘
   │
   ├── avg_grade ≥ 0.6 ─────────────────────────────────┐
   │                                                     ▼
   ├── needs_rewrite, rewrite_count < 2 ──► Rewrite ──► Retrieve (loop)
   │
   └── give_up (max rewrites exhausted, grade still low)
          │                                              │
          ▼                                              ▼
      ┌──────────┐                                ┌──────────┐
      │ Fallback │                                │ Generate │
      └──────────┘                                └──────────┘
      transparent no-answer +                     answer + citations +
      source suggestions                          confidence + disclaimer
```

The graph uses LangGraph.
The design decisions and reasons are in [`docs/architecture.md`](docs/architecture.md).

---

## Stack

| Layer               | Default (local)                                 | Alternative (cloud) |
| ------------------- | ----------------------------------------------- | ------------------- |
| Generator LLM       | `gemma-4-26B-A4B` via oMLX (MLX, Apple Silicon) | OpenAI GPT-4o       |
| Grader LLM          | `gemma-4-E4B` via oMLX (MLX, Apple Silicon)     | OpenAI GPT-4o-mini  |
| Embeddings          | `intfloat/multilingual-e5-large` (local)        | None                |
| Vector store        | Qdrant (Docker)                                 | Qdrant Cloud        |
| Keyword search      | Sparse vectors in Qdrant (Modifier.IDF)         | None                |
| Retrieval fusion    | Reciprocal Rank Fusion                          | None                |
| Agent orchestration | LangGraph                                       | None                |
| API                 | FastAPI + SSE streaming                         | None                |
| Demo UI             | Streamlit                                       | Streamlit Cloud     |

The default setup operates entirely on Apple Silicon.
The recommended system has 48 GB of unified memory.
Setup details are in [`docs/local-llm-setup.md`](docs/local-llm-setup.md).

---

## Personalized answers

FinFortress answers general Polish finance questions by default.
A personal profile adds the financial context of the user to each answer.
The user provides the profile once.

```bash
cp data/user_profile.example.md data/user_profile.md
# describe your financial situation, then restart the app
```

Setup details are in the [**Personal profile**](docs/getting-started.md#set-up-your-personal-profile) section.

---

## Data sources

| Source                    | Type           | Topics                                        |
| ------------------------- | -------------- | --------------------------------------------- |
| inwestomat.eu             | Blog HTML      | ETFs, IKE/IKZE, Belka tax, passive investing  |
| marciniwuc.com            | Blog HTML      | Mortgages, retirement planning, budgeting     |
| KNF / inwestoredukacja.pl | Gov HTML + PDF | IKE/IKZE rules, PPK, fund regulation          |
| podatki.gov.pl            | PDF            | PIT filing, capital gains (PIT-38), Belka tax |
| isap.sejm.gov.pl          | Legal text     | Ustawa o PIT, IKE/IKZE, obligacjach           |
| obligacjeskarbowe.pl      | HTML           | Bond product descriptions, purchase guide     |
| uokik.gov.pl              | Gov HTML       | Mortgage consumer rights, RRSO                |
| bgk.pl                    | PDF            | Government housing programs                   |
| nbp.pl                    | HTML reports   | WIBOR/WIRON transition, inflation reports     |

The system fetches current WIBOR/WIRON, NBP reference rate, and bond rates for each query.
The system never indexes these rates.
Full source details are in [`docs/data-sources.md`](docs/data-sources.md).

---

## Quick start

Enter the commands in this order to start FinFortress.

```bash
git clone https://github.com/preludium/finfortress && cd finfortress
uv sync
cp .env.example .env          # fill in OPENAI_API_KEY or oMLX config
docker compose up -d          # start Qdrant
# drop PDFs in data/my_sources/, add blog URLs to data/my_sources/blogs.json
just ingest-sources           # extract, scrape, embed (~30–90 min first run)
streamlit run app/streamlit_app.py
```

The full setup is in [`docs/getting-started.md`](docs/getting-started.md).
That document covers oMLX configuration and smoke tests.

---

## Planned improvements

The project has these planned improvements:

- [ ] [A golden dataset for Polish finance](https://github.com/preludium/finfortress/issues/29)
- [ ] Reproducible RAG evaluation
- [ ] Baseline metric results
- [ ] Regression evaluation in CI

---

## Documentation

| Document                                                       | Content                                                                               |
| -------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| [`docs/getting-started.md`](docs/getting-started.md)           | Installation, configuration, personal profile setup, ingestion, smoke testing         |
| [`docs/architecture.md`](docs/architecture.md)                 | Design decisions and reasons for retrieval, grading, embeddings, and the vector store |
| [`docs/api.md`](docs/api.md)                                   | API reference: POST /query, POST /query/stream (SSE), GET /health                     |
| [`docs/configuration.md`](docs/configuration.md)               | All environment variables with defaults                                               |
| [`docs/data-sources.md`](docs/data-sources.md)                 | Each source, its type, topics, trust hierarchy, and exclusions                        |
| [`docs/local-llm-setup.md`](docs/local-llm-setup.md)           | oMLX setup and model recommendations by RAM                                           |
| [`docs/implementation-notes.md`](docs/implementation-notes.md) | Practical details about e5 prefixes, the Qdrant volume, and grader JSON parsing       |
| [`docs/evaluation.md`](docs/evaluation.md)                     | Planned RAG evaluation, target metrics, and golden dataset design                     |

---

## License

MIT
