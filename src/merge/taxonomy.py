"""Canonical music vocabulary and tag analysis.

Tags are matched by token n-grams, longest first, against a dictionary built
once, so the cost per tag does not grow with the size of the vocabulary.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Iterable, Sequence

from src.dataset.schema import GenreMatch, GenreTagAnalysis
from src.merge import scenes as scene_dictionary
from src.merge.demonyms import DEMONYMS, LANGUAGE_AFTER, LANGUAGE_BEFORE, NO_COUNTRY, PLACES
from src.merge.labels import LabelIndex, LabelMatch
from src.merge.scenes import SceneDefinition


# Canonical IDs are stable keys for joining and training. Aliases retain common
# spelling variants; ambiguous parent terms are handled separately below.
GENRES: dict[str, tuple[str, ...]] = {
    "alternative_rock": ("alternative rock", "alt rock", "alternative", "alt-rock"),
    "ambient": ("ambient", "dark ambient", "ambient music"),
    "black_metal": ("black metal", "blackmetal"),
    "blues": ("blues", "blues rock"),
    "breakbeat": ("breakbeat", "break beats"),
    "classical": ("classical", "classical music"),
    "country": ("country", "country music"),
    "dance_music": ("dance music", "dance"),
    "death_metal": ("death metal", "deathmetal"),
    "doom_metal": ("doom metal",),
    "downtempo": ("downtempo", "down tempo"),
    "disco": ("disco", "nu-disco", "post-disco"),
    "desert_rock": ("desert rock",),
    "drum_and_bass": ("drum and bass", "drum n bass", "dnb", "d&b"),
    "dub": ("dub", "dub music"),
    "dubstep": ("dubstep",),
    "emo": ("emo", "emo music"),
    "electro": ("electro", "electro music"),
    "electro_industrial": ("electro-industrial", "electro industrial"),
    "electronic": ("electronic", "electronica", "electronic music"),
    "folk": ("folk", "folk music"),
    "funk": ("funk", "funk music"),
    "garage_rock": ("garage rock", "garage punk"),
    "glam_rock": ("glam rock", "glam"),
    "grindcore": ("grindcore", "grind core"),
    "grunge": ("grunge", "seattle grunge"),
    "gothic_rock": ("gothic rock", "goth rock"),
    "groove_metal": ("groove metal",),
    "hard_rock": ("hard rock",),
    "hardcore_punk": ("hardcore punk", "hardcore punk rock", "80s hardcore", "1980s hardcore"),
    "hardcore_techno": ("hardcore techno", "hardcore rave", "gabber"),
    "heavy_metal": ("heavy metal", "heavy-metal", "metal"),
    "hip_hop": ("hip hop", "hip-hop", "rap", "rap music"),
    "house": ("house", "house music", "deep house", "acid house"),
    "idm": ("idm", "intelligent dance music"),
    "indie_pop": ("indie pop", "indie-pop"),
    "indie_rock": ("indie rock", "indie-rock"),
    "industrial": ("industrial", "industrial music", "industrial rock"),
    "jazz": ("jazz", "jazz music"),
    "jungle": ("jungle", "jungle music"),
    "krautrock": ("krautrock", "kraut rock"),
    "mathcore": ("mathcore", "math core"),
    "metalcore": ("metalcore", "metal core"),
    "metallic_hardcore": ("metallic hardcore",),
    "new_age": ("new age",),
    "new_wave": ("new wave", "new-wave"),
    "pop_rock": ("pop rock", "pop-rock"),
    "pop": ("pop", "pop music"),
    "post_hardcore": ("post-hardcore", "post hardcore"),
    "post_punk": ("post-punk", "post punk"),
    "post_rock": ("post-rock", "post rock"),
    "power_pop": ("power pop", "power-pop"),
    "progressive_rock": ("progressive rock", "prog rock", "prog-rock"),
    "punk_rock": ("punk rock", "punk-rock"),
    "psychedelic_rock": ("psychedelic rock", "psych rock"),
    "reggae": ("reggae", "roots reggae"),
    "rhythm_and_blues": ("rhythm and blues", "r&b", "rnb"),
    "rock": ("rock", "rock music"),
    "ska": ("ska", "ska music"),
    "screamo": ("screamo",),
    "shoegaze": ("shoegaze", "shoe gaze"),
    "sludge_metal": ("sludge metal",),
    "soft_rock": ("soft rock",),
    "soul": ("soul", "soul music"),
    "soundtrack": ("soundtrack", "film score", "score"),
    "stoner_rock": ("stoner rock",),
    "synth_pop": ("synth-pop", "synthpop", "synth pop"),
    "techno": ("techno", "techno music"),
    "technical_death_metal": ("technical death metal", "tech death"),
    "thrash_metal": ("thrash metal", "thrash"),
    "trance": ("trance", "trance music"),
    "trip_hop": ("trip hop", "trip-hop"),
    "britpop": ("britpop", "brit pop"),
}
PARENTS: dict[str, tuple[str, ...]] = {
    "alternative_rock": ("rock",), "black_metal": ("heavy_metal",),
    "death_metal": ("heavy_metal",), "doom_metal": ("heavy_metal",),
    "electro_industrial": ("industrial", "electronic"), "garage_rock": ("rock",),
    "glam_rock": ("rock",), "gothic_rock": ("post_punk",),
    "hardcore_punk": ("punk_rock",), "hardcore_techno": ("techno",),
    "grindcore": ("heavy_metal",), "groove_metal": ("heavy_metal",),
    "hard_rock": ("rock",), "mathcore": ("metalcore",),
    "indie_rock": ("rock",), "metalcore": ("heavy_metal", "punk_rock"),
    "post_hardcore": ("hardcore_punk",), "post_punk": ("punk_rock",),
    "post_rock": ("rock",), "power_pop": ("pop", "rock"),
    "progressive_rock": ("rock",), "punk_rock": ("rock",),
    "screamo": ("post_hardcore",), "shoegaze": ("alternative_rock",),
    "sludge_metal": ("heavy_metal",), "soft_rock": ("rock",),
    "stoner_rock": ("rock",), "technical_death_metal": ("death_metal",),
    "thrash_metal": ("heavy_metal",), "synth_pop": ("pop", "electronic"),
    "trip_hop": ("hip_hop", "electronic"),
}

SCENES = ("madchester", "detroit techno", "seattle grunge", "east bay punk",
          "bristol trip hop", "motown", "riot grrrl", "new york punk", "c86")
MOODS = {
    "aggressive": ("aggressive", "angry", "abrasive"),
    "atmospheric": ("atmospheric", "ethereal"),
    "dark": ("dark", "gloomy"),
    "energetic": ("energetic", "high energy", "energetic music", "party"),
    "upbeat": ("happy", "cheerful", "upbeat"),
    "hypnotic": ("hypnotic",),
    "melancholic": ("melancholic", "melancholy", "sad"),
    "relaxed": ("relaxed", "chill", "calm"),
    "romantic": ("romantic",),
}
TRAITS = ("acoustic", "breakbeat", "distorted", "female vocals", "instrumental",
          "lo-fi", "minimalist", "orchestral", "psychedelic", "heavy", "male vocals")
DECADES = re.compile(r"\b(?:(19|20)?([0-9]{2})\s*['’]?s)\b")
SPELLED_DECADES = {"veinte": 20, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60,
                   "setenta": 70, "ochenta": 80, "noventa": 90}
# Matched on normalised text. A bare "los 40" is a radio station, so a preposition is needed.
SPANISH_DECADES = re.compile(
    rf"\b(?:anos|de los|en los) (?:(19|20)?([0-9]0)|({'|'.join(SPELLED_DECADES)}))\b")


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[\w]+", plain, flags=re.UNICODE))


def _contains(text: str, phrase: str) -> bool:
    needle = re.escape(normalize_text(phrase))
    return bool(re.search(rf"(?<!\w){needle}(?!\w)", text))


def _decade(century: str, value: int) -> str:
    base = int(century) * 100 if century else 1900 if value >= 30 else 2000
    return f"{(base + value) // 10 * 10}s"


def _decades(raw: str) -> list[str]:
    """Decades a tag states, written as ``80s`` or in Spanish (``años 80``)."""
    result = [_decade(century, int(short)) for century, short in DECADES.findall(raw.casefold())]
    result += [_decade(century, int(short) if short else SPELLED_DECADES[word])
               for century, short, word in SPANISH_DECADES.findall(normalize_text(raw))]
    return list(dict.fromkeys(result))


def _scene_decades(scene: SceneDefinition) -> list[str]:
    """Every decade the scene's years touch; one without an end reaches today."""
    last = date.today().year if scene.last_year is None else scene.last_year
    return [f"{decade}s" for decade in range(scene.first_year // 10 * 10, last // 10 * 10 + 1, 10)]


# Words whose genre depends on context: curated vocabularies must not claim them.
AMBIGUOUS = ("hardcore",)
# Discogs styles and tags that describe a recording rather than a musical genre.
NON_GENRES = (
    "audiobook", "ballad", "comedy", "contemporary", "dialogue", "education", "educational",
    "interview", "modern", "monolog", "non music", "promotional", "public broadcast",
    "radioplay", "special effects", "speech", "story", "technical", "therapy", "vocal",
)
DISCOGS_GENRES: dict[str, tuple[str, ...]] = {
    "Blues": ("blues",), "Classical": ("classical",), "Electronic": ("electronic",),
    "Funk / Soul": ("funk", "soul"), "Hip Hop": ("hip hop",), "Jazz": ("jazz",),
    "Latin": ("latin",), "Pop": ("pop",), "Reggae": ("reggae",), "Rock": ("rock",),
}


def _tokens(value: str) -> tuple[str, ...]:
    """Matching key of a term: ``rock & roll``, ``rock n roll`` and ``rock and roll`` agree."""
    words = normalize_text(value.replace("&", " and ")).split()
    return tuple("and" if word == "n" else word for word in words)


class Taxonomy:
    def __init__(self, extra_genres: Iterable[str] = (),
                 scenes: Sequence[SceneDefinition] | None = None,
                 labels: Iterable[tuple[str, int]] = ()) -> None:
        """``scenes`` defaults to the shipped dictionary; only reviewed entries are used.

        ``labels`` are the ``(name, artists)`` record labels a tag may name.
        """
        definitions = scene_dictionary.load() if scenes is None else tuple(scenes)
        self.scene_definitions = tuple(scene for scene in definitions if scene.reviewed)
        self._scenes_by_country = scene_dictionary.by_country(self.scene_definitions)
        self._genres: dict[tuple[str, ...], str] = {}
        for canonical_id, aliases in GENRES.items():
            for alias in (canonical_id.replace("_", " "), *aliases):
                self._genres.setdefault(_tokens(alias), canonical_id)
        self._scenes = {_tokens(scene): scene for scene in SCENES}
        self._moods = {_tokens(term): mood for mood, terms in MOODS.items() for term in terms}
        self._traits = {_tokens(trait): trait for trait in TRAITS}
        # A phrase mapped to None claims its words and names no country.
        self._origins: dict[tuple[str, ...], str | None] = {
            _tokens(term): country for table in (DEMONYMS, PLACES)
            for country, terms in table.items() for term in terms}
        self._origins.update({_tokens(phrase): None for phrase in NO_COUNTRY})
        self._places = {_tokens(term) for terms in PLACES.values() for term in terms}
        self._names: dict[str, str] = {key: key.replace("_", " ") for key in GENRES}
        reserved = {*self._scenes, *self._moods, *self._traits,
                    *map(_tokens, (*AMBIGUOUS, *NON_GENRES))}
        for genre in extra_genres:
            key = _tokens(genre)
            if not key or key in reserved or all(token.isdigit() for token in key):
                continue
            canonical_id = self._genres.setdefault(key, "_".join(key))
            # The first spelling given wins and is kept for display.
            self._names.setdefault(canonical_id, " ".join(genre.casefold().split()))
        # A reviewed name or alias names its scene in tags and P135 only when it is not
        # already a genre, mood or trait: those keep their meaning, and such a scene
        # comes only from the place, era and sound rule. It may replace a built-in name.
        taken = {*self._genres, *self._moods, *self._traits}
        self._scenes.update({key: scene.name for scene in self.scene_definitions
                             for term in (scene.name, *scene.aliases)
                             if (key := _tokens(term)) and key not in taken})
        self._longest = max(map(len, (*self._genres, *reserved, *self._scenes, *self._origins)))
        # Scenes are not reserved: ``motown`` names both the scene and the label.
        self._labels = LabelIndex(labels, _tokens, {
            *self._genres, *self._moods, *self._traits, *self._origins,
            *map(_tokens, (*AMBIGUOUS, *NON_GENRES))})
        self._cache: dict[tuple[str, tuple[str, ...]], GenreTagAnalysis] = {}

    def analyze(self, raw_tag: str, context: Sequence[str] = ()) -> GenreTagAnalysis:
        """Split a tag into era, origin country, genre, label, scene, mood and sonic facets.

        ``context`` resolves ambiguous shorthand such as ``hardcore`` from the
        neighbouring tags.
        """
        raw = raw_tag.strip()
        tokens = _tokens(raw)
        key = (raw, tuple(context) if "hardcore" in tokens else ())
        cached = self._cache.get(key)
        if cached is None:
            cached = self._cache[key] = self._analyze(raw, tokens, key[1])
        return cached

    def scenes_in(self, country: str | None) -> tuple[SceneDefinition, ...]:
        """Reviewed scene definitions with a place in ``country``."""
        return self._scenes_by_country.get(scene_dictionary.key(country), ()) if country else ()

    def is_genre_term(self, label: str) -> bool:
        """Whether the whole label, optionally followed by ``music``, names a genre."""
        tokens = _tokens(label)
        return tokens in self._genres or (tokens[-1:] == ("music",) and tokens[:-1] in self._genres)

    def discogs_genre(self, value: str) -> list[str]:
        """Map one of the broad Discogs genres to canonical genre names."""
        return list(DISCOGS_GENRES.get(value, ()))

    def _analyze(self, raw: str, tokens: tuple[str, ...],
                 context_tags: tuple[str, ...]) -> GenreTagAnalysis:
        text = " ".join(tokens)
        grams = [(start, size, tokens[start:start + size])
                 for size in range(min(len(tokens), self._longest), 0, -1)
                 for start in range(len(tokens) - size + 1)]
        labels = [label for label in self._labels.match(tokens)
                  if label.takes_genre or not self._cuts_genre(grams, label)]
        found: dict[str, GenreMatch] = {}
        # A label that takes the genre in its name claims its words before genres do.
        occupied = {index for label in labels if label.takes_genre for index in label.span}
        for start, size, gram in grams:
            canonical_id = self._genres.get(gram)
            span = range(start, start + size)
            if canonical_id is None or occupied.intersection(span):
                continue
            occupied.update(span)
            exact = size == len(tokens)
            found.setdefault(canonical_id, GenreMatch(
                canonical_id=canonical_id, name=self._names[canonical_id],
                confidence=0.99 if exact else 0.94, status="exact" if exact else "alias"))
        matches = list(found.values())
        years = _decades(raw)
        # Words of a label say nothing else, unless a genre is part of its name.
        claimed = {index for label in labels
                   if label.takes_genre or not self._holds_genre(tokens, label)
                   for index in label.span}
        if not matches and any(token == "hardcore" and index not in claimed
                               for index, token in enumerate(tokens)):
            matches = _resolve_hardcore(text, context_tags, bool(years))

        present = {gram for _, _, gram in grams}
        # "heavy metal" names a genre; it does not also assert a "heavy" trait.
        free = {gram for start, size, gram in grams
                if not (occupied | claimed).intersection(range(start, start + size))}
        scenes = list(dict.fromkeys(name for key, name in self._scenes.items() if key in present))
        moods = list(dict.fromkeys(name for key, name in self._moods.items() if key in free))
        traits = [name for key, name in self._traits.items() if key in free]
        # A reviewed scene also says where and when; a decade stated in the tag wins.
        named = [scene for scene in self.scene_definitions if scene.name in scenes]
        countries = list(dict.fromkeys(
            [*self._countries(tokens, grams, claimed),
             *(place.country for scene in named for place in scene.places)]))
        years = years or sorted({decade for scene in named for decade in _scene_decades(scene)})
        names = list(dict.fromkeys(name for label in labels for name in label.names))
        ambiguous = any(match.confidence <= 0.5 for match in matches)
        populated = bool(matches or years or countries or names or scenes or moods or traits)
        status = "unmapped" if not populated else "ambiguous" if ambiguous else "mapped"
        if status == "mapped" and not matches:
            status = "partial"
        return GenreTagAnalysis(raw_tag=raw or "?", genres=matches, eras=years,
                                origin_countries=countries, labels=names, scenes=scenes,
                                moods=moods, sonic_traits=traits, status=status)

    def _cuts_genre(self, grams: list[tuple[int, int, tuple[str, ...]]],
                    label: LabelMatch) -> bool:
        """Whether the label takes only part of a genre's name, as ``hop records`` does."""
        return any(gram in self._genres
                   and 0 < len(set(label.span) & set(range(start, start + size))) < size
                   for start, size, gram in grams)

    def _holds_genre(self, tokens: tuple[str, ...], label: LabelMatch) -> bool:
        """Whether a genre fits entirely inside the label's words."""
        return any(tokens[start:stop] in self._genres
                   for start in label.span
                   for stop in range(start + 1, label.span.stop + 1))

    def _countries(self, tokens: tuple[str, ...],
                   grams: list[tuple[int, int, tuple[str, ...]]],
                   claimed: set[int]) -> list[str]:
        """Countries named by the tag's unclaimed words, in tag order; a genre may share them."""
        occupied = set(claimed)
        found: list[tuple[int, str]] = []
        for start, size, gram in grams:
            span = range(start, start + size)
            if gram not in self._origins or occupied.intersection(span):
                continue
            occupied.update(span)
            country = self._origins[gram]
            names_language = gram not in self._places and (
                set(tokens[max(start - 1, 0):start]) & LANGUAGE_BEFORE
                or set(tokens[span.stop:span.stop + 1]) & LANGUAGE_AFTER)
            if country is not None and not names_language:
                found.append((start, country))
        return list(dict.fromkeys(country for _, country in sorted(found)))


def _resolve_hardcore(text: str, context_tags: tuple[str, ...], dated: bool) -> list[GenreMatch]:
    context = " ".join(normalize_text(tag) for tag in context_tags)
    normalized = f"{text} {context}".strip()
    electronic = any(_contains(normalized, term) for term in ("techno", "rave", "gabber", "electronic"))
    punk = any(_contains(normalized, term) for term in ("punk", "oi", "anarcho")) or dated

    def guess(canonical_id: str, confidence: float) -> GenreMatch:
        return GenreMatch(canonical_id=canonical_id, name=canonical_id.replace("_", " "),
                          confidence=confidence, status="inferred")

    if electronic:
        return [guess("hardcore_techno", 0.86)]
    if punk or not context:
        return [guess("hardcore_punk", 0.86 if punk else 0.74)]
    return [guess("hardcore_punk", 0.5), guess("hardcore_techno", 0.5)]
