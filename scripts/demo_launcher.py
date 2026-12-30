"""Start one loopback-only process with synthetic dependencies."""

from __future__ import annotations

import argparse
import os
import sys

import dotenv

# These must happen before any application module can load .env or providers.
dotenv.load_dotenv = lambda *args, **kwargs: False
for key in tuple(os.environ):
    if key.startswith(("OPENAI_", "LANGCHAIN_", "LANGSMITH_")):
        os.environ.pop(key)

from scripts import demo_runtime, synthetic_demo

synthetic_demo.install_egress_guard()
demo_runtime.factory = synthetic_demo.build_synthetic_graph

parser = argparse.ArgumentParser()
parser.add_argument("interface", choices=("api", "ui"))
parser.add_argument("--port", type=int)
args = parser.parse_args()

if args.interface == "api":
    import asyncio
    import uvicorn
    from api.main import app

    app.state.synthetic_demo = True
    app.state.agent = asyncio.run(synthetic_demo.build_synthetic_graph())
    app.state.chat_agent = app.state.agent
    uvicorn.run(app, host="127.0.0.1", port=args.port or 8001)
else:
    from streamlit.web import cli

    sys.argv = [
        "streamlit",
        "run",
        "app/streamlit_app.py",
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(args.port or 8501),
    ]
    raise SystemExit(cli.main())
