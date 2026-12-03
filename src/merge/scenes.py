"""Music scenes: a place, an era and a sound, from a reviewed dictionary.

``scenes.toml`` holds one ``[[scene]]`` entry per scene. Only entries marked
``reviewed = true`` are ever used: to recognise tags and Wikidata P135 labels by
name or alias (unless the term is already a genre, mood or trait), and to give a
scene to a group whose origin, genres, active decades and debut year all match
(facet source ``scene_rule``). Subcultures and ideologies are not scenes.
"""
from __future__ import annotations

import re
import tomllib
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

DEFAULT_PATH = Path(__file__).with_name("scenes.toml")
DECADE = re.compile(r"(\d{4})s")
FIELDS = {"name", "aliases", "places", "genres", "first_year", "last_year", "reviewed"}
REQUIRED = {"name", "places", "genres", "first_year", "reviewed"}
PLACE_FIELDS = {"country", "city"}


@dataclass(frozen=True)
class Place:
    """A country, and optionally one city in it, spelled as the catalog publishes them."""
    country: str
    city: str | None = None


@dataclass(frozen=True)
class SceneDefinition:
    name: str
    aliases: tuple[str, ...]
    places: tuple[Place, ...]
    # Genre names as the taxonomy publishes them.
    genres: tuple[str, ...]
    first_year: int
    last_year: int | None
    reviewed: bool


@lru_cache(maxsize=65536)
def key(value: str) -> str:
    """Comparison key: case, accents, punctuation and spacing do not matter, spelling does.

    It follows the taxonomy's term matching (``&``, ``and`` and ``n`` agree), so a
    scene term and a genre that the taxonomy would confuse also share a key here.
    """
    decomposed = unicodedata.normalize("NFKD", value.replace("&", " and ").casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join("and" if word == "n" else word for word in re.findall(r"\w+", plain))


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string, got {value!r}")
    return value.strip()


def _year(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer year, got {value!r}")
    return value


def _texts(value: Any, what: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{what} must be a list, got {value!r}")
    return tuple(_text(item, what) for item in value)


def _place(value: Any, scene: str) -> Place:
    if not isinstance(value, dict) or set(value) - PLACE_FIELDS or "country" not in value:
        raise ValueError(f"scene {scene!r}: a place needs a country and an optional city, "
                         f"got {value!r}")
    city = value.get("city")
    return Place(_text(value["country"], f"scene {scene!r} country"),
                 None if city is None else _text(city, f"scene {scene!r} city"))


def _definition(entry: Any) -> SceneDefinition:
    if not isinstance(entry, dict):
        raise ValueError(f"a [[scene]] entry must be a table, got {entry!r}")
    name = _text(entry.get("name"), "scene name")
    if unknown := set(entry) - FIELDS:
        raise ValueError(f"scene {name!r}: unknown fields {sorted(unknown)}")
    if missing := REQUIRED - set(entry):
        raise ValueError(f"scene {name!r}: missing fields {sorted(missing)}")
    places = entry["places"]
    if not isinstance(places, list) or not places:
        raise ValueError(f"scene {name!r}: places must be a non-empty list")
    genres = _texts(entry["genres"], f"scene {name!r} genres")
    if not genres:
        raise ValueError(f"scene {name!r}: genres must not be empty")
    first = _year(entry["first_year"], f"scene {name!r} first_year")
    last = entry.get("last_year")
    if last is not None and _year(last, f"scene {name!r} last_year") < first:
        raise ValueError(f"scene {name!r}: last_year {last} is before first_year {first}")
    if not isinstance(entry["reviewed"], bool):
        raise ValueError(f"scene {name!r}: reviewed must be true or false")
    return SceneDefinition(name=name, aliases=_texts(entry.get("aliases", []), "aliases"),
                           places=tuple(_place(place, name) for place in places), genres=genres,
                           first_year=first, last_year=last, reviewed=entry["reviewed"])


def _check(definitions: Sequence[SceneDefinition]) -> None:
    """Names and aliases are unique across the dictionary.

    A genre may be the scene's own name: a reviewed term that is a genre keeps
    being a genre (see ``Taxonomy``), so the rule can still rely on it.
    """
    owners: dict[str, str] = {}
    for definition in definitions:
        for term in (definition.name, *definition.aliases):
            if (owner := owners.get(key(term))) is not None:
                raise ValueError(f"scene term {term!r} of {definition.name!r} is already used "
                                 f"by {owner!r}")
            owners[key(term)] = definition.name


def load(path: Path = DEFAULT_PATH) -> tuple[SceneDefinition, ...]:
    """Every definition in the file, reviewed or not, in file order."""
    with path.open("rb") as handle:
        document = tomllib.load(handle)
    if unknown := set(document) - {"scene"}:
        raise ValueError(f"{path}: unknown top-level keys {sorted(unknown)}")
    entries = document.get("scene", [])
    if not isinstance(entries, list):
        raise ValueError(f"{path}: scene must be an array of tables")
    definitions = tuple(_definition(entry) for entry in entries)
    _check(definitions)
    return definitions


def _decade_starts(decades: Iterable[str]) -> list[int]:
    return [int(match.group(1)) for decade in decades if (match := DECADE.fullmatch(decade))]


def applies(definition: SceneDefinition, *, city: str | None, country: str | None,
            genres: Sequence[str], decades: Sequence[str], debut: int | None = None) -> bool:
    """Whether place, sound and era all match, whether or not the definition is reviewed.

    The place matches when the country is the same and, if the place names a city,
    the city too; the sound when the artist has one of the scene's genres; the era
    when an active decade overlaps ``first_year``-``last_year`` and, if the debut
    year is known, the artist debuted no later than ``last_year``.
    """
    if debut is not None and definition.last_year is not None and debut > definition.last_year:
        return False
    if not country:
        return False
    country_key, city_key = key(country), key(city) if city else None
    if not any(key(place.country) == country_key
               and (place.city is None or key(place.city) == city_key)
               for place in definition.places):
        return False
    wanted = {key(genre) for genre in definition.genres}
    if not any(key(genre) in wanted for genre in genres):
        return False
    last = definition.last_year
    return any(start + 9 >= definition.first_year and (last is None or start <= last)
               for start in _decade_starts(decades))


def matching(definitions: Iterable[SceneDefinition], *, city: str | None, country: str | None,
             genres: Sequence[str], decades: Sequence[str],
             debut: int | None = None) -> list[str]:
    """Names of the reviewed definitions that apply, in definition order."""
    if not (country and genres and decades):
        return []
    return [definition.name for definition in definitions if definition.reviewed and applies(
        definition, city=city, country=country, genres=genres, decades=decades, debut=debut)]


def by_country(definitions: Iterable[SceneDefinition]) -> dict[str, tuple[SceneDefinition, ...]]:
    """Definitions indexed by the comparison key of each country they name."""
    index: dict[str, list[SceneDefinition]] = {}
    for definition in definitions:
        for country in dict.fromkeys(key(place.country) for place in definition.places):
            index.setdefault(country, []).append(definition)
    return {country: tuple(found) for country, found in index.items()}
