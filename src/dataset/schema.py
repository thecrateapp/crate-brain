"""Strict target schema and ChatML record models for artist profiling SFT."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Origin(StrictModel):
    city: str | None
    country: str | None


class Era(StrictModel):
    active_decades: list[str]
    peak_era: str | None


class Rhythm(StrictModel):
    tempo_profile: str | None
    feel: list[str]


class ArtistProfile(StrictModel):
    artist: str = Field(min_length=1)
    origin: Origin
    era: Era
    genres: list[str]
    scene: list[str]
    labels: list[str]
    language: str | None
    mood: list[str]
    rhythm: Rhythm
    sonic_traits: list[str]
    sonic_peers: list[str] = Field(max_length=5)

    @field_validator("genres", "scene", "labels", "mood", "sonic_traits", "sonic_peers")
    @classmethod
    def remove_empty_and_deduplicate(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(v.strip() for v in values if v and v.strip()))


class ChatMessage(StrictModel):
    role: Literal["system", "user", "assistant"]
    content: str


class SFTRecord(StrictModel):
    messages: list[ChatMessage] = Field(min_length=3, max_length=3)


class GenreMatch(StrictModel):
    canonical_id: str
    name: str
    confidence: float = Field(ge=0, le=1)
    status: Literal["exact", "alias", "inferred"]


class GenreTagAnalysis(StrictModel):
    raw_tag: str = Field(min_length=1)
    genres: list[GenreMatch]
    eras: list[str]
    # Named by a demonym in the tag; analyses stored before this field have none.
    origin_countries: list[str] = Field(default_factory=list)
    # Spelled as the catalog publishes them; only a taxonomy given labels names any.
    labels: list[str] = Field(default_factory=list)
    scenes: list[str]
    moods: list[str]
    sonic_traits: list[str]
    status: Literal["mapped", "partial", "ambiguous", "unmapped"]
    sources: list[str] = Field(default_factory=list)


class GenreCatalogEntry(StrictModel):
    canonical_id: str
    name: str
    aliases: list[str]
    parent_genres: list[str]


class AlbumEdition(StrictModel):
    release_mbid: str | None
    discogs_master_id: str | None
    release_date: str | None
    country: str | None
    labels: list[str]


class AlbumProfile(StrictModel):
    entity_id: str
    album: str = Field(min_length=1)
    artist: str = Field(min_length=1)
    artist_mbid: str | None
    release_group_mbid: str | None
    primary_type: str | None
    secondary_types: list[str]
    track_count: int | None = Field(ge=0)
    genres: list[str]
    raw_genres: list[str]
    editions: list[AlbumEdition]
    confidence: Literal["low", "medium", "high"]


class TrackAudioFeatures(StrictModel):
    bpm: float | None = Field(ge=0, le=400)
    key: str | None
    scale: str | None
    energy: float | None
    danceability: float | None
    valence: float | None
    acousticness: float | None
    instrumentalness: float | None
    loudness: float | None
    dynamic_range: float | None
    moods: list[str]


class TrackProfile(StrictModel):
    entity_id: str
    track: str = Field(min_length=1)
    recording_mbid: str | None
    release_mbid: str | None
    release_group_mbid: str | None
    album: str | None
    artist: str = Field(min_length=1)
    artist_mbid: str | None
    track_number: int | None = Field(ge=0)
    disc_number: int | None = Field(ge=0)
    duration_seconds: float | None = Field(ge=0)
    genres: list[str]
    raw_genres: list[str]
    audio: TrackAudioFeatures
    confidence: Literal["low", "medium", "high"]


class FacetValue(StrictModel):
    """One value of a facet of an artist, album or track, as Crate stores it."""

    dimension: Literal["origin", "era", "scene", "label", "version"]
    slug: str = Field(min_length=1)
    name: str = Field(min_length=1)
    confidence: Literal["low", "medium", "high"]
    sources: list[str] = Field(min_length=1)
    role: Literal["original", "reissue", "undated"] | None = None
    label_mbid: str | None = None

