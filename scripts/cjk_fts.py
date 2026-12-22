#!/usr/bin/env python3
"""Zero-dependency CJK 2-gram FTS5 helper for SQLite unicode61 tables.

SQLite's built-in ``unicode61`` tokenizer treats continuous CJK strings as a
single token, causing substring queries in Chinese/Japanese/Korean to miss.
This module expands CJK runs into overlapping 2-grams at index and query time
while preserving ASCII/English/numeric tokens verbatim.
"""

from __future__ import annotations

import re
from typing import Iterable

CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
CJK_TO_ASCII_RE = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9])")
ASCII_TO_CJK_RE = re.compile(r"([A-Za-z0-9])([\u4e00-\u9fff])")
FTS_UNSAFE_RE = re.compile(r'["\'*():^~\\]+')
TOKEN_SPLIT_RE = re.compile(r"[\s,;/|]+")

FTS_TOKENIZER_VERSION = "v2_cjk_bigram"


def cjk_bigrams(text: str, max_bigrams: int = 256) -> list[str]:
    """Return deduplicated overlapping 2-grams for all CJK runs in *text*."""
    seen: set[str] = set()
    out: list[str] = []
    for match in CJK_RUN_RE.finditer(text or ""):
        run = match.group(0)
        for idx in range(len(run) - 1):
            bg = run[idx : idx + 2]
            if bg not in seen:
                seen.add(bg)
                out.append(bg)
                if len(out) >= max_bigrams:
                    return out
    return out


def separate_cjk_ascii(text: str) -> str:
    """Insert spaces at CJK<->ASCII boundaries so mixed tokens like '与Hindsight同步' split cleanly."""
    spaced = CJK_TO_ASCII_RE.sub(r"\1 \2", text or "")
    return ASCII_TO_CJK_RE.sub(r"\1 \2", spaced)


def expand_cjk_bigrams(text: str, max_bigrams: int = 512) -> str:
    """Separate CJK/ASCII boundaries and append space-separated CJK 2-grams for FTS5 indexing."""
    base = separate_cjk_ascii(text).strip()
    if not base:
        return ""
    bigrams = cjk_bigrams(base, max_bigrams=max_bigrams)
    if not bigrams:
        return base
    return f"{base} {' '.join(bigrams)}"


def expand_cjk_query_terms(terms: Iterable[str], max_terms: int = 24) -> list[str]:
    """Expand query terms with CJK 2-grams while keeping original terms first."""
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(token: str) -> None:
        cleaned = FTS_UNSAFE_RE.sub(" ", token).strip()
        if not cleaned or cleaned in seen or len(ordered) >= max_terms:
            return
        seen.add(cleaned)
        ordered.append(cleaned)

    raw_terms = [separate_cjk_ascii(t) for t in terms if t and t.strip()]
    for term in raw_terms:
        _add(term)
        for piece in TOKEN_SPLIT_RE.split(term):
            if piece:
                _add(piece)
    for term in raw_terms:
        for bg in cjk_bigrams(term, max_bigrams=max_terms):
            _add(bg)
    return ordered


def build_cjk_fts_match(query: str, extra_terms: Iterable[str] | None = None, max_terms: int = 24) -> str:
    """Build a safe quoted SQLite FTS5 MATCH expression with CJK 2-gram recall."""
    seeds = [query]
    if extra_terms:
        seeds.extend(extra_terms)
    terms = expand_cjk_query_terms(seeds, max_terms=max_terms)
    if not terms:
        return ""
    return " OR ".join(f'"{t}"' for t in terms)
