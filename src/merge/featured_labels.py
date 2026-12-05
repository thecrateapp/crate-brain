"""Featured record labels: the labels the catalog publishes as facets.

``featured_labels.toml`` holds one ``[[label]]`` entry per label, identified by
MusicBrainz label IDs chosen by hand. Only entries marked ``reviewed = true`` have
any effect. This module is imported by the service, so it needs only the standard
library.
"""
from __future__ import annotations

import tomllib
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from src.common.names import facet_slug
from src.merge.scenes import key

DEFAULT_PATH = Path(__file__).with_name("featured_labels.toml")
# MusicBrainz's special purpose label.
NO_LABEL_MBID = "157afde4-4bf5-4039-8ad2-5a15acc85176"
FIELDS = {"facet", "mbids", "discogs_ids", "aliases", "tag_match", "takes_genre", "reviewed"}
REQUIRED = {"facet", "mbids", "tag_match", "takes_genre", "reviewed"}
TAG_MATCHES = ("anywhere", "marked")


@dataclass(frozen=True)
class FeaturedLabel:
    facet: str
    mbids: tuple[str, ...]
    # Discogs label IDs beyond those MusicBrainz links to ``mbids``.
    discogs_ids: tuple[int, ...]
    aliases: tuple[str, ...]
    # "anywhere", or "marked": only with a marker such as "records", or as the whole tag.
    tag_match: str
    # The name takes the genre inside it: "sub pop" does not also say "pop".
    takes_genre: bool
    reviewed: bool

    @property
    def slug(self) -> str:
        return facet_slug(self.facet)


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string, got {value!r}")
    return value.strip()


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{what} must be true or false, got {value!r}")
    return value


def _list(value: Any, what: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{what} must be a list, got {value!r}")
    return value


def _mbid(value: Any, label: str) -> str:
    text = _text(value, f"label {label!r} mbid")
    try:
        canonical = str(uuid.UUID(text))
    except ValueError:
        canonical = None
    if canonical != text:
        raise ValueError(f"label {label!r}: {text!r} is not a UUID in canonical form")
    if text == NO_LABEL_MBID:
        raise ValueError(f"label {label!r}: {text} is MusicBrainz's [no label]")
    return text


def _discogs_id(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"label {label!r}: a Discogs ID must be an integer, got {value!r}")
    return value


def _definition(entry: Any) -> FeaturedLabel:
    if not isinstance(entry, dict):
        raise ValueError(f"a [[label]] entry must be a table, got {entry!r}")
    facet = _text(entry.get("facet"), "label facet")
    if unknown := set(entry) - FIELDS:
        raise ValueError(f"label {facet!r}: unknown fields {sorted(unknown)}")
    if missing := REQUIRED - set(entry):
        raise ValueError(f"label {facet!r}: missing fields {sorted(missing)}")
    if not facet_slug(facet):
        raise ValueError(f"label {facet!r}: the facet has no slug")
    mbids = tuple(_mbid(item, facet) for item in _list(entry["mbids"], "mbids"))
    if not mbids:
        raise ValueError(f"label {facet!r}: mbids must not be empty")
    if entry["tag_match"] not in TAG_MATCHES:
        raise ValueError(f"label {facet!r}: tag_match must be one of {TAG_MATCHES}, "
                         f"got {entry['tag_match']!r}")
    return FeaturedLabel(
        facet=facet, mbids=mbids,
        discogs_ids=tuple(_discogs_id(item, facet)
                          for item in _list(entry.get("discogs_ids", []), "discogs_ids")),
        aliases=tuple(_text(item, f"label {facet!r} alias")
                      for item in _list(entry.get("aliases", []), "aliases")),
        tag_match=entry["tag_match"],
        takes_genre=_flag(entry["takes_genre"], f"label {facet!r} takes_genre"),
        reviewed=_flag(entry["reviewed"], f"label {facet!r} reviewed"))


def _claim(owners: dict, value: Any, owner: str, what: str) -> None:
    if (other := owners.get(value)) is not None:
        raise ValueError(f"{what} {value!r} of {owner!r} is already used by {other!r}")
    owners[value] = owner


def _check(labels: Sequence[FeaturedLabel]) -> None:
    """Slugs, IDs and spellings are unique across entries; an entry may repeat its spellings."""
    slugs: dict[str, str] = {}
    mbids: dict[str, str] = {}
    discogs: dict[int, str] = {}
    spellings: dict[str, str] = {}
    for label in labels:
        if (other := slugs.get(label.slug)) is not None:
            raise ValueError(f"label {label.facet!r} has the same slug as {other!r}")
        slugs[label.slug] = label.facet
        for mbid in label.mbids:
            _claim(mbids, mbid, label.facet, "MBID")
        for discogs_id in label.discogs_ids:
            _claim(discogs, discogs_id, label.facet, "Discogs ID")
        for spelling in {key(term) for term in (label.facet, *label.aliases)}:
            _claim(spellings, spelling, label.facet, "spelling")


def load(path: Path = DEFAULT_PATH) -> tuple[FeaturedLabel, ...]:
    """Every entry in the file, reviewed or not, in file order."""
    with path.open("rb") as handle:
        document = tomllib.load(handle)
    if unknown := set(document) - {"label"}:
        raise ValueError(f"{path}: unknown top-level keys {sorted(unknown)}")
    labels = tuple(_definition(entry) for entry in _list(document.get("label", []), "label"))
    _check(labels)
    return labels


def reviewed(labels: Iterable[FeaturedLabel]) -> tuple[FeaturedLabel, ...]:
    """The entries that have effect."""
    return tuple(label for label in labels if label.reviewed)


def as_record(label: FeaturedLabel) -> dict:
    """The entry as JSON-ready values."""
    return {name: list(value) if isinstance(value, tuple) else value
            for name, value in asdict(label).items()}


def from_record(record: dict) -> FeaturedLabel:
    """The entry of a record written by :func:`as_record`; it is not validated again."""
    return FeaturedLabel(**{name: tuple(value) if isinstance(value, list) else value
                            for name, value in record.items()})
