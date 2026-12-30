# FinFortress task runner
# Install: brew install just
# Usage:   just          → list all recipes
#          just <recipe> → run a recipe

set dotenv-load := true

python := "uv run --locked python"

# ── Default ───────────────────────────────────────────────────────────────────

# List available recipes
default:
    @just --list

# ── Dependencies & vector store ───────────────────────────────────────────────

# Install Python dependencies
install:
    uv sync --locked

# Run the same lint and offline tests as CI
check:
    uv run --locked ruff check .
    HF_HUB_OFFLINE=1 {{ python }} -m pytest -q

# Start Qdrant vector store (data persisted to ./qdrant_data/)
qdrant:
    docker compose up -d
    @echo "Qdrant running at http://localhost:6333"

# Stop Qdrant
qdrant-stop:
    docker compose down

# ── Profile ───────────────────────────────────────────────────────────────────
# Open your personal financial profile in the default editor

# Copy the example first: cp data/user_profile.example.md data/user_profile.md
profile:
    @test -f data/user_profile.md || (echo "No profile found. Run: cp data/user_profile.example.md data/user_profile.md" && exit 1)
    $EDITOR data/user_profile.md

# ── Ingestion ─────────────────────────────────────────────────────────────────
# Ingest all sources from data/my_sources/ and embed into Qdrant:
#   data/my_sources/*.pdf    — local PDFs
#   data/my_sources/urls.json  — individual article URLs
#   data/my_sources/blogs.json — full-site blog crawls (entire sitemap)

# Safe to re-run — already-indexed items are skipped.
ingest-sources:
    {{ python }} scripts/ingest_my_sources.py
    {{ python }} ingest/embed_and_store.py

# Preview what would be ingested from data/my_sources/ without writing anything
ingest-sources-dry:
    {{ python }} scripts/ingest_my_sources.py --dry-run

# Embed all raw JSONL chunks into Qdrant (low-level, skips already-indexed chunks)
embed:
    {{ python }} ingest/embed_and_store.py

# Scrape and preview a single article without ingesting (useful for debugging scrapers)
scrape-url url:
    {{ python }} ingest/scrape_blogs.py --url {{ url }}

# ── Status ────────────────────────────────────────────────────────────────────

# Show chunk counts per source in the Qdrant collection
status:
    {{ python }} scripts/status.py

# List indexed domains with document and chunk counts
sources:
    {{ python }} scripts/sources.py

# Check whether a URL is already indexed in Qdrant

# Usage: just check-url https://inwestomat.eu/ike-przewodnik/
check-url url:
    {{ python }} scripts/check_url.py {{ url }}

# ── Smoke tests ───────────────────────────────────────────────────────────────

# Run all smoke tests in sequence
smoke: smoke-retrieval smoke-rerank smoke-grade smoke-generate smoke-graph smoke-calculate

# Launch the synthetic-only demo UI on 127.0.0.1:8501
demo:
    {{ python }} scripts/demo_launcher.py ui

# Replay synthetic evaluation cases; pass options through to eval_replay.py
[positional-arguments]
eval-replay *args:
    {{ python }} scripts/eval_replay.py "$@"

# Run the retrieval evaluator scaffold; model pin blockers fail closed.
[positional-arguments]
eval-retrieval *args:
    {{ python }} scripts/eval_retrieval.py "$@"

# Compare configured chat roles using synthetic prompts and explicit limits.
[positional-arguments]
eval-models *args:
    {{ python }} scripts/eval_models.py "$@"

# Migrate existing Qdrant collection to add native sparse (bm25) vectors.
# Run once after upgrading from the in-memory BM25 implementation.
backfill-sparse:
    {{ python }} scripts/backfill_sparse.py

# Re-index sparse vectors after a tokenizer change (e.g. after adding lemmatization).
# Skips the idempotency check — always rebuilds.
reindex-sparse:
    {{ python }} scripts/backfill_sparse.py --force

# Test hybrid retrieval (Qdrant dense + sparse + RRF) — no LLM calls
smoke-retrieval:
    {{ python }} scripts/smoke_retrieval.py

# Test the cross-encoder reranker (bge-reranker-v2-m3) — retrieval + rerank, no LLM
smoke-rerank:
    {{ python }} scripts/smoke_rerank.py

# Inspect the configured grader's scores on two passages
smoke-grade:
    {{ python }} scripts/smoke_grade.py

# Inspect the configured generator's answer and citations
smoke-generate:
    {{ python }} scripts/smoke_generate.py

# Run one question end-to-end through the full agent graph
smoke-graph:
    {{ python }} scripts/smoke_graph.py

# Test financial calculators — pure unit assertions + one LLM dispatch check
smoke-calculate:
    {{ python }} scripts/smoke_calculate.py

# ── Local LLM ────────────────────────────────────────────────────────────────

# Start oMLX local LLM server (OpenAI-compatible API at http://localhost:8000)
# Admin dashboard: http://localhost:8000/admin
omlx:
    mkdir -p ~/models
    omlx serve --model-dir ~/models

# ── Run ───────────────────────────────────────────────────────────────────────

# Start Open WebUI at http://127.0.0.1:3000 (run just api first)
ui $port="3000":
    #!/usr/bin/env bash
    set -euo pipefail
    umask 077
    data_dir="${FINFORTRESS_WEBUI_DATA_DIR:-$PWD/data/open-webui}"
    mkdir -p "$data_dir"
    cd "$data_dir"
    export DATA_DIR="$PWD"
    export OPENAI_API_KEY=finfortress-local OPENAI_API_BASE_URL=http://127.0.0.1:8001/v1
    export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
    export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"
    WEBUI_AUTH=true ENABLE_SIGNUP=false ENABLE_PERSISTENT_CONFIG=false OFFLINE_MODE=true \
        CORS_ALLOW_ORIGIN="http://127.0.0.1:$port" EMBEDDING_ENGINE=openai \
        EMBEDDING_OPENAI_API_BASE_URL="$OPENAI_API_BASE_URL" \
        ENABLE_OLLAMA_API=false ENABLE_OPENAI_API=true \
        OPENAI_API_BASE_URLS="$OPENAI_API_BASE_URL" OPENAI_API_KEYS="$OPENAI_API_KEY" \
        DEFAULT_MODELS=finfortress BYPASS_EMBEDDING_AND_RETRIEVAL=true \
        ENABLE_MEMORIES=false ENABLE_COMMUNITY_SHARING=false \
        DEFAULT_PROMPT_SUGGESTIONS='[{"content":"Czym różnią się IKE i IKZE? Podaj źródła."},{"content":"Jaki jest ostatni opublikowany kurs USD według NBP?"}]' \
        ENABLE_WEB_SEARCH=false ENABLE_CODE_EXECUTION=false ENABLE_CODE_INTERPRETER=false \
        ENABLE_TITLE_GENERATION=false ENABLE_TAGS_GENERATION=false \
        ENABLE_FOLLOW_UP_GENERATION=false ENABLE_AUTOCOMPLETE_GENERATION=false \
        ENABLE_RETRIEVAL_QUERY_GENERATION=false ENABLE_SEARCH_QUERY_GENERATION=false \
        exec uvx --python 3.11 --from open-webui==0.14.3 open-webui serve --host 127.0.0.1 --port "$port"

# Start the FastAPI backend at http://localhost:8001 (hot reload enabled)
api:
    {{ python }} -m uvicorn api.main:app --reload --host 127.0.0.1 --port 8001
