"""Print the configured generator's answer to a synthetic question."""

import logging
from pathlib import Path

ROOT = Path(__file__).parent.parent

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
)

from langchain_core.documents import Document
from agent.nodes.generate import build_generate_node

generate = build_generate_node()

state = {
    "question": "Jaki jest limit wpłat na IKE w 2025 roku?",
    "query_type": "factual",
    "avg_grade": 0.85,
    "live_data": None,
    "context": [
        Document(
            page_content="Limit wpłat na IKE w 2025 roku wynosi 26 019 zł.",
            metadata={
                "source": "example.org",
                "author": "FinFortress",
                "url": "https://example.org/ike",
                "title": "Przykład IKE",
                "date": "2025-01-10",
            },
        ),
    ],
    "rewrite_count": 0,
    "give_up": False,
}

result = generate(state)
print("\n--- Answer ---")
print(result["answer"])
print("\n--- Citations ---")
for c in result["citations"]:
    print(f"  {c['source']} | {c['author']} | {c['date']}")
print(f"\nConfidence: {result['confidence']}")
print(f"Disclaimer: {result['disclaimer']}")
