# Getting started

## Synthetic demo

The synthetic demo needs `uv` and `just`. It does not need Docker, a model
server, `.env`, or a source corpus.

```bash
git clone https://github.com/preludium/finfortress.git
cd finfortress
just install
just demo
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and try:

- `Jaki jest najnowszy kurs USD?`
- `Jaki był kurs USD 2026-12-20?`
- `Jaki jest mój limit IKZE w 2026 roku?`

The latest USD question uses a simulated fixture; the exact-date question has
no matching simulated observation and should not produce a rate. The personal
IKZE question should request more information. The demo uses placeholder
retrieval, not your index, and its figures are not current rates or limits.
It blocks non-loopback network access and private-profile access. Do not use
its answers for financial decisions.

## Full local application

### 1. Install

You need Git, `uv`, `just`, Docker Compose, and an OpenAI-compatible chat
server. `uv` reads `.python-version` and can install the project's Python
version.

```bash
git clone https://github.com/preludium/finfortress.git
cd finfortress
just install
cp .env.example .env
```

Run the remaining commands from the repository root.

### 2. Configure a chat endpoint

Start the server and edit `.env`. Use the OpenAI-compatible API root, not the
`/chat/completions` path. Set exact model IDs served by your endpoint.

```dotenv
OPENAI_BASE_URL=http://127.0.0.1:8000/v1
OPENAI_API_KEY=local
LLM_MODEL=your-generator-model-id
GRADER_MODEL=your-grader-model-id
HF_HUB_OFFLINE=0
```

Replace `local` if the server requires a key. The same model can serve both
roles. Remote endpoints are rejected unless
`FINFORTRESS_ALLOW_REMOTE_LLM=true`. Embedding and reranking models are
separate and may download from Hugging Face on first use. Set
`HF_HUB_OFFLINE=1` only after they are cached. See [Model setup](models.md).

### 3. Start Qdrant and ingest a source

Start Docker and check Qdrant:

```bash
just qdrant
curl -fsS http://localhost:6333/healthz
```

Add a public Polish finance source you have permission to use:

- Put a selectable-text PDF in `data/my_sources/`.
- Or create `data/my_sources/urls.json` with an article URL:

  ```json
  [{"url": "https://example.com/finance-article"}]
  ```

Example manifests are templates; the repository does not include a real
corpus. Then preview and ingest:

```bash
just ingest-sources-dry
just ingest-sources
just sources
```

If no chunks appear, inspect extraction warnings. Scanned PDFs require
Tesseract with Polish language data. Files attached in Open WebUI do not
populate the FinFortress index.

### 4. Start the API and chat UI

In separate terminals, run:

```bash
just api
just ui
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000). Create the first local
account and start a chat with **finfortress**. Ask a question covered by your
source, then check its citation and effective date.

`just ui` runs Open WebUI in a separate Python 3.11 tool environment and
stores its accounts and chats in ignored `data/open-webui/`. Use `just ui 3001`
if port 3000 is taken. The inference server on port 8000 must stay running.
Open WebUI is the supported user chat interface. `/query/stream` exposes node
progress; Open WebUI displays the completed answer.

An optional profile can be created from
`data/user_profile.example.md` as `data/user_profile.md`. Keep it private.
Restart the API after editing it. Remote model endpoints can receive profile
context when remote models are enabled.

### 5. Check the setup

The smoke checks use sample text; they do not prove that your indexed source
answers a question. Inspect output and logs:

```bash
just smoke-grade
just smoke-generate
just smoke-graph
```

The API docs are at [http://127.0.0.1:8001/docs](http://127.0.0.1:8001/docs).
The API has no login, so keep it on a trusted local machine. Stop each process
with `Ctrl+C`; `just qdrant-stop` stops Qdrant but retains its local data.
