# Streaming ETL notes

MusicBrainz tar.xz readers use `streaming_tar.py`. Its default `--xz-threads 0`
uses the system `xz -T0` decoder and streams the decompressed tar directly into
`tarfile`; it does not create an uncompressed archive on disk. Set
`--xz-threads 1` to use Python's built-in LZMA reader. Keep batches at or above
20,000 rows for the large JSONL dumps to reduce transaction/checkpoint churn.

The current MusicBrainz artist and Discogs artist import processes were started
before these changes. Their in-memory code is unchanged; do not restart them to
pick up the faster path. The options below apply to future runs and resumptions.
Checkpoints remain transactional, so interruption resumes from the last saved
input line/record.

After the MusicBrainz artist import finishes, the existing local-library MBID
allowlist can reduce release-table writes while still streaming the full dump:

```sh
.venv/bin/python src/etl/parse_musicbrainz_releases.py \
  --artist-mbids-file data/processed/release_candidate_artist_mbids.txt
```

Discogs releases can use the same MBID allowlist after the Discogs artist URL
crosswalk has finished importing. The extractor resolves those MBIDs to
Discogs artist IDs and stores only matching releases, labels, and styles:

```sh
.venv/bin/python src/etl/parse_discogs.py --include-releases \
  --artist-mbids-file data/processed/release_candidate_artist_mbids.txt
```

Without an allowlist, Discogs keeps its full-dump behavior. The release parser
still has to stream and decompress each source archive, but filtering avoids
writing unrelated entities and edges to DuckDB.

## Incremental snapshots

The artist importers now keep per-entity SHA-256 fingerprints and batch-sized
change ledgers:

- MusicBrainz: `mb_artist_entity_hashes` and `mb_artist_changes` in
  `music_kb.duckdb`.
- Discogs artists: `discogs_artist_entity_hashes` and `discogs_artist_changes`
  in `discogs_staging.duckdb`.
- Wikidata artists: `wikidata_artist_entity_hashes` and
  `wikidata_artist_changes` in `wikidata_staging.duckdb`.

On the first run against a database with existing normalized artist rows, the
importer seeds a baseline from that database. Later dated snapshots still need
to be streamed once to compare records (a full dump has no change manifest),
but identical artists are skipped and only changed artist rows and their
facets are written. MusicBrainz tag/URL edges and Wikidata claims for a changed
artist are replaced atomically with that artist's new set. MusicBrainz and
Discogs commit entity changes with their batch checkpoint; Wikidata commits
each changed entity, its claims, hash, and change-ledger row together. A restart
can safely replay an uncheckpointed Wikidata entity because its hash is already
consistent with its stored data.

Query the affected entities after an import with, for example:

```sql
SELECT mbid FROM mb_artist_changes WHERE source_key = '<dump-name>:<size>';
SELECT discogs_artist_id FROM discogs_artist_changes WHERE source_key = '<dump-name>:<size>';
SELECT qid FROM wikidata_artist_changes WHERE source_key = '<dump-name>:<size>';
```

The currently running imports were launched before this code was added and are
left untouched. The hash diff applies on the next run. Full snapshots must still
be decompressed and scanned; this avoids redundant database writes and gives
the next merge step a precise changed-entity list, but does not make a 100-GB
snapshot a delta download. `build_master_kb.py` does not yet consume these
change ledgers, and release and label snapshot tables retain their existing
ingestion behavior for now.

## Genre, album, and track profiles

The first entity-profile build uses the local Crate PostgreSQL copy plus the
MusicBrainz artist-tag vocabulary and the 20,000 most-supported Last.fm tags.
It writes validated JSONL to `data/processed/entities/`:

```sh
.venv/bin/python src/merge/build_music_entity_profiles.py
.venv/bin/python src/dataset/build_entity_sft_dataset.py
```

`genre_normalizer.py` maps known aliases to stable canonical IDs, detects
decade phrases, scenes, moods, and sonic terms, and marks uncertain mappings
with confidence/status instead of silently treating every tag as truth. The
catalog also includes parent-genre relationships. Album profiles use release
group IDs for the canonical album and retain release IDs as editions. Track
profiles deduplicate by recording MBID, then a SHA-256 of Chromaprint, then a
local row ID. PostgreSQL records stream in batches; output files are swapped
into place after each JSONL is complete.

The current build produced 11,116 album profiles from 11,806 local album rows,
136,662 deduplicated track profiles, and 75,803 distinct tag analyses. Its
ChatML contains 150,229 training and 8,116 validation examples, including
separate album, track, and mapped-tag normalization tasks. Unmapped tags remain
in the analysis JSONL for review and are excluded from SFT. Profiles use local
genre fields and track audio analysis. Discogs labels/styles and full
MusicBrainz release metadata are not merged into these profiles yet; edition
label/country arrays remain empty until the release import and join step are
available.
