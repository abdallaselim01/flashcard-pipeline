#!/usr/bin/env python3
"""
Diagnostic: prints which Gemini models this account can actually call right
now (being listed in the catalog and actually having quota are two
different things -- see extractor.py's history for why this matters).

Usage: python scripts/list_models.py
"""
from flashcards.config import load_env
load_env()

import os
from google import genai

CANDIDATES = [
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    # retired names Google routes to a successor (3.7 -> 3.8, 3.5 -> 3.6): see DEPRECATED_ALIASES in models.py
    "gemini-3.1-pro-preview",
    "gemini-3-pro-preview",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
]


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("GEMINI_API_KEY not set in .env")
        return

    client = genai.Client(api_key=api_key)
    print("Testing candidate models against this account...\n")
    working = []
    for model in CANDIDATES:
        try:
            client.models.generate_content(model=model, contents="say OK")
            print(f"  OK   {model}")
            working.append(model)
        except Exception as e:
            reason = str(e).split("{'error'")[0].strip() or str(e)[:80]
            print(f"  FAIL {model}: {reason}")

    print("\nWorking models (order below is not necessarily strongest-first):")
    print(",".join(working))


if __name__ == "__main__":
    main()
