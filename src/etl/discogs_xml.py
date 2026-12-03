"""Bounded-memory iteration over the records of a gzipped Discogs XML dump."""
from __future__ import annotations

import gzip
from pathlib import Path
from typing import Iterator

from lxml import etree

MAX_ID = 2**63 - 1


def parse_id(text: str | None) -> int | None:
    """Return a Discogs identifier that fits an int64 column, else ``None``.

    Discogs writes 0 where there is none, such as the master of a release.
    """
    digits = (text or "").strip()
    # isdigit() alone accepts characters int() rejects; the length bound keeps int() safe.
    if not (digits.isascii() and digits.isdigit()) or len(digits) > len(str(MAX_ID)):
        return None
    value = int(digits)
    return value if 0 < value <= MAX_ID else None


def iter_xml_records(path: Path, tag: str, root_tag: str,
                     start_after: int = 0) -> Iterator[tuple[int, etree._Element]]:
    """Yield ``(ordinal, element)`` for each ``tag`` that is a direct child of the root.

    The element is only valid until the next iteration: it and its previous
    siblings are released so the tree never grows with the dump.
    """
    ordinal = 0
    with gzip.open(path, "rb") as source:
        context = etree.iterparse(source, events=("end",), tag=tag, huge_tree=True,
                                  resolve_entities=False, no_network=True)
        for _, element in context:
            parent = element.getparent()
            if parent is None or parent.tag != root_tag or parent.getparent() is not None:
                continue  # nested element: it belongs to the record that contains it
            ordinal += 1
            if ordinal > start_after:
                yield ordinal, element
            element.clear()
            while element.getprevious() is not None:
                del parent[0]


def latest_dump(pattern: str, directory: Path = Path("data")) -> Path:
    """Return the newest dated dump matching ``pattern``."""
    matches = sorted(directory.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"No dump matches {directory / pattern}")
    return matches[-1]
