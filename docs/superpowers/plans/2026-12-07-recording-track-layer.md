# Recording layer, signals and prominence: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every catalog, built with or without a Crate library, a track per MusicBrainz recording, plus listens, ratings, links and a 0-100 `prominence` for artists, albums and recordings.

**Architecture:** Widen the release extractor, build `recordings.parquet` and a `signals` table in the merge, load them into SQLite, and serve them through the existing envelope: `profile` unchanged, new data in `meta`. ListenBrainz's statistics dump is a required download stage. Prominence is a weighted mean of per-kind percentile ranks, tuned on a reference set.

**Tech Stack:** Python 3.14, msgspec, DuckDB, PyArrow, SQLite, FastAPI, Pydantic (strict), `zstandard`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-recording-track-layer-design.md`. Read it first; section numbers below are its.

## Global Constraints

- Documentation, code, identifiers, docstrings and messages in English. `from __future__ import annotations`, type hints everywhere, dependencies in `requirements.txt` with version bounds.
- `ArtistProfile`, `AlbumProfile`, `TrackProfile` (`src/dataset/schema.py`) and the metric names in `src/service/metrics.py` do not change. Two new route label values (`/v1/tracks`, `/v1/tracks/batch`) do; the closed set stays closed.
- Streaming only: `tarfile`/zstd line by line, DuckDB for aggregation, Arrow/Parquet batches. No `json.load` of a dump, no `executemany` in DuckDB. Atomic writes: temporary file, then rename.
- Test parsers with tiny fixtures, never with a complete dump. Run `.venv/bin/pytest -q` after every task.
- Never launch an ETL or `make catalog`, never write under `data/`. Real-data checks go to a new directory and need the owner's go-ahead (Tasks 2, 12, 14). Before one: `ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep`; run with `nice -n 19 ionice -c3`.
- Merging, pushing and launching workflows need the owner's express permission.
- Nothing is invented: no evidence means key absent, `null` or `[]`.

## Rulings made while writing this plan

- `external_ids` gets its own small table (`external_ids`), not a row of `signals`: it is a response block, not a number. Task 14 updates the spec's "Storage" paragraph.
- `recordings.prominence` is joined at catalog load from `recordings_prominence.parquet`, so `recordings.parquet` is written once.
- ListenBrainz contributions are extracted raw (one row per user and item) and summed in the merge with DuckDB; the extractor keeps no in-memory dictionary of 36.8M keys.
- The statistics archive was listed in full on 2026-12-07: it holds `artists_*`, `recordings_*`, `releases_*`, `daily_activity_*` and `listening_activity_*`, and no release-group file. Album listens are summed from the recordings' `release_mbid`; `releases_all_time.jsonl` (17.2 GB) is not read. The spec's sentence about it is corrected in the same commit as this plan.

## Review Focus

Inputs the spec implies and no obvious test covers; each has a test in the owning task:

1. A recording whose release credit is Various Artists but whose own credit is a real artist (Task 3).
2. A recording present only on unofficial releases, or whose first artist is `[unknown]` (Task 3).
3. A catalog published before this change, with no `recordings`, `signals` or `external_ids` table, must answer exactly as before (Tasks 5-8).
4. A ratings entry with zero votes, and a library track also in MusicBrainz, must not leak a number or change the library row (Tasks 6, 9).
5. A truncated or missing ListenBrainz archive stops the update; a listing with unknown MBIDs ignores them (Task 12).

---

### Task 1: Widen the release extractor

**Files:**
- Modify: `src/etl/extract_mb_releases.py`
- Test: `tests/etl/test_extract_mb_releases.py`

**Interfaces:**
- Produces: `tracks` table with the old two columns plus `medium_position` int32, `position` int32, `track_title`, `recording_title`, `length_ms` int64, `artist_credit_name`, `artist_mbid`, `work_mbid`, `tags_json` (all nullable). `tags_json` is a JSON list of `[name, count, is_genre]` merging the recording's `tags` and `genres`. `artist_credit_name` joins each credit's `name + joinphrase`, from the recording's credit, else the track's. `artist_mbid` is the first credited artist's id. `work_mbid` is the first `performance` relation's work id. `RECORDING_COLUMNS: tuple[str, ...]` names the added columns. `run(dump, root, batch_records, xz_threads, max_records: int | None = None)`; `--max-records N` on the CLI stops after N records (for scratch snapshots only).
- Consumes: nothing new.

- [ ] **Step 1: Write failing tests.** In `tests/etl/test_extract_mb_releases.py` add `test_tracks_carry_title_position_length_and_credit`, `test_recording_credit_wins_over_release_credit` (release credit Various Artists, recording credit a real artist), `test_track_without_credit_or_length_keeps_nulls`, `test_media_positions_and_track_positions_are_the_dump_ones`, `test_tags_and_genres_merge_into_tags_json`, `test_work_mbid_is_the_first_performance_relation`, `test_max_records_stops_early`. Update the two existing assertions that expect a two-column `tracks` row.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/etl/test_extract_mb_releases.py -q`. Expected: the new tests FAIL, the updated ones FAIL on missing columns.
- [ ] **Step 3: Implement** the `msgspec` structs (`Recording`, `ArtistCredit`, `Relation`) and the extra `convert` columns, `RECORDING_COLUMNS`, and `max_records` with `itertools.islice` over the record iterator.
- [ ] **Step 4: Run** the same command. Expected: all PASS. Then `.venv/bin/pytest -q`: no regressions (the merge tests build `tracks` rows through `tests/merge/conftest.py`; give its helper the new columns as `None`).
- [ ] **Step 5: Commit** `feat: extract the recording details of every release track`.

### Task 2: R0, measure the table on a sample (gate)

**Files:** none committed; the script is throwaway in the scratchpad.

**Interfaces:** none; the output is two numbers in the ledger.

- [ ] **Step 1: Get the owner's go-ahead** to extract 1,000,000 records of `data/release.tar.xz` into a new scratch snapshot directory, then check no ETL runs.
- [ ] **Step 2: Extract** `nice -n 19 ionice -c3 .venv/bin/python -m src.etl.extract_mb_releases --snapshot-dir <scratch> --max-records 1000000` and record its wall time.
- [ ] **Step 3: Load** the sample into a SQLite file with the `recordings` DDL of the spec (section 4) and index; record file size and rows. Project linearly to 36,793,645 recordings.
- [ ] **Step 4: Decide.** If the projected table plus index exceeds 10 GB (a proposed budget), stop and rework the keys (16-byte blob, narrower index) before Task 5, as a ledgered ruling. Otherwise record "R0 passed" with both numbers, and replace the spec's "4 to 8 GB" estimate with them.

### Task 3: Build the recordings

**Files:**
- Create: `src/merge/recordings.py`
- Test: `tests/merge/test_recordings.py` (fixtures in `tests/merge/conftest.py`)

**Interfaces:**
- Consumes: Task 1's `tracks` columns; `mb_release.releases` (`status`, `date`, `rg_mbid`, `track_count`), `mb_release_group.release_groups.title`, `mb_artist.artists`; `src.merge.evidence._placeholders`, `_register`, `MEMORY_LIMIT`, `THREADS`; `src.merge.albums.EDITION_SORT_KEY`; the album genre rule `src.merge.facets.pick_genres` (read its signature first).
- Produces:
  - `OUTPUT_COLUMNS` of the merge: `recording_mbid, artist_mbid, title, title_norm, release_mbid, rg_mbid, track_number, disc_number, length_ms, genres_json, appearances`.
  - `has_recording_details(root: Path) -> bool`: true when `mb_release` is complete and its `tracks` parts carry `recording_title`.
  - `iter_recordings(root: Path, work: Path, taxonomy: Taxonomy) -> Iterator[dict]`, rows keyed as above, sliced under the memory limit.
  - `class RecordingCounts(TypedDict)` with `recordings`, `recordings_with_album`, `recordings_with_duration`, `recordings_dropped_no_artist`, `recordings_dropped_no_title`; `last_counts(work) -> RecordingCounts` read after iteration.

- [ ] **Step 1: Write failing tests** (tiny Parquet snapshots): `test_one_row_per_recording_on_an_official_release`, `test_the_oldest_official_release_is_the_representative`, `test_unofficial_only_recording_is_absent`, `test_recording_credit_beats_various_artists_release_credit`, `test_placeholder_first_artist_drops_the_row_and_counts_it`, `test_artist_unknown_to_mb_artist_drops_the_row`, `test_recording_without_title_is_dropped`, `test_appearances_count_release_groups_not_editions`, `test_partial_dates_sort_as_the_end_of_their_period`, `test_genres_come_only_from_the_recordings_own_tags`, `test_snapshot_without_recording_details_gives_no_rows`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/merge/test_recordings.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the module in DuckDB: filter official releases, join tracks, pick the representative with `row_number()` over `(edition_sort_key(date), track_count > 0 DESC, release_mbid)`, count `DISTINCT rg_mbid` for `appearances`, take title/credit from the recording, `title_norm = normalize_name(title)` in Python after the slice, genres through the album rule. Slice by a hash of `recording_mbid` as `albums.py` slices release groups.
- [ ] **Step 4: Run** the tests. Expected: PASS. Run the suite.
- [ ] **Step 5: Commit** `feat: build one profile row per MusicBrainz recording`.

### Task 4: Write them to the canonical directory

**Files:**
- Modify: `src/merge/build_canonical.py`
- Test: `tests/merge/test_canonical_recordings.py`

**Interfaces:**
- Consumes: Task 3. Produces: `RECORDINGS` Arrow schema in `build_canonical`; `recordings.parquet` in `canonical/`; manifest keys `recordings`, `recordings_with_album`, `recordings_with_duration`, `recordings_dropped_no_artist`, `recordings_dropped_no_title`; `missing_sources` lists `mb_release_recording_details` when Task 3's check fails.

- [ ] **Step 1: Failing tests** modelled on `tests/merge/test_canonical_labels.py`: `test_canonical_writes_recordings_and_counts_them`, `test_manifest_declares_the_recordings`, `test_old_snapshot_writes_no_recordings_and_says_so`, `test_a_library_free_canonical_still_has_recordings`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** `_write_recordings(root, out, taxonomy) -> dict[str, int]` beside `_write_tracks`, batches of `BATCH`, temporary file then rename, called from `run`.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: publish recordings in the canonical directory`.

### Task 5: Load them into the catalog

**Files:**
- Modify: `src/catalog/build.py`, `src/catalog/coverage.py`
- Test: `tests/catalog/test_build.py`, `tests/catalog/test_coverage.py`

**Interfaces:**
- Consumes: Task 4's file and manifest. Produces: the `recordings` table and `recordings_artist` index of the spec; `recordings.prominence INTEGER` (NULL until Task 13); `meta.recordings`; CLI `--min-recordings` (default 20_000_000; `0` allows none); counts `recordings`, `recordings_with_album`, `recordings_with_duration` in the stored coverage, with the same regression rule as albums.

- [ ] **Step 1: Failing tests:** `test_a_catalog_built_without_a_library_has_recordings`, `test_min_recordings_stops_a_truncated_build`, `test_min_recordings_zero_allows_a_catalog_without_recordings`, `test_coverage_regression_on_recordings_refuses_publication`, `test_an_old_canonical_without_recordings_builds_with_the_table_empty`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/catalog -q`. Expected: FAIL.
- [ ] **Step 3: Implement** a `_load_recordings` loader batch by batch (not an `OPTIONAL_TABLES` entry: there is no `profile_json`), `WITHOUT ROWID`, index created after loading, `meta`, argparse, coverage.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: load recordings into the catalog`.

### Task 6: Serve a recording as a track

**Files:**
- Modify: `src/service/resolve.py`, `src/service/app.py`
- Test: `tests/service/test_recordings_api.py`

**Interfaces:**
- Consumes: Task 5. Produces: `track_from_recording(db, row) -> dict` (a `TrackProfile` validated with `TrackProfile.model_validate`, `audio` all `None`, moods `[]`, `confidence` from `track_confidence`); `get_track` falls back to `recordings` after `tracks`; `meta.facets` with `release_group_mbid` sourced `musicbrainz_release`; `meta.facet_values` through `facets.for_track` when available; `/v1/health` adds `recordings` (0 when the table is absent).

- [ ] **Step 1: Failing tests:** `test_a_recording_mbid_resolves_to_a_valid_track_profile`, `test_a_library_track_is_served_unchanged_when_the_recording_is_also_known`, `test_a_library_track_without_mbid_is_unaffected`, `test_unknown_recording_is_404`, `test_catalog_without_the_recordings_table_answers_as_before`, `test_health_counts_recordings`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** reading the artist name and album title from `artists` and `albums` by `artist_mbid`/`rg_mbid`. The profile's `artist` is the artist's catalog name; storing the credited string would add a column, so only add it if Task 2 shows the size is acceptable, and ledger the choice.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: serve MusicBrainz recordings as tracks`.

### Task 7: Find a track by artist and title, and a batch

**Files:**
- Modify: `src/service/resolve.py`, `src/service/batch.py`, `src/service/app.py`, `README.md` (API table, "Metrics" route list)
- Test: `tests/service/test_recordings_api.py`, `tests/service/test_batch.py`, `tests/service/test_metrics.py`

**Interfaces:**
- Produces: `find_track(db, artist_id: str, title: str) -> dict` (`found` with one match, `ambiguous` with up to 10 `alternatives` of `{id, title, album, first_date}`, `not_found`); `TrackItem(id: str | None, artist: str | None, title: str | None)` valid when `id` or both others are set; `tracks(db, items) -> dict`; routes `GET /v1/tracks?artist=&q=` and `POST /v1/tracks/batch` (max 200).

- [ ] **Step 1: Failing tests:** `test_one_exact_title_is_found`, `test_two_recordings_with_one_title_are_ambiguous`, `test_an_approximate_title_is_never_found`, `test_batch_answers_in_order_with_misses`, `test_batch_rejects_an_item_with_neither_id_nor_artist_and_title`, `test_new_routes_are_labelled_by_template`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** with `title_norm` and `recordings_artist`; mirror `find_album` and `batch.albums`.
- [ ] **Step 4: Run** tests and suite; update the README's API table and the metrics route list in the same commit.
- [ ] **Step 5: Commit** `feat: find tracks by artist and title, and in batch`.

### Task 8: Signals plumbing and the signals computed in the catalog

**Files:**
- Create: `src/merge/signals.py`, `src/service/signals.py`
- Modify: `src/merge/build_canonical.py`, `src/catalog/build.py`, `src/service/resolve.py`
- Test: `tests/merge/test_signals.py`, `tests/service/test_signals_api.py`

**Interfaces:**
- Produces: `src/merge/signals.py::write_signals(root: Path, out: Path) -> dict[str, int]` writing `signals.parquet (kind, mbid, signals_json)` and `external_ids.parquet (mbid, ids_json)`; `src/service/signals.py::signals_for(db, kind: Literal["artist","album","recording"], key: str) -> dict[str, dict] | None` and `external_ids_for(db, mbid: str) -> dict | None`; `meta.signals` and `meta.external_ids` added to artist, album and track entries only when present; tables `signals(kind, mbid, signals_json, PRIMARY KEY(kind, mbid)) WITHOUT ROWID` and `external_ids(mbid PRIMARY KEY, ids_json) WITHOUT ROWID`. First signals: `editions` and `countries` (from the album profiles), `discogs_versions` (Discogs releases per master, through `mb_release_group.links.discogs_master_id`), `appearances` (recordings).
- Signal object shapes are those of the spec's "Response shapes" table.

- [ ] **Step 1: Failing tests:** `test_editions_and_countries_come_from_the_album_profile`, `test_discogs_versions_count_releases_of_the_master`, `test_a_signal_with_no_evidence_is_absent_not_zero`, `test_meta_signals_absent_when_the_entity_has_none`, `test_catalog_without_the_signals_tables_answers_as_before`, `test_appearances_ride_on_the_recording_row`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the merge module, loader and service helpers; every response path (`_entry`, `track_from_recording`) calls `signals_for` once.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: carry signals in the catalog and serve them in meta`.

### Task 9: MusicBrainz ratings and external links

**Files:**
- Modify: `src/etl/extract_mb_artists.py`, `src/etl/extract_mb_release_groups.py`, `src/merge/signals.py`
- Test: `tests/etl/test_extract_mb_artists.py`, `tests/etl/test_extract_mb_release_groups.py`, `tests/merge/test_signals.py`

**Interfaces:**
- Produces: `artists` gets `rating_value` double and `rating_votes` int64; `release_groups` the same; `links` already holds `(mbid, kind, external_id)`: read which kinds it keeps first and extend it to `streaming`, `allmusic`, `lastfm`, `songkick`, `imdb`, `official_homepage`; `ipis`/`isnis` as kinds `ipi`, `isni`. `rating` signal `{"value", "votes", "source": "musicbrainz"}`; `external_ids` per the spec.

- [ ] **Step 1: Failing tests:** `test_rating_is_kept_with_its_votes`, `test_a_rating_with_zero_votes_gives_no_signal`, `test_streaming_links_become_external_ids`, `test_several_values_of_one_kind_become_a_list`, `test_isni_and_ipi_are_external_ids`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the extractor columns (new optional columns; old snapshots without them give no signal, as in Task 4) and the merge.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: extract MusicBrainz ratings and external links`.

### Task 10: Wikidata sitelinks

**Files:**
- Modify: `src/etl/extract_wikidata.py`, `src/merge/signals.py`
- Test: `tests/etl/test_extract_wikidata.py`, `tests/merge/test_signals.py`

**Interfaces:**
- Produces: a `sitelinks` int64 column on the `artists` table of `wikidata_artist`; the same count for entities carrying P436 (release group) and P4404 (recording), in a `kind` column. Read the file's two-pass structure first and keep it. `sitelinks` signal `{"value", "source": "wikidata"}`.

- [ ] **Step 1: Failing tests:** `test_sitelinks_are_counted_per_entity`, `test_an_entity_without_sitelinks_has_none`, `test_a_release_group_entity_is_kept_through_p436`, `test_a_recording_entity_is_kept_through_p4404`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** If the first pass cannot cheaply keep P436 and P4404 entities, ledger a ruling and ship artists only; the albums and recordings part moves to a follow-up.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: extract Wikidata sitelink counts`.

### Task 11: MusicBrainz work and event dumps

**Files:**
- Modify: `src/update/sources.py`, `src/update/run.py`, `src/merge/signals.py`
- Create: `src/etl/extract_mb_works.py`, `src/etl/extract_mb_events.py`
- Test: `tests/update/test_sources.py`, `tests/etl/test_extract_mb_works.py`, `tests/etl/test_extract_mb_events.py`, `tests/merge/test_signals.py`

**Interfaces:**
- Consumes: `work_mbid` of Task 1. Produces: `MUSICBRAINZ_ARCHIVES` gains `work`, `event` (both are in the listed `SHA256SUMS`); sources `mb_work` (`works(work_mbid, recording_count)`) and `mb_event` (`event_performers(event_mbid, artist_mbid)`); extractors registered in `EXTRACTORS`; signals `recordings_of_work` (recording) and `events` (artist, distinct events).

- [ ] **Step 1: Failing tests:** `test_the_musicbrainz_release_lists_work_and_event`, `test_a_work_counts_its_recordings`, `test_an_event_lists_its_main_performers`, `test_recordings_of_work_goes_to_each_recording_of_the_work`, `test_events_count_distinct_events_per_artist`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** both extractors with `msgspec` structs and `SnapshotWriter`; add the two names to `MUSICBRAINZ_ARCHIVES` and the extractor list.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: extract MusicBrainz works and events`.

### Task 12: ListenBrainz, a required stage

**Files:**
- Modify: `src/update/sources.py`, `src/update/run.py`, `src/etl/streaming_tar.py`, `requirements.txt`, `src/merge/signals.py`
- Create: `src/etl/extract_listenbrainz.py`
- Test: `tests/update/test_sources.py`, `tests/update/test_pipeline.py`, `tests/etl/test_streaming_tar.py`, `tests/etl/test_extract_listenbrainz.py`, `tests/merge/test_signals.py`

**Interfaces:**
- Produces:
  - `sources.listenbrainz(fetch) -> Release | None`: reads `fullexport/`, takes the newest `listenbrainz-dump-<n>-<yyyymmdd>-<hhmmss>-full/` directory, and its `listenbrainz-statistics-dump-<yyyymmdd>-<hhmmss>.tar.zst`, checking it against its `.sha256` file (a bare digest or `<digest> <name>`); `discover_all` returns it under `"listenbrainz"`.
  - `streaming_tar.iter_jsonl_member_zstd(path, member_suffix: str, *, start_after=0, on_error=None, decode=None)` over `zstandard` + `tarfile` in stream mode, matching a member by suffix.
  - `extract_listenbrainz` with sources `lb_artist` (member `statistics/artists_all_time.jsonl`) and `lb_recording` (`statistics/recordings_all_time.jsonl`): rows `(user_id, artist_mbid, listen_count)` and `(user_id, recording_mbid, release_mbid, listen_count)`.
  - Merge: `listens` and `listeners` (distinct users) per artist, recording and, through each item's `release_mbid` and the release to group map, album. Items without an MBID are skipped; a user listing an item twice counts once as a listener.
  - `make check` counts the archive's `Content-Length` in its required disk.

- [ ] **Step 1: Read** `src/update/download.py` and `src/update/pipeline.py` to see how a dump is downloaded, verified and listed in `make check`; follow them.
- [ ] **Step 2: Failing tests:** `test_the_newest_full_export_is_chosen`, `test_a_bare_digest_file_verifies_the_archive`, `test_no_listenbrainz_dump_is_none`, `test_zstd_member_is_read_by_suffix_and_resumes`, `test_artists_and_recordings_become_contribution_rows`, `test_items_without_an_mbid_are_skipped`, `test_listens_sum_and_listeners_count_users`, `test_album_listens_go_through_the_release_group_map`, `test_a_missing_or_truncated_archive_stops_the_update`, `test_check_counts_the_archive_in_the_required_disk`, `test_a_catalog_built_with_no_library_still_gets_listens`.
- [ ] **Step 3: Run** them. Expected: FAIL.
- [ ] **Step 4: Implement**, add `zstandard>=0.23,<1` to `requirements.txt`, register the extractor and the `download:listenbrainz` stage.
- [ ] **Step 5: Run** tests and suite. Expected: PASS.
- [ ] **Step 6: With the owner's go-ahead,** extract `lb_artist` and `lb_recording` from the real archive into a scratch directory (free disk first: it was 114 GB on 2026-12-07), record wall time, rows and Parquet size in the ledger, and spot-check three known artists' `listens`.
- [ ] **Step 7: Commit** `feat: add ListenBrainz listens as a required source`.

### Task 13: Prominence

**Files:**
- Create: `src/merge/prominence.py`, `src/merge/prominence_weights.toml`, `src/eval/prominence_report.py`, `eval/prominence_pairs.toml` (owner's, a stub with two commented example pairs until then)
- Modify: `src/merge/build_canonical.py`, `src/catalog/build.py`
- Test: `tests/merge/test_prominence.py`, `tests/eval/test_prominence_report.py`

**Interfaces:**
- Produces:
  - `percentile_ranks(values: Mapping[str, float]) -> dict[str, float]` (0..1, ties share a rank).
  - `prominence(signals: Mapping[str, float], weights: Mapping[str, float], ranks: Mapping[str, Mapping[str, float]]) -> tuple[int, list[str]] | None`: weighted mean of available percentiles scaled to 0-100, with the `basis` names, `None` below two independent signals.
  - `write_prominence(root, out) -> dict[str, int]`: adds `prominence` to artist and album `signals` rows (with `basis` and `coverage`) and writes `recordings_prominence.parquet (recording_mbid, prominence)`; a recording inherits its album's and artist's prominence as signals.
  - `prominence_report.py --pairs --catalog` prints the share of pairs ordered correctly and exits non-zero below `--threshold` (default 0.90, to be confirmed).
  - The catalog loader of Task 5 joins `recordings_prominence.parquet` when present.

- [ ] **Step 1: Failing tests:** `test_ties_share_a_rank`, `test_fewer_than_two_signals_gives_none`, `test_a_heavy_tail_does_not_dominate`, `test_basis_and_coverage_name_the_signals_used`, `test_a_recording_inherits_from_its_album_and_artist`, `test_the_report_counts_ordered_pairs`, `test_the_report_fails_below_the_threshold`, `test_the_catalog_joins_recording_prominence`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** Weights start equal; a small `fit` helper in the report module grid-searches weights on the pairs file and writes `prominence_weights.toml`.
- [ ] **Step 4: Run** tests and suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: compute an estimated prominence from the signals`. Publishing it stays blocked until the owner supplies `eval/prominence_pairs.toml` and the report passes.

### Task 14: Documentation, then the real rebuild

**Files:**
- Modify: `README.md`, `deploy/README.md`, `docs/superpowers/specs/2026-12-03-music-catalog-service-design.md` (sections 5, 7, 14), `docs/superpowers/specs/2026-12-07-recording-track-layer-design.md` (Storage: `external_ids` table), `Makefile` help text if stages are named there
- Follow-up outside this repo: `docs/technical/crate-brain.md` in Crate (a PR there, never direct to main)

- [ ] **Step 1: Update the docs.** The "Library is optional" section no longer lists tracks as library-only; the API table, health fields, the disk figure of "Your first catalog" (add the 25 GB archive and the measured sizes), the new signals and `external_ids`, and the Metrics route list.
- [ ] **Step 2: Run** `.venv/bin/pytest -q` and `make -n catalog`. Expected: PASS, and the dry run lists the new download and extraction stages.
- [ ] **Step 3: With the owner's permission,** run `make catalog` end to end into a new data directory, record time, size and coverage as measured, and show real responses (a famous artist, an album, a track from MusicBrainz only, and one with listens) before anything is pushed or uploaded.
- [ ] **Step 4: Commit** `docs: describe the recording layer, signals and ListenBrainz`.
