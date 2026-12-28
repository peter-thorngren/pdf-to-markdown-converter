"""Text normalisation helpers shared by extraction and quality checks."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

_MD_SYNTAX = re.compile(
    r"(<!--.*?-->)|(!?\[([^\]]*)\]\([^)]*\))|[#*_`>|~]|^\s*[-+]\s|^\s*\d+[.)]\s", re.M | re.S
)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}

REPLACEMENT_CHAR = "�"
CID_PATTERN = re.compile(r"\(cid:\d+\)")


def replace_surrogates(text: str) -> str:
    """Replace lone surrogates, which cannot be encoded as UTF-8, with U+FFFD."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def normalise(text: str) -> str:
    for lig, rep in LIGATURES.items():
        text = text.replace(lig, rep)
    return unicodedata.normalize("NFKC", text)


def strip_markdown(md: str) -> str:
    """Remove Markdown syntax but keep link text and visible words."""

    def _repl(match: re.Match[str]) -> str:
        if match.group(2):
            return f" {match.group(3)} "
        return " "

    return _MD_SYNTAX.sub(_repl, md)


def words(text: str) -> list[str]:
    """Lower-cased word tokens after Unicode normalisation (hyphen joins undone)."""
    text = normalise(text)
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    return [w.lower() for w in _WORD.findall(text)]


def coverage(reference: list[str], candidate: list[str]) -> float:
    """Fraction of reference word occurrences that also occur in the candidate."""
    if not reference:
        return 1.0
    ref = Counter(reference)
    cand = Counter(candidate)
    matched = sum(min(n, cand[w]) for w, n in ref.items())
    return matched / sum(ref.values())


def excerpt(text: str, limit: int = 160) -> str:
    """A single-line, length-limited excerpt safe to embed in Markdown."""
    flat = " ".join(text.split())
    flat = flat.replace("|", "\\|").replace("`", "'")
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip() + "…"
    return flat


def corrupted_char_count(text: str) -> int:
    """Count replacement characters, unresolved CIDs and private-use code points."""
    count = text.count(REPLACEMENT_CHAR) + len(CID_PATTERN.findall(text))
    count += sum(1 for ch in text if unicodedata.category(ch) in {"Co", "Cs"})
    count += sum(1 for ch in text if unicodedata.category(ch) == "Cc" and ch not in "\n\r\t\f")
    return count
