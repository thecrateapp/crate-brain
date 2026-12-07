# Extractors

Each extractor reads a source and writes Parquet to `<snapshot>/<source>/`, in parts
`<table>-NNNNN.parquet` cited by a `manifest.json`. The build commands, the snapshots on
disk and the measurements are in the root [`README.md`](../../README.md).

From the root, as a module and always with `--snapshot-dir`:

```sh
.venv/bin/python -m src.etl.extract_mb_artists --snapshot-dir data/processed/snapshots/AAAA-MM-DD
```

First, check that no other process is running:

```sh
ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep
```

## Catalog extractors

| Module | Default input (`--dump`) | Sources it writes: tables |
|---|---|---|
| `extract_mb_artists` | `data/artist.tar.xz` | `mb_artist`: `artists`, `aliases`, `tags`, `links` |
| `extract_mb_release_groups` | `data/release-group.tar.xz` | `mb_release_group`: `release_groups`, `credits`, `tags`, `links` |
| `extract_mb_releases` | `data/release.tar.xz` | `mb_release`: `releases`, `labels`, `tracks` |
| `extract_mb_labels` | `data/label.tar.xz` | `mb_label`: `labels`, `links` |
| `extract_mb_works` | `data/work.tar.xz` | `mb_work`: `works` (recordings per work) |
| `extract_mb_events` | `data/event.tar.xz` | `mb_event`: `event_performers` (main performers) |
| `extract_discogs_artists` | the most recent `*_artists.xml.gz` in `data/` | `discogs_artist`: `artists` |
| `extract_discogs_masters` | the most recent `*_masters.xml.gz` | `discogs_master`: `master_artists`, `styles` |
| `extract_discogs_releases` | the most recent `*_releases.xml.gz` | `discogs_release`: `releases`, `artists`, `labels`, `styles` |
| `extract_wikidata` | `data/latest-all.json.bz2` | `wikidata_artist`: `artists`, `claims`; `wikidata_term`: `terms` |
| `extract_listenbrainz` | `data/listenbrainz-statistics.tar.zst` | `lb_artist`: `listens`; `lb_recording`: `listens` (one row per user and item) |
| `extract_local_library` | Postgres (`--dsn` or `CRATE_DATABASE_URL`) | `local_library`: `artists`, `audio`, `genres`, `tracks` |

- Those that read a dump resume from the manifest: they decompress from the beginning and
  skip what is confirmed. A source that is already complete is not repeated, and a
  different dump (name or size) requires another snapshot directory.
- They fail if malformed records exceed 0.1% (in Wikidata, of the lines it decodes).
- `extract_local_library` does not resume: each run writes to a subdirectory and only on
  finishing replaces the previous extraction.
- The MusicBrainz ones decompress with `xz -T0` without expanding the archive on disk;
  `--xz-threads 1` uses Python's LZMA reader.

## Support modules

| Module | Contents |
|---|---|
| `snapshot.py` | batched writing, manifest, resumption and replacement of a source |
| `streaming_tar.py` | line-by-line reading of a member of a `tar.xz` |
| `discogs_xml.py` | traversal of the Discogs XML files, freeing each record |
| `incremental.py` | `content_hash`, which the merge uses; the hash tables belong to the old importers |

## Predating the catalog

They are kept, not deleted. The catalog does not read their DuckDB databases.

| Script | Status |
|---|---|
| `parse_musicbrainz_releases.py` | **replaced** by `extract_mb_releases` |
| `parse_musicbrainz_reference.py` | **replaced** by `extract_mb_labels` for labels; places have no replacement |
| `parse_discogs.py` | **replaced** by the three `extract_discogs_*`; the labels dump has no replacement |
| `parse_musicbrainz.py` | its replacement is `extract_mb_artists` |
| `parse_wikidata.py` | its replacement is `extract_wikidata` |
| `aggregate_audio_features.py` | writes `artist_audio_profiles` in `music_kb.duckdb`; `extract_local_library` reuses its computation |
| `enrich_lastfm.py` | sole Last.fm importer until phase 4 |
