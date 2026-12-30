#!/usr/bin/env python
"""Check configured chat model IDs and JSON-mode support before inference."""

from agent.llm_config import preflight


def main() -> int:
    try:
        models = preflight()
    except ValueError as exc:
        print(f"Model preflight failed: {exc}")
        return 1
    print("Chat + JSON mode verified for: " + ", ".join(models))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
