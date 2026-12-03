from __future__ import annotations

import json

import pytest

from src.etl.aggregate_audio_features import build_peers, tempo_profile
from src.etl.extract_local_library import audio_rows, genre_rows

PROFILE = {
    "artist_id": 1, "artist_mbid": "m", "track_count": 4, "tempo_profile": None,
    "mood_scores": {"sad": 0.7}, "rhythm_feel": ["Steady tempo"], "sonic_traits": [],
    "sonic_peers": ["B"], "mbid_collision": False,
}


@pytest.mark.parametrize("bpm,label", [
    (None, None), (94.9, "Slow (<95 BPM)"), (95, "Mid-tempo (95-125 BPM)"),
    (150, "Fast (125-150 BPM)"), (150.1, "High-speed (>150 BPM)")])
def test_tempo_profile(bpm, label):
    assert tempo_profile(bpm) == label


def test_peers_exclude_same_mbid_and_cap_at_five():
    rows = [(1, "A", 3, [1.0, 0.0], "mbid-a"), (2, "Duplicate Of A", 3, [1.0, 0.0], "mbid-a")]
    rows += [(n, f"Other {n}", 3, [1.0, n / 10], f"mbid-{n}") for n in range(3, 10)]
    peers = build_peers(rows)
    assert "Duplicate Of A" not in peers[1] and len(peers[1]) == 5
    assert peers[1][0] == "Other 3"


def test_genre_rows_count_artist_tags_and_split_album_genres():
    rows = genre_rows([(1, ["emo", "post-rock", " "]), (2, None)],
                      [(1, "Post-Punk, New Wave"), (1, "Post-Punk"), (2, "Funk / Soul; Jazz"), (1, " ")])
    assert {(r["local_id"], r["tag"], r["votes"]) for r in rows} == {
        (1, "emo", 1), (1, "post-rock", 1), (1, "Post-Punk", 2), (1, "New Wave", 1),
        (2, "Funk", 1), (2, "Soul", 1), (2, "Jazz", 1)}


def test_audio_rows_serialise_mood_scores():
    row = audio_rows([PROFILE])[0]
    assert json.loads(row["mood_scores_json"]) == {"sad": 0.7}
    assert (row["local_id"], row["mbid"], row["sonic_peers"]) == (1, "m", ["B"])
