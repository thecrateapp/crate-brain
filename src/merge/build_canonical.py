"""Turn the source snapshots into canonical artist and album tables with provenance,
plus the track profiles of the local library."""
from __future__ import annotations

import argparse
import json
import os
import resource
from datetime import date
from pathlib import Path
from typing import Sequence

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.common.names import normalize_name
from src.etl.incremental import content_hash
from src.merge import featured_labels
from src.merge import scenes as scene_dictionary
from src.merge.albums import AlbumEvidence, build_album, iter_albums
from src.merge.evidence import ArtistEvidence, genre_vocabulary, iter_evidence, missing_sources
from src.merge.facets import build_profile, principal_decades
from src.merge.featured_labels import FeaturedLabel
from src.merge.memberships import write_discography
from src.merge.prominence import write_prominence
from src.merge.recordings import has_recording_details, iter_recordings, last_counts
from src.merge.scenes import SceneDefinition
from src.merge.signals import write_signals
from src.merge.taxonomy import Taxonomy
from src.merge.tracks import check_tracks, iter_track_rows

BATCH = 20_000
ARTISTS = pa.schema([
    ("mbid", pa.string()), ("name", pa.string()), ("disambiguation", pa.string()),
    ("country", pa.string()), ("begin_date", pa.string()), ("end_date", pa.string()),
    ("rg_count", pa.int64()), ("local_priority", pa.bool_()), ("profile_json", pa.string()),
    ("facets_json", pa.string()), ("principal_decades", pa.list_(pa.string())),
    ("content_hash", pa.string())])
NAMES = pa.schema([("mbid", pa.string()), ("name_norm", pa.string()), ("kind", pa.string())])
ALBUMS = pa.schema([
    ("rg_mbid", pa.string()), ("artist_mbid", pa.string()), ("title_norm", pa.string()),
    ("first_date", pa.string()), ("official", pa.bool_()), ("profile_json", pa.string()),
    ("facets_json", pa.string()), ("content_hash", pa.string())])
TRACKS = pa.schema([
    ("entity_id", pa.string()), ("recording_mbid", pa.string()), ("artist_key", pa.string()),
    ("title_norm", pa.string()), ("profile_json", pa.string()), ("facets_json", pa.string())])
# One row per MusicBrainz recording; the catalog stores them as columns, not as profiles.
RECORDINGS = pa.schema([
    ("recording_mbid", pa.string()), ("artist_mbid", pa.string()), ("title", pa.string()),
    ("title_norm", pa.string()), ("release_mbid", pa.string()), ("rg_mbid", pa.string()),
    ("track_number", pa.int32()), ("disc_number", pa.int32()), ("length_ms", pa.int64()),
    ("genres_json", pa.string()), ("appearances", pa.int32())])


def name_rows(ev: ArtistEvidence) -> list[dict]:
    primary = normalize_name(ev.name)
    aliases = dict.fromkeys(normalize_name(alias) for alias in ev.aliases)
    aliases.pop(primary, None)
    aliases.pop("", None)
    return [{"mbid": ev.mbid, "name_norm": primary, "kind": "name"},
            *({"mbid": ev.mbid, "name_norm": alias, "kind": "alias"} for alias in aliases)]


def artist_row(ev: ArtistEvidence, taxonomy: Taxonomy, today: date) -> dict:
    profile, facets = build_profile(ev, taxonomy, today)
    row = {
        "mbid": ev.mbid, "name": ev.name, "disambiguation": ev.disambiguation,
        "country": profile.origin.country, "begin_date": ev.begin_date, "end_date": ev.end_date,
        "rg_count": len(ev.release_groups), "local_priority": ev.local_priority,
        "profile_json": profile.model_dump_json(),
        "facets_json": json.dumps(facets, ensure_ascii=False, sort_keys=True),
        "principal_decades": principal_decades(ev, today),
    }
    row["content_hash"] = content_hash([row, list(ev.aliases)])
    return row


def album_row(ev: AlbumEvidence, taxonomy: Taxonomy) -> dict:
    profile, facets = build_album(ev, taxonomy)
    row = {
        "rg_mbid": ev.rg_mbid, "artist_mbid": ev.artist_mbid,
        "title_norm": normalize_name(ev.title), "first_date": ev.first_release_date,
        "official": ev.official, "profile_json": profile.model_dump_json(),
        "facets_json": json.dumps(facets, ensure_ascii=False, sort_keys=True),
    }
    row["content_hash"] = content_hash(row)
    return row


def _write_albums(root: Path, out: Path, taxonomy: Taxonomy) -> dict[str, int]:
    """Write ``albums.parquet.tmp`` by batches; the caller renames it."""
    counts = {"albums": 0, "albums_with_genres": 0}
    rows: list[dict] = []
    with pq.ParquetWriter(out / "albums.parquet.tmp", ALBUMS) as writer:
        for ev in iter_albums(root, out / "albums.duckdb"):
            row = album_row(ev, taxonomy)
            rows.append(row)
            counts["albums"] += 1
            counts["albums_with_genres"] += '"genres"' in row["facets_json"]
            if len(rows) >= BATCH:
                writer.write_table(pa.Table.from_pylist(rows, schema=ALBUMS))
                rows.clear()
                if counts["albums"] % 500_000 == 0:
                    print(f"canonical: {counts['albums']:,} albums", flush=True)
        if rows:
            writer.write_table(pa.Table.from_pylist(rows, schema=ALBUMS))
    return counts


def _write_tracks(root: Path, out: Path, taxonomy: Taxonomy) -> dict[str, int]:
    """Write ``tracks.parquet.tmp`` by batches; the caller renames it."""
    counts = {"tracks": 0, "tracks_with_genres": 0}
    rows: list[dict] = []
    with pq.ParquetWriter(out / "tracks.parquet.tmp", TRACKS) as writer:
        for artist_key, profile, facets in iter_track_rows(root, taxonomy, out):
            rows.append({
                "entity_id": profile.entity_id, "recording_mbid": profile.recording_mbid,
                "artist_key": artist_key, "title_norm": normalize_name(profile.track),
                "profile_json": profile.model_dump_json(),
                "facets_json": json.dumps(facets, ensure_ascii=False, sort_keys=True),
            })
            counts["tracks"] += 1
            counts["tracks_with_genres"] += bool(profile.genres)
            if len(rows) >= BATCH:
                writer.write_table(pa.Table.from_pylist(rows, schema=TRACKS))
                rows.clear()
        if rows:
            writer.write_table(pa.Table.from_pylist(rows, schema=TRACKS))
    return counts


def _write_recordings(root: Path, out: Path, taxonomy: Taxonomy) -> dict[str, int]:
    """Write ``recordings.parquet.tmp`` by batches; the caller renames it."""
    work = out / "recordings.duckdb"
    rows: list[dict] = []
    written = 0
    with pq.ParquetWriter(out / "recordings.parquet.tmp", RECORDINGS) as writer:
        for row in iter_recordings(root, work, taxonomy):
            rows.append(row)
            written += 1
            if len(rows) >= BATCH:
                writer.write_table(pa.Table.from_pylist(rows, schema=RECORDINGS))
                rows.clear()
                if written % 5_000_000 == 0:
                    print(f"canonical: {written:,} recordings", flush=True)
        if rows:
            writer.write_table(pa.Table.from_pylist(rows, schema=RECORDINGS))
    counts = dict(last_counts(work))
    Path(f"{work}.counts.json").unlink(missing_ok=True)
    return counts


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _write_labels(root: Path, out: Path, labels: Sequence[FeaturedLabel],
                  scenes: Sequence[SceneDefinition], today: date) -> dict:
    """Write the label relations, the edition years, the registry used and the scene years."""
    counts = write_discography(root, out / "albums.parquet", labels, out, today)
    _write_json(out / "featured_labels.json",
                [featured_labels.as_record(label) for label in labels])
    _write_json(out / "scenes.json", [
        {"name": scene.name, "first_year": scene.first_year, "last_year": scene.last_year}
        for scene in scenes if scene.reviewed])
    found = set(pq.read_table(out / "album_labels.parquet", columns=["slug"])
                .column("slug").unique().to_pylist())
    without = sorted(label.slug for label in labels if label.slug not in found)
    if without:
        print(f"canonical: labels without albums: {', '.join(without)}", flush=True)
    return {**counts, "featured_labels": len(labels), "labels_without_albums": without}


def run(root: Path, today: date, labels: Sequence[FeaturedLabel] | None = None,
        scenes: Sequence[SceneDefinition] | None = None) -> dict:
    """Write ``root/canonical``; its manifest appears only once everything is written.

    ``labels`` and ``scenes`` default to the shipped files; only reviewed entries count.
    """
    root = Path(root)
    # Both fail on a bad file before any work is done.
    labels = featured_labels.reviewed(featured_labels.load() if labels is None else labels)
    scenes = scene_dictionary.load() if scenes is None else tuple(scenes)
    # Fails now rather than after the artists and albums.
    check_tracks(root)
    out = root / "canonical"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").unlink(missing_ok=True)
    vocabulary = genre_vocabulary(root)
    # Without labels: tags read by the merge say nothing about the featured ones.
    taxonomy = Taxonomy(vocabulary, scenes=scenes)
    counts = {"artists": 0, "with_genres": 0, "local": 0}
    targets = {"artists": ARTISTS, "names": NAMES}
    writers = {name: pq.ParquetWriter(out / f"{name}.parquet.tmp", schema)
               for name, schema in targets.items()}
    buffers: dict[str, list[dict]] = {name: [] for name in targets}

    def flush() -> None:
        for name, rows in buffers.items():
            if rows:
                writers[name].write_table(pa.Table.from_pylist(rows, schema=targets[name]))
                rows.clear()

    try:
        for ev in iter_evidence(root, out / "work.duckdb"):
            row = artist_row(ev, taxonomy, today)
            buffers["artists"].append(row)
            buffers["names"].extend(name_rows(ev))
            counts["artists"] += 1
            counts["with_genres"] += '"genres"' in row["facets_json"]
            counts["local"] += ev.local_priority
            if len(buffers["artists"]) >= BATCH:
                flush()
                if counts["artists"] % 200_000 == 0:
                    print(f"canonical: {counts['artists']:,} artists", flush=True)
        flush()
    finally:
        for writer in writers.values():
            writer.close()
    counts.update(_write_albums(root, out, taxonomy))
    counts.update(_write_tracks(root, out, taxonomy))
    # A snapshot extracted before the recording columns has none to publish; a file an
    # earlier build left in this directory must not outlive it.
    details = has_recording_details(root)
    if details:
        counts.update(_write_recordings(root, out, taxonomy))
    else:
        (out / "recordings.parquet").unlink(missing_ok=True)
    for name in (*targets, "albums", "tracks", *(("recordings",) if details else ())):
        os.replace(out / f"{name}.parquet.tmp", out / f"{name}.parquet")
    (out / "vocabulary.json").write_text(
        json.dumps(vocabulary, ensure_ascii=False), encoding="utf-8")
    counts.update(_write_labels(root, out, labels, scenes, today))
    # After the artists and albums: it keeps only the signals of what was published.
    counts.update(write_signals(root, out))
    # After the signals and recordings it ranks; adds to the signals rows in place.
    counts.update(write_prominence(root, out))
    missing = [*missing_sources(root), *(() if details else ("mb_release_recording_details",))]
    manifest = {"version": root.name, **counts, "missing_sources": missing}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"canonical: {counts}, peak memory {peak_mb:,.0f} MB", flush=True)
    return manifest


def changed_artists(old: Path, new: Path) -> tuple[list[str], list[str], list[str]]:
    """MBIDs added, changed and removed between two canonical directories."""
    db = duckdb.connect()
    try:
        db.read_parquet(str(Path(old) / "artists.parquet")).create_view("old_artists")
        db.read_parquet(str(Path(new) / "artists.parquet")).create_view("new_artists")
        rows = db.execute("""
          SELECT mbid, CASE WHEN o.content_hash IS NULL THEN 0
                            WHEN n.content_hash IS NULL THEN 2 ELSE 1 END
          FROM old_artists o FULL OUTER JOIN new_artists n USING (mbid)
          WHERE o.content_hash IS DISTINCT FROM n.content_hash ORDER BY mbid
        """).fetchall()
    finally:
        db.close()
    added, changed, removed = ([mbid for mbid, kind in rows if kind == wanted]
                               for wanted in (0, 1, 2))
    return added, changed, removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    args = parser.parse_args()
    run(args.snapshot_dir, date.today())


if __name__ == "__main__":
    main()
