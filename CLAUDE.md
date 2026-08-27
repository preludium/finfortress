# FinFortress AI assistant context

## What this project is

FinFortress is a RAG assistant for Polish personal finance.
It answers questions about Polish taxes, mortgages, ETFs, IKE/IKZE, and government bonds.
The assistant uses indexed Polish sources instead of general LLM training data.

The core is a self-correcting agent loop built with LangGraph.
After retrieval, a grader scores chunk relevance and date mismatches.
A low score causes a query rewrite and another retrieval cycle.
The graph allows two rewrites, then uses fallback.

The application reads the financial profile from `data/user_profile.md`.
It adds the profile to each prompt.
The profile gives each answer financial context.
The user provides the profile once.

## LLM stack

The default stack uses local oMLX models on Apple Silicon.
The cloud option uses OpenAI models with the same code.
Environment variables select the cloud option.

| Role | Default model | OpenAI alternative |
|---|---|---|
| Generator | `gemma-4-26B-A4B-it-OptiQ-4bit` via oMLX | `gpt-4o` |
| Grader | `gemma-4-E4B-it-MLX-4bit` via oMLX | `gpt-4o-mini` |
| Embeddings | `intfloat/multilingual-e5-large` (local, always) | None |

Setup details are in `docs/local-llm-setup.md`.
The document describes oMLX setup and model tiers by RAM.

## Project structure (actual files)

```
finfortress/
├── Justfile                   # task runner — use `just` for all commands
├── .env.example               # copy to .env, fill keys
├── docker-compose.yml         # Qdrant service
│
├── agent/
│   ├── graph.py               # LangGraph graph + routing logic
│   ├── state.py               # AgentState TypedDict + INITIAL_STATE
│   ├── profile.py             # load_profile() + format_profile_block()
│   ├── nodes/
│   │   ├── classify.py        # sets query_type + needs_live_data
│   │   ├── fetch_live.py      # calls NBP / obligacje tools if needed
│   │   ├── retrieve.py        # hybrid dense+sparse retrieval, RRF fusion (top 12)
│   │   ├── rerank.py          # cross-encoder rerank (bge-reranker-v2-m3), 12→6
│   │   ├── grade.py           # per-chunk relevance scoring + stale detection
│   │   ├── rewrite.py         # rewrites query on grade failure
│   │   ├── generate.py        # build_generate_node(profile_block="")
│   │   └── fallback.py        # graceful no-answer with source suggestions
│   ├── tools/
│   │   ├── nbp_rates.py       # live WIBOR/WIRON + exchange rates
│   │   └── obligacje_rates.py # live bond rates (HTML scrape, no API)
│   └── prompts/               # classify.py, grade.py, rewrite.py, generate.py
│
├── ingest/
│   ├── scrape_blogs.py        # sitemap crawl → article extractor
│   ├── download_pdfs.py       # PDF download + text extraction (PyMuPDF→pdfplumber→OCR)
│   ├── embed_and_store.py     # chunk + embed + upsert to Qdrant (idempotent)
│   └── utils/
│       ├── chunker.py         # RecursiveCharacterTextSplitter wrapper
│       ├── cleaner.py         # HTML article body extractor
│       ├── embeddings.py      # E5Embeddings with query:/passage: prefixes
│       ├── hasher.py          # SHA-256 dedup hash
│       └── sparse_vectorizer.py # TF sparse vectors for Qdrant (simplemma lemmatization + zlib.crc32 token IDs)
│
├── api/
│   ├── main.py                # FastAPI + CORS + startup (loads graph)
│   ├── schemas.py             # QueryRequest, QueryResponse
│   └── routes/
│       ├── query.py           # POST /query (sync) + POST /query/stream (SSE)
│       ├── health.py          # GET /health
│       └── sources.py         # GET /sources
│
├── app/
│   └── streamlit_app.py       # Chat UI + sidebar profile viewer
│
├── scripts/
│   ├── ingest_my_sources.py   # ingest data/my_sources/ (PDFs, URLs, blogs)
│   ├── backfill_sparse.py     # one-time migration: add sparse vectors to existing collection
│   ├── smoke_retrieval.py     # test hybrid retrieval, no LLM calls
│   ├── smoke_rerank.py        # test retrieval + cross-encoder rerank, no LLM
│   ├── smoke_grade.py         # test grader JSON output
│   ├── smoke_generate.py      # test generator structured output
│   ├── smoke_graph.py         # end-to-end graph run on sample question
│   ├── status.py              # chunk counts per source in Qdrant
│   ├── sources.py             # indexed domains with doc + chunk counts
│   ├── check_url.py           # check if URL already indexed
│   └── graph.py               # generate agent graph diagram PNG
│
├── data/
│   ├── my_sources/                    # GITIGNORED (except *.example.json)
│   │   ├── *.pdf                      # local PDFs to index
│   │   ├── pdfs.json                  # GITIGNORED — PDF metadata (title, author, date, topics)
│   │   ├── pdfs.example.json          # committed template
│   │   ├── blogs.json                 # GITIGNORED — full-site blog crawls (url, author, topics)
│   │   ├── blogs.example.json         # committed template
│   │   ├── urls.json                  # GITIGNORED — individual article URLs (url, author, topics)
│   │   ├── urls.example.json          # committed template
│   │   └── extracted/                 # GITIGNORED — editable .txt per PDF/URL (fix OCR errors here)
│   ├── user_profile.example.md        # template — copy to user_profile.md
│   └── user_profile.md                # GITIGNORED — personal financial data
│
└── docs/
    ├── getting-started.md     # install, configure, ingest, run
    ├── api.md                 # POST /query, POST /query/stream, SSE events
    ├── configuration.md       # all env vars with defaults
    ├── architecture.md        # design decisions with rationale
    ├── data-sources.md        # every source + trust hierarchy
    ├── local-llm-setup.md     # oMLX + model tiers by RAM
    ├── implementation-notes.md # gotchas (e5 prefixes, Qdrant volume, etc.)
    ├── evaluation.md          # planned RAGAS methodology and dataset design
    └── assets/agent_graph.png # LangGraph diagram (regenerate: just graph)
```

## Local operation

Use `just` for all commands.
Enter `just` to list the available commands.

```bash
just install              # uv sync
just qdrant               # docker compose up -d
just ingest-sources       # ingest data/my_sources/ + embed (main ingestion command)
just ingest-sources-dry   # preview what would be ingested, no writes
just embed                # embed all raw JSONL into Qdrant (low-level)
just smoke                # all smoke tests
just ui                   # streamlit run app/streamlit_app.py
just api                  # uvicorn api.main:app --reload --port 8000
just status               # chunk counts per source
just sources              # indexed domains summary
just check-url <url>      # is this URL already indexed?
just scrape-url <url>     # preview article scrape without ingesting
just backfill-sparse      # one-time: migrate existing collection to add native sparse vectors
just reindex-sparse       # re-index sparse after tokenizer changes (runs backfill with --force)
just graph                # generate + open agent graph diagram
```

## User profile

The profile is a free-text Markdown file.
The user writes the financial situation in this file.
The file has no schema or required fields.
The application loads the file at startup.
The application adds the file content to each prompt.

```bash
cp data/user_profile.example.md data/user_profile.md
# write your situation, restart app
```

The file is in `.gitignore`.
The Streamlit sidebar shows a profile summary.

## Knowledge base (current state)

The current knowledge base has these counts:

```
inwestomat.eu      334 docs   26,579 chunks   (ETF, IKE/IKZE, Belka, pasywne)
marciniwuc.com     776 docs   35,263 chunks   (kredyty, planowanie, ubezpieczenia)
isap.sejm.gov.pl     2 docs    1,350 chunks   (ustawa PIT, ustawa IKE/IKZE)
www.infakt.pl       ~5,922 chunks             (JDG, podatki, faktury)
─────────────────────────────────────────────
TOTAL             ~71,939 chunks (lemmatized sparse vectors, 2026-06)
```

The application does not index these sources:

- `podatki.gov.pl`
- `KNF`
- `obligacjeskarbowe.pl`
- NBP reports
- `UOKiK`
- `BGK`

## Key design decisions

The project uses these design decisions:

- **`multilingual-e5-large`**: The project uses `multilingual-e5-large` for embeddings. The `ada-002` model performs worse with Polish financial terms. The local E5 model is free and understands Polish. The `E5Embeddings` wrapper adds `query:` and `passage:` prefixes.
- **Hybrid retrieval (dense + sparse, RRF)**: The retriever uses dense and sparse search with RRF. Dense search finds synonyms. Sparse search finds exact codes such as `COI0325` and `WIRON 3M`. Qdrant provides the sparse vectors with `Modifier.IDF`. RRF combines the results without score calibration.
- **Hybrid retrieval weights**: Sparse search has a 40% weight. Dense search has a 60% weight.
- **Hybrid retrieval tokenizer**: `simplemma` lemmatizes Polish text. A regular expression removes punctuation. `zlib.crc32` hashes the tokens. The system does not need a vocabulary file. A tokenizer change requires `just reindex-sparse`.
- **Cross-encoder rerank (12 to 6) before grading**: The `bge-reranker-v2-m3` cross-encoder reads each question and chunk together. The retriever gets 12 chunks. The reranker sends the six best chunks to the grader. The grader makes six LLM calls. The application loads the model once at startup. The model operates on local CPU or MPS.
- **Cross-encoder timing and mode**: Each pass takes about 100-200 ms for 12 pairs. Raw logits determine the order. The model does not use a threshold. With `RERANK_ENABLED=false`, the application bypasses reranking and keeps the top chunks. This option supports A/B benchmarking.
- **Grading threshold 0.6**: The grading threshold is 0.6. A lower average means that the chunks do not provide enough information. The graph then rewrites the query.
- **Maximum of two rewrites**: The graph allows two rewrites. After the second low-grade attempt and a threshold-level `avg_grade`, the graph returns low confidence. After the second low-grade attempt and a lower average, the graph returns fallback.
- **Small grader model**: A small model performs grading. The grader makes six calls per query. A 32B model costs 5-10 times more. A 7B model is sufficient for binary relevance.
- **Live rate data**: The application never indexes rate data. WIBOR, WIRON, and bond rates change each day. The tools fetch these values live. The grader detects stale indexed data.
- **Free-text profile**: The project uses a free-text profile instead of a Pydantic schema. An LLM understands natural language better than fixed structures. The profile has no schema maintenance or fixed list of values. The user can add more detail to the profile.

## AgentState

```python
class AgentState(TypedDict):
    question:        str
    current_query:   Optional[str]   # None = use question; set by rewrite node
    query_type:      str             # factual|calculation|comparison|advice
    needs_live_data: bool
    context:         List[Document]
    avg_grade:       float
    needs_rewrite:   bool
    stale_data:      bool
    rewrite_count:   int             # max 2
    live_data:       Optional[str]
    answer:          Optional[str]
    citations:       Optional[List[Citation]]
    confidence:      Optional[str]   # high|medium|low
    disclaimer:      Optional[str]   # non-None for advice queries
    give_up:         bool
```

## Do not do these things

Follow these rules:

- Do not commit `.env`, `data/user_profile.md`, `data/my_sources/`, `qdrant_data/`, or `data/raw/`. Read `.gitignore` for the full list.
- Do not embed a full article as one vector. Split the article into chunks of 512 tokens with 64-token overlap.
- Do not use English-only embeddings. Polish vocabulary performs worse with them.
- Do not index NBP or obligacje rates. Fetch these rates live.
- Do not skip grading. Retrieval alone is not reliable for financial questions.
- Do not answer an advice query without a disclaimer.

## Open GitHub issues

| # | Title | Priority |
|---|---|---|
| #4 | feat: strategy session mode | Medium - depends on memory + calculators |
| #5 | chore: index remaining gov sources | Medium - podatki.gov.pl, KNF, and more |
| #12 | feat: ingestion sidecar files | Low - incremental updates + OCR quality |
| #13 | feat(calculator): BK2% overpayment formula | High - window opens after 3yr lock-in |
| #14 | feat(calculator): retirement accumulation projector | Medium - FIRE / IKE value at retirement |
| #15 | feat(calculator): cash allocation comparison tool | **in progress** |
| #16 | feat(calculator): rental yield vs sell (BK2% apartment) | Low - multi-year planning |
| #18 | chore: add sources (kredyt budowlany, najem, bond rolling) | Medium |
| #31 | feat(tools): Polish inflation tool (Eurostat HICP API) | Medium - monthly CPI trend |

Repository: https://github.com/preludium/finfortress
