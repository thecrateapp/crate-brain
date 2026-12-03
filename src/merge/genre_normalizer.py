"""Deterministic, explainable normalization of noisy music tags."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from src.dataset.schema import GenreMatch, GenreTagAnalysis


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


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[\w]+", plain, flags=re.UNICODE))


def _contains(text: str, phrase: str) -> bool:
    needle = re.escape(normalize_text(phrase))
    return bool(re.search(rf"(?<!\w){needle}(?!\w)", text))


def _decades(raw: str) -> list[str]:
    result = []
    for century, short in DECADES.findall(raw.casefold()):
        value = int(short)
        if century:
            year = int(century + short)
        else:
            year = 1900 + value if value >= 30 else 2000 + value
        decade = year // 10 * 10
        result.append(f"{decade}s")
    return list(dict.fromkeys(result))


def analyze_tag(raw_tag: str, context_tags: list[str] | tuple[str, ...] = ()) -> GenreTagAnalysis:
    return _analyze_tag_cached(raw_tag.strip(), tuple(context_tags))


@lru_cache(maxsize=50000)
def _analyze_tag_cached(raw_tag: str, context_tags: tuple[str, ...]) -> GenreTagAnalysis:
    """Split temporal/cultural/sonic facets and map genre terms with confidence.

    ``context_tags`` resolves ambiguous shorthand such as ``hardcore`` when
    neighboring tags identify the electronic or punk context.
    """
    raw = raw_tag
    text = normalize_text(raw)
    context = " ".join(normalize_text(tag) for tag in context_tags)
    normalized = f"{text} {context}".strip()
    years = _decades(raw)

    found: list[GenreMatch] = []
    occupied: list[tuple[int, int]] = []
    aliases = sorted(((alias, key) for key, names in GENRES.items() for alias in names),
                     key=lambda item: (-len(normalize_text(item[0])), normalize_text(item[0])))
    for alias, canonical_id in aliases:
        phrase = normalize_text(alias)
        match = re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text)
        if not match or any(match.start() < end and start < match.end() for start, end in occupied):
            continue
        occupied.append(match.span())
        found.append(GenreMatch(canonical_id=canonical_id,
                                name=canonical_id.replace("_", " "),
                                confidence=0.99 if text == phrase else 0.94,
                                status="exact" if text == phrase else "alias"))

    if not found and _contains(text, "hardcore"):
        electronic_context = any(_contains(normalized, term) for term in ("techno", "rave", "gabber", "electronic"))
        punk_context = any(_contains(normalized, term) for term in ("punk", "oi", "anarcho")) or bool(years)
        if electronic_context:
            found.append(GenreMatch(canonical_id="hardcore_techno", name="hardcore techno",
                                    confidence=0.86, status="inferred"))
        elif punk_context or not context:
            found.append(GenreMatch(canonical_id="hardcore_punk", name="hardcore punk",
                                    confidence=0.74 if not punk_context else 0.86,
                                    status="inferred"))
        else:
            found.extend((GenreMatch(canonical_id="hardcore_punk", name="hardcore punk",
                                     confidence=0.5, status="inferred"),
                          GenreMatch(canonical_id="hardcore_techno", name="hardcore techno",
                                     confidence=0.5, status="inferred")))

    scenes = [scene for scene in SCENES if _contains(text, scene)]
    moods = [canonical for canonical, terms in MOODS.items()
             if any(_contains(text, term) for term in terms)]
    traits = [trait for trait in TRAITS if _contains(text, trait)]
    ambiguous = any(match.confidence <= 0.5 for match in found)
    populated = bool(found or years or scenes or moods or traits)
    status = "unmapped" if not populated else "ambiguous" if ambiguous else "mapped"
    if populated and (not found or text not in {normalize_text(alias) for names in GENRES.values() for alias in names}):
        status = "partial" if status == "mapped" and not found else status
    return GenreTagAnalysis(raw_tag=raw, genres=found, eras=years, scenes=scenes,
                            moods=moods, sonic_traits=traits, status=status)


def unique_genres(tags: list[str]) -> list[str]:
    """Return canonical genre labels in first-seen order."""
    output = []
    for tag in tags:
        context = [other for other in tags if other != tag]
        for match in analyze_tag(str(tag), context_tags=context).genres:
            if match.confidence >= 0.7 and match.name not in output:
                output.append(match.name)
    return output
