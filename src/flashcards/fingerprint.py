"""A fingerprint of everything that decides what the AI is asked and how.

The long string constants in the source -- the prompts, wherever they live -- plus the API settings. It is stored with each
extraction snapshot (extraction_snapshot.py), so a snapshot made under other prompts or settings is recognised as old instead of
being compared against as if it were current. Docstrings are left out: editing one changes no request.
"""
from __future__ import annotations

import ast
import hashlib
from functools import lru_cache
from pathlib import Path

_SRC = Path(__file__).resolve().parent
_MIN_LENGTH = 400


def _docstring_ids(tree: ast.AST) -> set[int]:
    scopes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, scopes) and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}


@lru_cache(maxsize=1)
def prompt_fingerprint() -> str:
    from .gateway import settings_signature
    texts = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        skip = _docstring_ids(tree)
        texts += [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and len(n.value) >= _MIN_LENGTH and id(n) not in skip]
    return hashlib.sha256("\n".join(sorted(texts) + [settings_signature()]).encode("utf-8")).hexdigest()[:12]