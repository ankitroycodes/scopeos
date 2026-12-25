"""Preflight check for the configured OpenAI-compatible LLM endpoint.

Usage (from the project root, with the backend venv active):
    python scripts/check_llm.py
    python scripts/check_llm.py --json

Works for all three connection modes: direct cloud API, local runtime, or a
Cloudflare-tunneled cloud endpoint. Exits non-zero when unreachable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import get_settings  # noqa: E402
from backend.llm_client import LLMClient  # noqa: E402


async def _run(probe_json: bool, as_json: bool) -> int:
    settings = get_settings()
    llm = LLMClient(settings)
    try:
        status = await llm.status(probe_json=probe_json)
    finally:
        await llm.aclose()

    if as_json:
        print(json.dumps(status.model_dump(), indent=2))
    else:
        print(f"Base URL : {status.base_url}")
        print(f"Model    : {status.model}")
        print(f"Reachable: {'yes' if status.reachable else 'no'}" + (f" ({status.latency_ms} ms)" if status.latency_ms is not None else ""))
        if probe_json and status.json_mode is not None:
            print(f"JSON mode: {'ok' if status.json_mode else 'not working (prompt-enforced JSON fallback will be used)'}")
        if status.error:
            print(f"Error    : {status.error}")
    if status.reachable:
        if not as_json:
            print("\nOK — the endpoint responds. Run a scan with: python -m backend.cli --skills Python")
        return 0
    if not as_json:
        print("\nFAILED — check LLM_BASE_URL / LLM_API_KEY / LLM_MODEL and that the server/tunnel is up.", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Check that ScopeOS can reach the configured LLM endpoint.")
    parser.add_argument("--json", action="store_true", help="Print raw JSON status.")
    parser.add_argument("--no-probe", action="store_true", help="Skip the JSON-mode probe call.")
    args = parser.parse_args()
    return asyncio.run(_run(probe_json=not args.no_probe, as_json=args.json))


if __name__ == "__main__":
    raise SystemExit(main())
