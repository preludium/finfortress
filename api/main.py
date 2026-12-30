from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

from api.routes.chat import router as chat_router
from api.routes.health import router as health_router
from api.routes.query import router as query_router
from api.routes.sources import router as sources_router

app = FastAPI(
    title="FinFortress API",
    description="Polish personal finance RAG assistant",
    version="0.1.0",
)

_CORS_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:8501").split(",") if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "Accept"],
)

app.include_router(health_router)
app.include_router(sources_router)
app.include_router(query_router)
app.include_router(chat_router)


@app.on_event("startup")
async def startup():
    if getattr(app.state, "synthetic_demo", False):
        return
    log.info("Building agent graph (loads e5-large, connects to Qdrant)…")
    from agent.graph import build_workflow, compile_with_memory

    workflow = build_workflow()
    app.state.agent = await compile_with_memory(workflow)
    app.state.chat_agent = workflow.compile()
    log.info("Agent ready.")
