#!/usr/bin/env python3
"""Zero-dependency CJK 2-gram FTS5 tokenizer with CJK<->ASCII boundary splitting."""

from __future__ import annotations

import re
from typing import Iterable

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_CJK_ASCII = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9])")
_ASCII_CJK = re.compile(r"([A-Za-z0-9])([\u4e00-\u9fff])")
_UNSAFE = re.compile(r'[\x00-\x1f"\'*():^~\\]+')
_SPLIT = re.compile(r"[\s,;/|]+")

FTS_TOKENIZER_VERSION = "v2_cjk_bigram"


def separate_cjk_ascii(text: str) -> str:
    return _ASCII_CJK.sub(r"\1 \2", _CJK_ASCII.sub(r"\1 \2", text or ""))


def cjk_bigrams(text: str, max_bigrams: int = 256) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in _CJK_RUN.finditer(text or ""):
        run = m.group(0)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in seen:
                seen.add(bg)
                out.append(bg)
                if len(out) >= max_bigrams:
                    return out
    return out


def expand_cjk_bigrams(text: str, max_bigrams: int = 512) -> str:
    base = separate_cjk_ascii(text).strip()
    if not base:
        return ""
    bgs = cjk_bigrams(base, max_bigrams=max_bigrams)
    return f"{base} {' '.join(bgs)}" if bgs else base


def expand_cjk_query_terms(terms: Iterable[str], max_terms: int = 24) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []

    def add(tok: str) -> None:
        cleaned = _UNSAFE.sub(" ", tok).strip()
        if cleaned and cleaned not in seen and len(out) < max_terms:
            seen.add(cleaned)
            out.append(cleaned)

    raw = [separate_cjk_ascii(t) for t in terms if t and t.strip()]
    for t in raw:
        add(t)
        for p in _SPLIT.split(t):
            add(p)
    for t in raw:
        for bg in cjk_bigrams(t, max_bigrams=max_terms):
            add(bg)
    return out


def build_cjk_fts_match(query: str, extra_terms: Iterable[str] | None = None, max_terms: int = 24) -> str:
    seeds = [query, *(extra_terms or ())]
    terms = expand_cjk_query_terms(seeds, max_terms=max_terms)
    return " OR ".join(f'"{t}"' for t in terms)
