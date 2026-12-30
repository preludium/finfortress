# FinFortress agent instructions

FinFortress is a Polish personal-finance RAG assistant. Check the source and
`docs/` for current behavior rather than relying on inventories or model lists.

## Development

- Use `just` for project operations; run `just` to list recipes.
- Run `just check` for the same locked Ruff and pytest checks as CI.
- Use relevant `just smoke-*` recipes for integration checks. They can require
  local services, models, or network access.

## Safety and data

- Treat financial profiles, conversations, source documents, credentials, and
  vector-store data as private. Never commit them; check `.gitignore` before
  adding files. Do not expose personal data in logs, examples, or reports.
- Fetch current rates live rather than indexing them. Preserve retrieval grading,
  source citations, fallback behavior, and disclaimers for financial advice.
- Preserve E5 `query:` and `passage:` prefixes and chunk source documents rather
  than embedding whole articles. Sparse tokenizer changes require
  `just reindex-sparse`.

## Planning workflow

When a task explicitly asks for planned work and the planning artifacts are
present, read the relevant constitution, specification, plan, and tasks before
implementation. Select an unblocked task and check it off only after verifying
its acceptance criteria. Do not treat planning artifacts as current product
behavior, and keep future commands out of setup instructions until they run.

If using an external Spec Kit installation with this repository's feature
files, set `SPECIFY_INIT_DIR` to the repository root and
`SPECIFY_FEATURE_DIRECTORY` to the applicable feature directory. Use
`SPECIFY_FEATURE_NO_PERSIST=1` for parallel work. These settings are optional;
do not assume a particular Spec Kit version or planning feature is active.
