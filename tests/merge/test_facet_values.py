from __future__ import annotations

import pytest

from src.merge.facet_values import (ArtistFacts, LabelRelation, album_values, artist_values,
                                    title_marks, track_values)


def entry(*sources, confidence="high"):
    return {"sources": list(sources), "confidence": confidence}


PROFILE = {"origin": {"city": "Aberdeen", "country": "United States"},
           "scene": ["seattle grunge", "madchester"],
           "era": {"active_decades": ["1980s", "1990s"], "peak_era": None}}
FACETS = {"origin.city": entry("musicbrainz_artist", confidence="medium"),
          "origin.country": entry("musicbrainz_artist"), "era": entry("musicbrainz_release_group"),
          "scene": entry("tags", confidence="medium")}
SCENE_YEARS = {"seattle-grunge": (1980, 1990)}


def relation(slug="sub-pop", role="original", confidence="high", sources=("musicbrainz_release",),
             label_mbid="L1"):
    return LabelRelation(slug=slug, name=slug.replace("-", " "), role=role, confidence=confidence,
                         sources=sources, label_mbid=label_mbid)


def artist(originals=(), profile=PROFILE, facets=FACETS, decades=("1980s", "1990s")):
    return ArtistFacts(profile=profile, facets=facets, principal_decades=decades,
                       originals=tuple(originals))


def album(primary="Album", secondary=(), first_date="1989-06-15", labels=(), facets=None,
          by=None, copy=None):
    profile = {"primary_type": primary, "secondary_types": list(secondary)}
    facets = {"decade": entry("musicbrainz_release_group")} if facets is None else facets
    return album_values(profile, facets, first_date, labels, artist() if by is None else by,
                        SCENE_YEARS, copy)


def slugs(values, dimension=None):
    return [value.slug for value in values if dimension in (None, value.dimension)]


def one(values, dimension, slug):
    found, = [v for v in values if (v.dimension, v.slug) == (dimension, slug)]
    return found


def test_artist_origin_is_two_values():
    values = artist_values(artist())
    assert slugs(values, "origin") == ["aberdeen", "united-states"]
    assert (one(values, "origin", "aberdeen").confidence,
            one(values, "origin", "united-states").confidence) == ("medium", "high")


def test_a_city_named_like_its_country_is_one_value():
    profile = {**PROFILE, "origin": {"city": "Singapore", "country": "Singapore"}}
    value, = [v for v in artist_values(artist(profile=profile)) if v.dimension == "origin"]
    assert (value.slug, value.confidence) == ("singapore", "high")


def test_artist_era_is_its_principal_decades():
    values = artist_values(artist(decades=("1990s",)))
    assert slugs(values, "era") == ["1990s"]
    assert one(values, "era", "1990s").sources == ["musicbrainz_release_group"]


def test_artist_labels_aggregate_original_discs():
    values = artist_values(artist([
        relation("dgc", confidence="high", label_mbid="L-DGC"),
        relation("sub-pop", confidence="low", sources=("discogs_release",), label_mbid=None),
        relation("sub-pop", confidence="high", label_mbid="L-SP")]))
    assert slugs(values, "label") == ["sub-pop", "dgc"]
    sub_pop = one(values, "label", "sub-pop")
    assert (sub_pop.role, sub_pop.confidence, sub_pop.sources, sub_pop.label_mbid) == (
        "original", "high", ["discogs_release", "musicbrainz_release"], "L-SP")


def test_values_come_in_dimension_order():
    values = artist_values(artist([relation()]))
    assert list(dict.fromkeys(v.dimension for v in values)) == ["origin", "era", "scene", "label"]


def test_an_album_never_takes_the_artist_labels():
    values = album(by=artist([relation("dgc")]), labels=[relation("sub-pop", role="reissue")])
    assert slugs(values, "label") == ["sub-pop"]
    assert one(values, "label", "sub-pop").role == "reissue"
    assert slugs(values, "origin") == ["aberdeen", "united-states"]


@pytest.mark.parametrize("first_date,scenes", [
    ("1985", ["seattle-grunge"]), ("1990-12-31", ["seattle-grunge"]), ("1991", []),
    ("1979", []), (None, [])])
def test_a_scene_reaches_only_albums_of_its_years(first_date, scenes):
    assert slugs(album(first_date=first_date), "scene") == scenes


def test_an_open_ended_scene_reaches_later_albums():
    values = album_values({"primary_type": "Album", "secondary_types": []}, {}, "2020", [],
                          artist(), {"madchester": (1986, None)})
    assert slugs(values, "scene") == ["madchester"]


def test_an_album_era_is_the_decade_of_its_first_release():
    assert slugs(album(first_date="1991-09-24"), "era") == ["1990s"]
    assert slugs(album(first_date="1779"), "era") == []


@pytest.mark.parametrize("primary,secondary,versions", [
    ("Album", [], ["studio"]),
    ("Album", ["Live"], ["live"]),
    ("Album", ["Compilation", "Remix"], ["compilation", "remix"]),
    ("Album", ["Demo"], ["demo"]),
    ("Album", ["Soundtrack"], ["soundtrack"]),
    ("Album", ["Interview"], []),
    ("EP", [], ["ep"]),
    ("Single", ["Live"], ["live", "single"]),
    (None, [], []),
])
def test_album_versions(primary, secondary, versions):
    values = [v for v in album(primary, secondary) if v.dimension == "version"]
    assert sorted(v.slug for v in values) == sorted(versions)
    assert all(v.sources == ["musicbrainz_release_group"] for v in values)
    assert all(v.confidence == ("medium" if v.slug == "studio" else "high") for v in values)


@pytest.mark.parametrize("copy,slug", [
    ((1991, 1991), "original-edition"), ((2011, 1991), "later-edition"), (None, None)])
def test_edition_of_a_copy(copy, slug):
    values = [v for v in album(copy=copy) if v.slug.endswith("edition")]
    assert [v.slug for v in values] == ([slug] if slug else [])
    assert all((v.confidence, v.sources) == ("medium",
               ["musicbrainz_release", "client_release_id"]) for v in values)


def test_a_track_inherits_its_album_but_not_the_edition():
    parent = album(first_date="1989", labels=[relation("sub-pop")], copy=(2011, 1989))
    values = track_values("About a Girl", parent, artist([relation("dgc")]))
    assert [(v.dimension, v.slug) for v in values] == [
        ("origin", "aberdeen"), ("origin", "united-states"), ("era", "1980s"),
        ("scene", "seattle-grunge"), ("label", "sub-pop"), ("version", "studio")]


def test_a_track_without_an_album_keeps_origin_and_title_marks():
    values = track_values("Lithium (Live)", None, artist([relation("dgc")]))
    assert slugs(values) == ["aberdeen", "united-states", "live"]


@pytest.mark.parametrize("title,marks", [
    ("Song (Live)", ["live"]), ("Song [Demo Version]", ["demo"]), ("Song (DJ X Remixed)", ["remix"]),
    ("Song (Live Acoustic)", ["live", "acoustic"]), ("Live and Let Die", []),
    ("Song (Alive)", []), ("Demolition", [])])
def test_title_marks(title, marks):
    values = title_marks(title)
    assert [value.slug for value in values] == marks
    assert all((v.dimension, v.confidence, v.sources) == ("version", "low", ["track_title"])
               for v in values)


def test_a_title_mark_does_not_repeat_the_album_type():
    values = track_values("Lithium (Live)", album(secondary=["Live"]), artist())
    live = one(values, "version", "live")
    assert live.confidence == "high"


def test_without_evidence_there_is_no_value():
    bare = artist(facets={}, decades=("1990s",))
    assert artist_values(bare) == []
    assert album_values({"primary_type": None, "secondary_types": []}, {}, "1990", [], bare,
                        SCENE_YEARS) == []
    assert album_values({"primary_type": None, "secondary_types": []}, {}, None, [], None, {}) == []
