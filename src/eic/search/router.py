"""Input understanding (requirements 5.2): pick the intent and the signals to run."""

from __future__ import annotations

import re
from dataclasses import dataclass

INTENTS = ("locate", "inspect", "debug", "impact", "search", "prepare")

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:(?:\.|::)[A-Za-z_][A-Za-z0-9_]*)*(?:\(\))?$")
_PATHLIKE = re.compile(r"^[\w./\-]+\.[A-Za-z0-9]{1,8}$")
_STACK = re.compile(
    r"(\bat [\w.<>`]+\s*\(|\(at [^)]+:\d+\)|Traceback|Stack Begin|^\s+at\s|\w+\.\w+:\d+)", re.M
)
_ERROR_TYPE = re.compile(r"\b[A-Z]\w*(?:Exception|Error)\b")
_DEBUG_WORDS = (
    "exception",
    "error",
    "errors",
    "crash",
    "bug",
    "null",
    "nullreference",
    "fails",
    "failed",
    "broken",
    "warning",
    "エラー",
    "例外",
    "落ちる",
    "クラッシュ",
    "不具合",
    "バグ",
    "動かない",
    "失敗",
    "警告",
)
_IMPACT_WORDS = (
    "impact",
    "affect",
    "affects",
    "affected",
    "who uses",
    "used by",
    "depends on",
    "影響",
    "変更したら",
    "変えたら",
    "消したら",
    "削除したら",
    "参照元",
    "使っている",
    "依存",
)
_PREPARE_WORDS = (
    "prepare",
    "before changing",
    "before adding",
    "want to add",
    "how to add",
    "変更前",
    "追加したい",
    "追加する前",
    "変更したい",
    "制約",
    "手を入れる",
)

# Signals per intent: (always, conditional). E exact, L lexical, D semantic, G graph, H history.
PLAN: dict[str, tuple[str, str]] = {
    "locate": ("E", "GL"),
    "inspect": ("E", "G"),
    "debug": ("LE", "GDH"),
    "impact": ("EG", "DH"),
    "search": ("LD", "GE"),
    "prepare": ("EG", "LH"),
}


@dataclass
class Route:
    """The routing decision."""

    intent: str
    reason: str
    always: str
    conditional: str


def _has(text: str, words: tuple[str, ...]) -> str | None:
    low = text.lower()
    for w in words:
        if w.isascii():
            if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low):
                return w
        elif w in text:
            return w
    return None


def classify(text: str) -> tuple[str, str]:
    """Heuristic intent and the reason for it."""
    t = text.strip()
    if "://" in t and " " not in t:
        return "inspect", "uri"
    if _STACK.search(text):
        return "debug", "stack trace"
    m = _ERROR_TYPE.search(t)
    if m:
        return "debug", f"error type '{m.group(0)}'"
    w = _has(t, _DEBUG_WORDS)
    if w:
        return "debug", f"word '{w}'"
    w = _has(t, _IMPACT_WORDS)
    if w:
        return "impact", f"word '{w}'"
    w = _has(t, _PREPARE_WORDS)
    if w:
        return "prepare", f"word '{w}'"
    if _IDENT.match(t) or _PATHLIKE.match(t):
        return "locate", "single identifier"
    return "search", "natural language"


def route(text: str, intent: str | None = None) -> Route:
    """``--intent`` wins; otherwise classify the text."""
    if intent:
        if intent not in INTENTS:
            raise ValueError(f"unknown intent {intent!r} (choose from {', '.join(INTENTS)})")
        chosen, reason = intent, "--intent"
    else:
        chosen, reason = classify(text)
    always, cond = PLAN[chosen]
    return Route(chosen, reason, always, cond)


def is_single_identifier(text: str) -> bool:
    """True for one identifier, qualname, path or URI (exact-match queries)."""
    t = text.strip()
    return bool(_IDENT.match(t) or _PATHLIKE.match(t) or ("://" in t and " " not in t))
