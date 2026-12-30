# Model setup

FinFortress uses an OpenAI-compatible Chat Completions endpoint. The server
must support system messages, `temperature`, and JSON mode. The example
configuration uses `gemma-4-12B-it-qat-4bit` for both `LLM_MODEL` and
`GRADER_MODEL`. Gemma 4 E4B is a candidate to evaluate, not the default.

## Configure the endpoint

Start a chat server, then set its API root and exact served model IDs in
`.env`. The example endpoint is `http://127.0.0.1:8000/v1`.
Remote endpoints are rejected unless `FINFORTRESS_ALLOW_REMOTE_LLM=true`.

```dotenv
OPENAI_BASE_URL=http://127.0.0.1:8000/v1
OPENAI_API_KEY=local
LLM_MODEL=gemma-4-12B-it-qat-4bit
GRADER_MODEL=gemma-4-12B-it-qat-4bit
```

Replace `local` if the server requires a key. Both model roles use the same
endpoint and key. `LLM_MODEL` writes answers and profile suggestions.
`GRADER_MODEL` handles classification, calculation selection, grading, and
query rewrites.

The configured endpoint must support JSON-mode chat completions. Set
`HF_HUB_OFFLINE=0` for the first run so FinFortress can download its embedding
and reranking models. Set it to `1` only after those models are cached.

## Preflight and smoke checks

Run the model preflight before using the endpoint:

```bash
uv run --locked python scripts/model_preflight.py
```

It checks model IDs and sends a synthetic prompt to each distinct configured
role. It does not use profile text. Then run the smoke checks:

```bash
just smoke-grade
just smoke-generate
```

Inspect the logs, scores, answer, and citations. A successful process exit
does not guarantee a valid answer. If JSON parsing fails, check model IDs,
JSON-mode support, and server logs.

Changing chat models does not require re-indexing. Keep the embedding model
consistent with the vectors already stored in Qdrant.
