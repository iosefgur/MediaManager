"""Reading people's names in a search query (docs/architecture.md, "People's names in a search").

Pure functions, no database. The caller gives the people whose names may fit (`Entry`) and gets the
recognised names and the rest of the query back.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from dataclasses import dataclass, field

MAX_NAMES = 20
CONNECTING = frozenset({"and", "with", "of", "the", "a", "in", "at", "on",
                        "ו", "עם", "ועם", "גם", "וגם", "של", "את"})
_DROPPED = "'’‘׳\"״“”"
DROP_TABLE = {ord(c): None for c in _DROPPED}
_BREAKS = frozenset(",;&+/|")
_HE_AND = "ו"


@dataclass(frozen=True)
class Token:
    text: str          # the word without apostrophes and quotation marks
    start: int         # its characters in the search key: [start, end)
    end: int
    break_before: bool  # a break character stands between the previous word and this one


@dataclass
class Entry:
    """One person row (a merged person stands for the surviving one: `root`)."""

    person_id: int
    root: int
    name: str
    words: list[str]
    counts: Counter = field(init=False)

    def __post_init__(self) -> None:
        self.counts = Counter(self.words)


@dataclass
class Name:
    text: str
    roots: dict[int, bool]  # surviving person -> the name is that person's whole name


def _is_word_char(c: str) -> bool:
    return unicodedata.category(c)[0] in "LNM"


def tokenize(key: str, *, breaks: bool) -> list[Token]:
    """Words of a search key. Apostrophes and quotation marks are dropped without splitting."""
    tokens: list[Token] = []
    cur: list[str] = []
    start = end = 0
    pending_break = False
    token_break = False

    def flush() -> None:
        nonlocal cur
        if cur:
            tokens.append(Token("".join(cur), start, end, token_break))
            cur = []

    for i, c in enumerate(key):
        if _is_word_char(c):
            if not cur:
                start = i
                token_break = pending_break
                pending_break = False
            cur.append(c)
            end = i + 1
        elif c in _DROPPED:
            continue
        else:
            flush()
            if breaks and c in _BREAKS:
                pending_break = True
    flush()
    return tokens


def name_words(search_key: str) -> list[str]:
    return [t.text for t in tokenize(search_key, breaks=False)]


def _letters(word: str) -> int:
    return sum(1 for c in word if unicodedata.category(c)[0] == "L")


def _variants(word: str) -> list[str]:
    """The word as written, then without a Hebrew `and` prefix when two or more letters follow."""
    out = [word]
    if word.startswith(_HE_AND) and _letters(word[1:]) >= 2:
        out.append(word[1:])
    return out


def lookup_words(tokens: list[Token]) -> set[str]:
    """Words a person's name must contain for the person to be a candidate (never connecting words)."""
    out: set[str] = set()
    for t in tokens:
        out.update(w for w in _variants(t.text) if w not in CONNECTING)
    return out


def recognise(tokens: list[Token], entries: list[Entry]) -> tuple[list[Name], list[bool]]:
    """The names in the query, left to right, and which words they used (the first 20 names)."""
    index: dict[str, set[int]] = {}
    for n, e in enumerate(entries):
        for w in e.counts:
            index.setdefault(w, set()).add(n)
    used = [False] * len(tokens)
    found: list[Name] = []
    seen: list[frozenset[int]] = []
    i = 0
    while i < len(tokens) and len(found) < MAX_NAMES:
        best: tuple[int, list[str], set[int]] | None = None  # (last index, words, entries)
        for first in _variants(tokens[i].text):
            if first in CONNECTING or first not in index:
                continue
            words = [first]
            cand = set(index[first])
            hit = _hit(words, cand, entries)
            j = i
            while True:
                if hit is not None and (best is None or j > best[0]):
                    best = (j, list(words), hit)
                j += 1
                if j >= len(tokens) or tokens[j].break_before or tokens[j].text not in index:
                    break
                words.append(tokens[j].text)
                cand &= index[tokens[j].text]
                if not cand:
                    break
                cand = {n for n in cand if _fits(entries[n], words)}
                if not cand:
                    break
                hit = _hit(words, cand, entries)
            # a tie keeps the word as written (it is tried first and a later one must be longer)
        if best is None:
            i += 1
            continue
        last, words, hit = best
        for k in range(i, last + 1):
            used[k] = True
        roots: dict[int, bool] = {}
        for n in hit:
            e = entries[n]
            roots[e.root] = roots.get(e.root, False) or len(e.words) == len(words)
        ident = frozenset(roots)
        if ident not in seen:
            seen.append(ident)
            found.append(Name(" ".join(words), roots))
        i = last + 1
    return found, used


def _fits(entry: Entry, words: list[str]) -> bool:
    need = Counter(words)
    return all(entry.counts[w] >= c for w, c in need.items())


def _hit(words: list[str], cand: set[int], entries: list[Entry]) -> set[int] | None:
    """The entries the run fits, or None when it may not stand as a name."""
    if words[-1] in CONNECTING or not any(_letters(w) >= 2 for w in words):
        return None
    out = {n for n in cand if _fits(entries[n], words)}
    return out or None


def other_words(key: str, tokens: list[Token], used: list[bool]) -> str:
    """What is left of the key: names and the connecting words next to them removed."""
    gone = list(used)
    for i, u in enumerate(used):
        if not u:
            continue
        k = i - 1  # to the left, until a break or a word that is not a connecting word
        while k >= 0 and not gone[k] and tokens[k].text in CONNECTING and not tokens[k + 1].break_before:
            gone[k] = True
            k -= 1
        k = i + 1
        while k < len(tokens) and not gone[k] and tokens[k].text in CONNECTING and not tokens[k].break_before:
            gone[k] = True
            k += 1
    chars = list(key)
    for t, g in zip(tokens, gone, strict=True):
        if g:
            for c in range(t.start, t.end):
                chars[c] = " "
    pieces = []
    for piece in "".join(chars).split():
        while piece and not _is_word_char(piece[0]):
            piece = piece[1:]
        while piece and not _is_word_char(piece[-1]):
            piece = piece[:-1]
        if piece:
            pieces.append(piece)
    return " ".join(pieces)
