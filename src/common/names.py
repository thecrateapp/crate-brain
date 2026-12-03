"""Artist name normalisation shared by the catalog builder and the service."""
from __future__ import annotations

import unicodedata


def normalize_name(value: str) -> str:
    """Case and separator insensitive form of an artist name.

    Accents are folded only on Latin letters: elsewhere a combining mark changes
    the letter (Japanese dakuten, Indic vowel signs). Names made only of
    punctuation keep it, so ``!!!`` and ``†††`` stay distinct.
    """
    kept: list[str] = []
    latin_base = False
    for char in unicodedata.normalize("NFKD", value.casefold()):
        if unicodedata.combining(char):
            if not latin_base:
                kept.append(char)
            continue
        latin_base = unicodedata.name(char, "").startswith("LATIN")
        kept.append(char)
    composed = unicodedata.normalize("NFC", "".join(kept))
    spaced = "".join(
        char if char.isalnum() or char == "_" or unicodedata.category(char).startswith("M") else " "
        for char in composed)
    return " ".join(spaced.split()) or value.strip().casefold()
