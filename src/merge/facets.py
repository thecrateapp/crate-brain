"""Deterministic facet rules: evidence in, profile plus provenance out.

Nothing is inferred without evidence. Every non-empty facet gets an entry in the
provenance dictionary with its sources and a confidence.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date
from typing import Any, Mapping

import pycountry

from src.dataset.schema import ArtistProfile, Era, Origin, Rhythm
from src.merge.evidence import ArtistEvidence
from src.merge.scenes import matching
from src.merge.taxonomy import Taxonomy

GENRE_WEIGHTS = {"mb_artist": 1.0, "mb_release_group": 0.8, "discogs": 0.8, "wikidata": 0.6,
                 "local_library": 0.6}
SOURCE_NAMES = {"mb_artist": "musicbrainz_artist",
                "mb_release_group": "musicbrainz_release_group", "discogs": "discogs",
                "wikidata": "wikidata", "local_library": "local_library"}
LIBRARY_SOURCES = {"local_library", "local_audio"}
GENRE, MOVEMENT, RECORD_LABEL, ORIGIN_COUNTRY, LANGUAGE = "P136", "P135", "P264", "P495", "P1412"
MAX_LABELS = 5
# Wikidata P264 values that name no record label in particular.
NOT_LABELS = frozenset({"[no label]", "not on label", "independent record label",
                        "independent music"})
GENRE_THRESHOLD = 0.15
MIN_GENRE_CONFIDENCE = 0.7
MAX_GENRES = 5
MAX_MOODS = 4
MAX_PEERS = 5
MAX_SCENES = 5
AUDIO_MOODS = {"sad": "melancholic", "dark": "dark", "happy": "upbeat", "party": "energetic",
               "relaxed": "relaxed", "aggressive": "aggressive"}
MOOD_THRESHOLD = 0.5
# A tag-derived mood or trait needs this share of all the artist's tag votes.
TAG_SHARE = 0.05
MAX_TAG_TRAITS = 5
ORIGINAL_TYPES = {"Album", "Single", "EP"}
DERIVED_TYPES = {"Compilation", "Live", "Remix", "DJ-mix"}
EARLIEST_RECORDING = 1860
MIN_PEAK_ALBUMS = 3
STUDIO_TYPES = {"Album", "EP"}
PRINCIPAL_SHARE = 0.15
MAX_PRINCIPAL = 4
YEAR = re.compile(r"\s*(\d{4})")
# Codes MusicBrainz uses that pycountry lacks, or (CS) gives two former countries.
UNLISTED_COUNTRIES = {"XK": "Kosovo"}
FORMER_COUNTRIES = {"XC": "Czechoslovakia", "XG": "East Germany", "CS": "Serbia and Montenegro"}
NOT_CITIES = frozenset(
    name.casefold()
    for country in pycountry.countries
    for name in (country.name, getattr(country, "official_name", None),
                 getattr(country, "common_name", None))
    if name) | {"england", "scotland", "wales", "northern ireland"}


def _short_name(country: Any) -> str | None:
    return None if country is None else getattr(country, "common_name", country.name)


def _current_country(code: str | None) -> str | None:
    value = (code or "").strip().upper()
    if len(value) != 2:
        return None
    return UNLISTED_COUNTRIES.get(value) or _short_name(pycountry.countries.get(alpha_2=value))


def _former_country(code: str | None) -> str | None:
    value = (code or "").strip().upper()
    if len(value) != 2:
        return None
    return (FORMER_COUNTRIES.get(value)
            or _short_name(pycountry.historic_countries.get(alpha_2=value)))


def country_name(code: str | None, area_iso: str | None = None) -> str | None:
    """Name of a current or former country; a reassigned code means its current holder."""
    value = code or area_iso
    return _current_country(value) or _former_country(value)


def origin_of(ev: ArtistEvidence) -> Origin:
    city = (ev.begin_area_name or "").strip() or None
    if city and (ev.begin_area_iso or city.casefold() in NOT_CITIES
                 or (ev.area_iso and city == ev.area_name)):
        city = None
    return Origin(city=city,
                  country=country_name(ev.country_code, ev.area_iso) or _wikidata_country(ev))


def _wikidata_country(ev: ArtistEvidence) -> str | None:
    """The first current country claimed; a former one only when no claim names a current one.

    Items often list a dissolved state ahead of the country that exists today.
    """
    claims = ev.wikidata.get(ORIGIN_COUNTRY, ())
    for resolve in (_current_country, _former_country):
        for claim in claims:
            if name := resolve(claim.iso):
                return name
    return None


def _wikidata_labels(ev: ArtistEvidence, prop: str) -> list[str]:
    return list(dict.fromkeys(claim.label for claim in ev.wikidata.get(prop, ())))


def _year(value: str | None) -> int | None:
    match = YEAR.match(value or "")
    return int(match.group(1)) if match else None


def _decade(year: int) -> str:
    return f"{year // 10 * 10}s"


def _last_release_year(ev: ArtistEvidence, today: date) -> int:
    """The latest year of the artist's own releases: later ones are posthumous."""
    if ev.ended and _year(ev.end_date):
        return min(today.year, _year(ev.end_date))
    return today.year


def principal_decades(ev: ArtistEvidence, today: date) -> list[str]:
    """The decades that gather the artist's studio albums and EPs.

    Each holds at least ``PRINCIPAL_SHARE`` of them; at most ``MAX_PRINCIPAL``, the
    fullest first and then the earliest, returned in order.
    """
    last = _last_release_year(ev, today)
    counts: Counter[str] = Counter()
    for group in ev.release_groups:
        year = _year(group.first_release_date)
        if (group.official is False or year is None or not EARLIEST_RECORDING <= year <= last
                or group.primary_type not in STUDIO_TYPES or group.secondary_types):
            continue
        counts[_decade(year)] += 1
    total = counts.total()
    fullest = sorted((decade for decade, count in counts.items()
                      if count / total >= PRINCIPAL_SHARE),
                     key=lambda decade: (-counts[decade], decade))
    return sorted(fullest[:MAX_PRINCIPAL])


def _release_years(ev: ArtistEvidence, today: date) -> list[tuple[int, bool]]:
    """Years of original releases, each flagged when it is a studio album."""
    last = _last_release_year(ev, today)
    years = []
    for group in ev.release_groups:
        year = _year(group.first_release_date)
        # D5: a release group without any official release (only bootleg, promotional,
        # withdrawn or status-less ones) does not count.
        if (group.official is False or year is None or not EARLIEST_RECORDING <= year <= last
                or group.primary_type not in ORIGINAL_TYPES
                or DERIVED_TYPES.intersection(group.secondary_types)):
            continue
        years.append((year, group.primary_type == "Album" and not group.secondary_types))
    return years


def _formation_year(ev: ArtistEvidence, today: date) -> int | None:
    """A group's formation year; a person's begin date is a birth date and does not count."""
    formed = _year(ev.begin_date)
    if ev.artist_type == "Group" and formed and EARLIEST_RECORDING <= formed <= today.year:
        return formed
    return None


def debut_of(ev: ArtistEvidence, today: date) -> int | None:
    """Earliest of a group's formation year and the first release year the era counts."""
    years = [year for year, _ in _release_years(ev, today)]
    if formed := _formation_year(ev, today):
        years.append(formed)
    return min(years, default=None)


def era_of(ev: ArtistEvidence, today: date) -> Era:
    years = _release_years(ev, today)
    decades = {_decade(year) for year, _ in years}
    if formed := _formation_year(ev, today):
        decades.add(_decade(formed))
    albums = Counter(_decade(year) for year, studio in years if studio)
    peak = None
    if albums:
        best, count = min(albums.items(), key=lambda item: (-item[1], item[0]))
        peak = best if count >= MIN_PEAK_ALBUMS else None
    return Era(active_decades=sorted(decades), peak_era=peak)


def _genre_votes(sources: dict[str, dict[str, int]],
                 taxonomy: Taxonomy) -> dict[str, dict[str, int]]:
    """Canonical genre votes per source, keeping only sources that name a genre."""
    context = tuple(sorted({tag for tags in sources.values() for tag in tags}))
    result = {}
    for source, tags in sources.items():
        votes: Counter[str] = Counter()
        for tag, count in tags.items():
            neighbours = ([other for other in context if other != tag]
                          if "hardcore" in tag.casefold() else ())
            for match in taxonomy.analyze(tag, neighbours).genres:
                if match.confidence >= MIN_GENRE_CONFIDENCE:
                    votes[match.name] += count
        if votes:
            result[source] = dict(votes)
    return result


def _score(votes: dict[str, dict[str, int]]) -> list[tuple[str, float]]:
    weight = sum(GENRE_WEIGHTS[source] for source in votes)
    scores: Counter[str] = Counter()
    for source, genres in votes.items():
        total = sum(genres.values())
        for genre, count in genres.items():
            scores[genre] += GENRE_WEIGHTS[source] * count / total / weight
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def score_genres(sources: dict[str, dict[str, int]], taxonomy: Taxonomy) -> list[tuple[str, float]]:
    """Weighted share of each canonical genre, between 0 and 1, best first."""
    return _score(_genre_votes(sources, taxonomy))


def _discogs_votes(ev: ArtistEvidence, taxonomy: Taxonomy) -> dict[str, int]:
    if ev.discogs_styles:
        return ev.discogs_styles
    votes: Counter[str] = Counter()
    for genre, count in ev.discogs_genres.items():
        for name in taxonomy.discogs_genre(genre):
            votes[name] += count
    return dict(votes)


def _wikidata_genres(ev: ArtistEvidence, taxonomy: Taxonomy) -> dict[str, int]:
    """One vote per P136 label that is a genre as a whole: "abstract art" is not "abstract"."""
    return {label: 1 for label in _wikidata_labels(ev, GENRE) if taxonomy.is_genre_term(label)}


def _wikidata_scenes(ev: ArtistEvidence, taxonomy: Taxonomy) -> list[str]:
    """Scenes named by P135, which mostly holds artistic or intellectual movements."""
    return list(dict.fromkeys(scene for label in _wikidata_labels(ev, MOVEMENT)
                              for scene in taxonomy.analyze(label).scenes))


def _scenes(ev: ArtistEvidence, taxonomy: Taxonomy, origin: Origin, era: Era,
            genres: list[str], today: date) -> tuple[list[str], dict | None]:
    """Scenes named by tags or P135 first, then those of reviewed place, era and sound rules.

    Only groups get rule scenes: a person's city is a birthplace, not where they
    played. A group must also have debuted by the scene's last year.
    """
    named, sources = _tag_facet(ev, taxonomy, "scenes")
    movements = _wikidata_scenes(ev, taxonomy)
    if movements:
        named = list(dict.fromkeys(named + movements))
        sources = [*sources, "wikidata"]
    ruled: list[str] = []
    if ev.artist_type == "Group":
        ruled = [scene for scene in matching(
            taxonomy.scenes_in(origin.country), city=origin.city, country=origin.country,
            genres=genres, decades=era.active_decades, debut=debut_of(ev, today))
            if scene not in named]
    scenes = (named + ruled)[:MAX_SCENES]
    if not scenes:
        return [], None
    if not set(ruled) & set(scenes):
        return scenes, _entry(sources, "medium")
    sources = [*sources, "scene_rule"]
    if ev.name_match:
        return scenes, _entry([*sources, "name_match"], "low")
    return scenes, _entry(sources, "medium")


def _genres(ev: ArtistEvidence, taxonomy: Taxonomy) -> tuple[list[str], dict | None]:
    return pick_genres({"mb_artist": ev.mb_tags, "mb_release_group": ev.rg_tags,
                        "discogs": _discogs_votes(ev, taxonomy),
                        "wikidata": _wikidata_genres(ev, taxonomy),
                        "local_library": ev.local_genres}, taxonomy)


def pick_genres(sources: dict[str, dict[str, int]],
                taxonomy: Taxonomy) -> tuple[list[str], dict | None]:
    """Up to five genres scoring the threshold, else the best one as low; with provenance."""
    votes = _genre_votes(sources, taxonomy)
    scored = _score(votes)
    if not scored:
        return [], None
    genres = [name for name, score in scored if score >= GENRE_THRESHOLD][:MAX_GENRES]
    below_threshold = not genres
    genres = genres or [scored[0][0]]
    sources = [SOURCE_NAMES[source] for source, named in votes.items() if set(genres) & set(named)]
    confidence = "low" if below_threshold else "high" if len(sources) > 1 else "medium"
    return genres, _entry(sources, confidence)


def _tag_facet(ev: ArtistEvidence, taxonomy: Taxonomy, attribute: str,
               min_share: float = 0.0, limit: int | None = None) -> tuple[list[str], list[str]]:
    """Values of one tag facet ordered by votes, and the sources that supplied them."""
    votes: Counter[str] = Counter()
    suppliers: dict[str, set[str]] = {}
    for source, tags in (("mb_artist", ev.mb_tags), ("mb_release_group", ev.rg_tags)):
        for tag, count in tags.items():
            for value in getattr(taxonomy.analyze(tag), attribute):
                votes[value] += count
                suppliers.setdefault(value, set()).add(source)
    total = sum(ev.mb_tags.values()) + sum(ev.rg_tags.values())
    ordered = sorted(votes.items(), key=lambda item: (-item[1], item[0]))
    values = [value for value, count in ordered if count >= min_share * total][:limit]
    used = {source for value in values for source in suppliers[value]}
    return values, [SOURCE_NAMES[s] for s in ("mb_artist", "mb_release_group") if s in used]


def audio_moods(scores: Mapping[str, float]) -> list[str]:
    """Moods of local audio analysis: those scoring the threshold, strongest first.

    Keys outside :data:`AUDIO_MOODS`, such as ``acoustic`` or ``electronic``, are not moods.
    """
    strong = sorted(((score, AUDIO_MOODS[key]) for key, score in scores.items()
                     if key in AUDIO_MOODS and score >= MOOD_THRESHOLD),
                    key=lambda item: (-item[0], item[1]))
    return [mood for _, mood in strong][:MAX_MOODS]


def _entry(sources: list[str], confidence: str) -> dict:
    return {"sources": sources, "confidence": confidence}


def _is_label(name: str) -> bool:
    folded = name.strip().casefold()
    return folded not in NOT_LABELS and not folded.startswith("not on label")


def _labels(ev: ArtistEvidence) -> tuple[list[str], dict | None]:
    """Labels from releases, ranked by max(MusicBrainz, Discogs) count (D4).

    Wikidata only fills in for an artist without release labels (D6).
    """
    ranked = sorted(ev.release_labels, key=lambda label: (-max(label[1], label[2]), label[0]))
    ranked = ranked[:MAX_LABELS]
    if ranked:
        sources = [source for source, used in (
            ("musicbrainz_release", any(mb for _, mb, _ in ranked)),
            ("discogs_release", any(discogs for *_, discogs in ranked))) if used]
        both = all(mb and discogs for _, mb, discogs in ranked)
        return [name for name, *_ in ranked], _entry(sources, "high" if both else "medium")
    names = [name for name in _wikidata_labels(ev, RECORD_LABEL) if _is_label(name)][:MAX_LABELS]
    return names, _entry(["wikidata"], "low") if names else None


def build_profile(ev: ArtistEvidence, taxonomy: Taxonomy,
                  today: date) -> tuple[ArtistProfile, dict[str, dict]]:
    facets: dict[str, dict] = {}
    origin = origin_of(ev)
    if origin.country:
        if country_name(ev.country_code, ev.area_iso) is None:
            facets["origin.country"] = _entry(["wikidata"], "medium")
        elif ev.from_local_only:
            facets["origin.country"] = _entry(["local_library"], "medium")
        else:
            facets["origin.country"] = _entry(["musicbrainz"], "high")
    if origin.city:
        facets["origin.city"] = _entry(["musicbrainz"], "medium")

    era = era_of(ev, today)
    if era.active_decades:
        source = "mb_release_group" if _release_years(ev, today) else "mb_artist"
        facets["era"] = _entry([SOURCE_NAMES[source]], "high")
    if era.peak_era:
        # Release groups without an official release no longer count, but the threshold
        # is uncalibrated and mistyped reissues can still move the peak.
        facets["era.peak"] = _entry([SOURCE_NAMES["mb_release_group"]], "low")

    genres, genre_entry = _genres(ev, taxonomy)
    if genre_entry:
        facets["genres"] = genre_entry

    scenes, scene_entry = _scenes(ev, taxonomy, origin, era, genres, today)
    if scene_entry:
        facets["scene"] = scene_entry

    record_labels, label_entry = _labels(ev)
    if label_entry:
        facets["labels"] = label_entry

    # P1412 is "languages spoken, written or signed", not the language sung.
    languages = _wikidata_labels(ev, LANGUAGE)
    if languages:
        facets["language"] = _entry(["wikidata"], "low")

    audio = ev.audio
    moods = audio_moods(audio.mood_scores) if audio else []
    if moods:
        facets["mood"] = _entry(["local_audio"], "high")
    else:
        moods, mood_sources = _tag_facet(ev, taxonomy, "moods", TAG_SHARE, MAX_MOODS)
        if moods:
            facets["mood"] = _entry(mood_sources, "low")

    rhythm = Rhythm(tempo_profile=audio.tempo_profile if audio else None,
                    feel=list(audio.rhythm_feel) if audio else [])
    if rhythm.tempo_profile or rhythm.feel:
        facets["rhythm"] = _entry(["local_audio"], "high")

    tag_traits, trait_sources = _tag_facet(ev, taxonomy, "sonic_traits", TAG_SHARE, MAX_TAG_TRAITS)
    audio_traits = list(audio.sonic_traits) if audio else []
    traits = list(dict.fromkeys(audio_traits + tag_traits))
    if traits:
        if not audio_traits:
            facets["sonic_traits"] = _entry(trait_sources, "low")
        elif len(traits) > len(audio_traits):
            facets["sonic_traits"] = _entry(["local_audio", *trait_sources], "medium")
        else:
            facets["sonic_traits"] = _entry(["local_audio"], "high")

    peers = list(audio.sonic_peers)[:MAX_PEERS] if audio else []
    if peers:
        facets["sonic_peers"] = _entry(["local_audio"], "high")

    if ev.name_match:
        for facet, entry in facets.items():
            if LIBRARY_SOURCES.intersection(entry["sources"]):
                facets[facet] = _entry([*entry["sources"], "name_match"], "low")

    profile = ArtistProfile(
        artist=ev.name, origin=origin, era=era, genres=genres, scene=scenes,
        labels=record_labels, language=languages[0] if languages else None, mood=moods,
        rhythm=rhythm, sonic_traits=traits, sonic_peers=peers)
    return profile, facets
