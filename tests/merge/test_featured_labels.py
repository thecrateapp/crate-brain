from __future__ import annotations

import json

import pytest

from src.common.names import facet_slug
from src.merge.featured_labels import as_record, from_record, load, reviewed

ENTRY = '''[[label]]
facet = "relapse"
mbids = ["4189cc4f-fb38-4d62-8271-dbd247585117"]
tag_match = "anywhere"
takes_genre = false
reviewed = false
'''
WARP = (ENTRY.replace("relapse", "warp").replace("4189cc4f", "46f0f4cd")
        .replace("reviewed = false", "reviewed = true"))


def write(tmp_path, text):
    path = tmp_path / "featured_labels.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("name,slug", [
    ("Relapse", "relapse"), ("r&s", "r-s"), ("soñua", "sonua"),
    ("2 tone records", "2-tone-records"), (" Wax Trax! ", "wax-trax"), ("東京", "")])
def test_facet_slug_matches_crate(name, slug):
    assert facet_slug(name) == slug


def test_optional_fields_default_to_empty(tmp_path):
    label, = load(write(tmp_path, ENTRY))
    assert (label.discogs_ids, label.aliases, label.slug) == ((), (), "relapse")


def test_only_reviewed_entries_are_effective(tmp_path):
    assert [label.facet for label in reviewed(load(write(tmp_path, ENTRY + WARP)))] == ["warp"]


def test_records_round_trip(tmp_path):
    label, = load(write(tmp_path, ENTRY))
    assert from_record(json.loads(json.dumps(as_record(label)))) == label


def test_an_entry_may_repeat_its_own_spellings(tmp_path):
    label, = load(write(tmp_path, ENTRY + 'aliases = ["relapse", "Relapse"]\n'))
    assert label.aliases == ("relapse", "Relapse")


def test_the_shipped_list_loads():
    labels = {label.facet: label for label in load()}
    assert "4189cc4f-fb38-4d62-8271-dbd247585117" in labels["relapse"].mbids
    assert labels["sub pop"].takes_genre


def other(**changes):
    """A second entry that differs from ``ENTRY`` where the test needs it to."""
    values = {"facet": '"warp"', "mbids": '["46f0f4cd-8aab-4b33-b698-f459faf64190"]',
              "tag_match": '"anywhere"', "takes_genre": "false", "reviewed": "false", **changes}
    return "[[label]]\n" + "".join(f"{key} = {value}\n" for key, value in values.items())


MBIDS = 'mbids = ["4189cc4f-fb38-4d62-8271-dbd247585117"]\n'


@pytest.mark.parametrize("text,message", [
    (ENTRY + 'country = "US"\n', "unknown fields"),
    ('title = "x"\n' + ENTRY, "unknown top-level keys"),
    (ENTRY.replace(MBIDS, ""), "missing fields"),
    (ENTRY.replace(MBIDS, "mbids = []\n"), "mbids must not be empty"),
    (ENTRY.replace(MBIDS, 'mbids = ["relapse"]\n'), "not a UUID"),
    (ENTRY.replace(MBIDS, 'mbids = ["157afde4-4bf5-4039-8ad2-5a15acc85176"]\n'), "no label"),
    (ENTRY + other(mbids='["4189cc4f-fb38-4d62-8271-dbd247585117"]'), "already used"),
    (ENTRY + 'discogs_ids = ["77"]\n', "must be an integer"),
    (ENTRY + "discogs_ids = [77]\n" + other(discogs_ids="[77]"), "already used"),
    (ENTRY.replace('"anywhere"', '"sometimes"'), "tag_match"),
    (ENTRY.replace("reviewed = false", 'reviewed = "yes"'), "true or false"),
    (ENTRY.replace('"relapse"', '"東京"'), "no slug"),
    (ENTRY + other(facet='"Relapse!"'), "slug"),
    (ENTRY + other(aliases='["Relapse"]'), "already used"),
])
def test_a_bad_entry_is_rejected(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        load(write(tmp_path, text))
