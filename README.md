# crate-brain

Precomputed music catalog: given an artist, return in milliseconds and without a GPU a
JSON with its cultural, historical and acoustic facets. It also serves album profiles
and profiles of the local library's tracks. It aims to cover everything the available
open sources allow, not just that library.

> **Status (2026-12-04): first real update completed; catalog in service locally
> `2026-12-04-2`.** There are extractors, merge, SQLite catalog and local API for
> artists, albums, library tracks and tags. Labels come from releases, and
> memory, latency (measured on `2026-12-03-5`) and the rebuild in under
> 12 h meet their target. Precision is still unmeasured and only one scene definition
> is reviewed. The `crate-brain` part of phase 2b (batch routes, image,
> update and publishing) is implemented; **not deployed, no timer installed
> and without the Crate part**. See "First real update (2026-12-04)". Design:
> [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](docs/superpowers/specs/2026-12-03-music-catalog-service-design.md);
> phase 2 plan:
> [`docs/superpowers/plans/2026-12-03-catalog-phase-2.md`](docs/superpowers/plans/2026-12-03-catalog-phase-2.md).
>
> **Featured labels and facets (2026-12-05):** implemented and tested; 77 labels
> validated as an initial sample. **The served catalog includes none of this**: it
> must be rebuilt, with permission. See "Featured labels" and "Facets". Design:
> [`docs/superpowers/specs/2026-12-05-facets-and-labels-design.md`](docs/superpowers/specs/2026-12-05-facets-and-labels-design.md).

The project started as an SFT/QLoRA pipeline for a small model (Qwen 2.5 3B).
A model that memorizes artists tends to invent data, is slow on CPU and has to be
retrained to be updated, so that path is parked.

## Your first catalog

You need neither Crate nor Postgres nor any library: the catalog is built from the public
MusicBrainz, Discogs and Wikidata dumps alone.

```sh
make setup      # creates .venv and installs the dependencies
make check      # reports what would be downloaded and the free disk space; downloads nothing
make catalog    # downloads, extracts, merges and builds data/processed/catalog/catalog.sqlite
make serve      # serves it on http://127.0.0.1:8077
```

What to expect: about 145 GB of dumps to download (Wikidata alone is 104 GB), about
200 GB on disk with the derived files, and several hours (Wikidata's extraction takes
about 1 h on all cores). `make catalog` is one resumable command: if it fails, run
`.venv/bin/python -m src.update.run --resume YYYY-MM-DD`. It publishes nothing and sends
nothing anywhere; `make help` lists every target, and `DATA=/big/disk` moves the data
directory. Be aware that it **permanently replaces the previous dumps in `data/` once the
new ones pass their checksum** and keeps only the two newest automatic snapshots (see
"Updating with new dumps").

## The Crate library is optional

crate-brain aims to be a very large, curated brain of the music industry, not a mirror of
one Crate instance. A Crate library (a PostgreSQL copy of its database) only does three
things, and none is needed to build or serve a catalog:

- it marks the artists it holds with `local_priority`, a tie-breaker when several artists
  match a name;
- it adds the **library tracks** (`TrackProfile`): without a library the catalog has no
  tracks;
- it adds local evidence: genres, an origin country, and the Bliss vectors that feed
  `sonic_peers`.

`--library` (or `CRATE_BRAIN_LIBRARY`, `make catalog LIBRARY=...`) says how the update
command treats it:

| Mode | Behavior |
|---|---|
| `off` | Never read it and carry none over. The Makefile default. |
| `auto` | The command default: use it when its database answers, otherwise reuse the copy in the previous snapshot, otherwise go on without it. |
| `required` | As `auto`, but stop when there is no library at all. Use it on the machine whose catalog must keep its tracks, so a stopped database cannot silently drop them. |

`--no-library` is the same as `--library off`.

What still depends on a library today: track profiles, `sonic_peers`, local genre evidence
and name-based identity for library artists without an MBID. A track layer built from
MusicBrainz recordings, and acoustic similarity that does not need a library, are not
built yet; they would be architecture changes and need an approved design first.

## Artist profile

Defined in [`src/dataset/schema.py`](src/dataset/schema.py). What is unknown is `null`
or `[]`.

```json
{
  "artist": "string",
  "origin": { "city": null, "country": null },
  "era": { "active_decades": [], "peak_era": null },
  "genres": [],
  "scene": [],
  "labels": [],
  "language": null,
  "mood": [],
  "rhythm": { "tempo_profile": null, "feel": [] },
  "sonic_traits": [],
  "sonic_peers": []
}
```

`sonic_peers` are up to 5 nearby artists by cosine similarity of Bliss vectors,
computed over the local library. The album and track profiles (`AlbumProfile` and
`TrackProfile`) are in the same file.

## Architecture

```
dumps + local Postgres → Parquet per source → merge by MBID → catalog.sqlite → API
```

`artist_mbid` is the canonical key. Models are used, at most, offline
(for example, to classify tags), never to invent facets when answering.

## Sources

In `./data` (about 202 GB with the derivatives on 2026-12-04, per `du -sh --si`), outside
version control. "In the catalog" refers to the published one.

| File | Approx. size | Status |
|---|---:|---|
| `artist.tar.xz` (MusicBrainz) | 1.8 GB | in the catalog |
| `release.tar.xz` | 23.6 GB | in the catalog |
| `release-group.tar.xz` | 1.3 GB | in the catalog |
| `label.tar.xz` | 0.2 GB | in the catalog |
| `work.tar.xz`, `event.tar.xz` | not measured yet | in the catalog (signals only: recordings per work, events per artist) |
| `place.tar.xz` | 0.2 GB | no new extractor (old importer only) |
| `discogs_20261201_artists.xml.gz` | 0.5 GB | in the catalog |
| `discogs_20261201_labels.xml.gz` | 0.1 GB | not extracted: each release already carries the label name and ID |
| `discogs_20261201_masters.xml.gz` | 0.6 GB | in the catalog |
| `discogs_20261201_releases.xml.gz` | 11.4 GB | in the catalog |
| `latest-all.json.bz2` (Wikidata) | 104 GB | in the catalog |
| `listenbrainz-statistics.tar.zst` (ListenBrainz) | 25 GB (`Content-Length` on 2026-12-07) | in the catalog (required: listens and listeners of artists, recordings and albums) |
| `lastfm_tags.db` + `lastfm_subset.zip` | 0.6 GB | phase 4 (old importer only) |
| `lastfm_similars.db` | 4.1 GB | unused |

The optional local library (see "The Crate library is optional") is a PostgreSQL copy of
the Crate database; in the author's setup it holds 1,141 artists
(1,080 with MBID, 1,079 distinct), 11,806 albums and 146,121 tracks, of them 145,979
with a 20-dimension `bliss_vector` and 119,160 with an acoustic fingerprint. Tracks do not
have `artist_mbid`: the artist is reached through the album or by name.

## Possible coverage

Measured on 2026-12-03 over 3,054,843 MusicBrainz artists, with unnormalized tags:

| Sources | Artists with genres or tags |
|---|---:|
| Artist tags | 274,886 |
| + `release-group` | 621,667 |
| + Discogs `masters` styles | 757,475 |

## Layout

```
src/etl/            extractors per source, snapshots and acoustic aggregation
src/merge/          taxonomy, featured labels and scenes, evidence by MBID, facet
                    rules and canonical tables
src/catalog/        building, validation and publishing of catalog.sqlite
src/service/        name resolution, album and track queries, facets,
                    navigation by label and scene, and local API
src/eval/           coverage, resolution, latency, precision and reports on scenes and
                    labels
src/common/         shared utilities
src/update/         verified download of dumps and resumable update
src/publish/        sending the catalog to the server and activating it there
deploy/             example compose, monthly timer and instructions
src/dataset/        Pydantic contract and ChatML generation (parked path)
src/distillation/   pilot with Gemini (prepared, not launched)
tests/              tests with synthetic dumps
eval/               hand-verified reference set
docs/superpowers/   designs and plans
data/               dumps
data/processed/     old snapshots, catalog, DuckDB and Postgres dump
docker-compose.yml  local Postgres with pgvector
```

## Getting started

Requires Python 3.14 (the version used so far) and the `xz` utility. `make setup` does the
rest; to do it by hand:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Docker and Postgres are needed only for the optional local library (see "The Crate library
is optional"):

```sh
docker compose up -d
```

The file `data/processed/crate-prod.dump` is mounted in the container. To restore it
into an empty database:

```sh
docker exec crate-brain-postgres pg_restore --jobs=4 --no-owner --no-privileges \
  --exit-on-error -U crate_local -d crate /tmp/crate-prod.dump
```

Postgres listens only on `127.0.0.1:55439`. The credentials in `docker-compose.yml`
are for local development only. The scripts that read Postgres accept `--dsn`;
some also read `CRATE_DATABASE_URL`.

The tests need neither the dumps nor Postgres:

```sh
.venv/bin/pytest -q
```

## Building and serving the catalog

From the root. Each extractor writes Parquet into the snapshot directory, can be
interrupted and resumes from its manifest. The exception is `extract_local_library`, which
does not resume: each run writes into a subdirectory of `local_library/` and only on
finishing replaces the manifest and deletes the previous parts; if it fails, the
previous extraction is left intact (a killed process leaves its subdirectory uncited, which can be
deleted). With other imports active, prefix `nice -n 19 ionice -c3`.

```sh
S=data/processed/snapshots/YYYY-MM-DD
.venv/bin/python -m src.etl.extract_mb_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_release_groups --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_releases --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_labels --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_masters --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_releases --snapshot-dir $S
.venv/bin/python -m src.etl.extract_wikidata --snapshot-dir $S        # ~1 h, uses all cores
.venv/bin/python -m src.etl.extract_local_library --snapshot-dir $S   # needs Postgres
.venv/bin/python -m src.merge.build_canonical --snapshot-dir $S
# WARNING: publishes to data/processed/catalog/ and DELETES old versions. Rehearse first
# (see "Rehearsal before publishing").
.venv/bin/python -m src.catalog.build --canonical $S/canonical
.venv/bin/python -m src.service.app                                    # 127.0.0.1:8077
```

The catalog is published in `data/processed/catalog/`; `catalog.sqlite` points to the
latest valid version and the API picks it up without restarting. A candidate that does not pass the
SQLite integrity check, the counts or the control cases is not published
and nothing is deleted. Nor is it built if a non-empty facet of an artist, an album or a
track has no source.

Options of `src.catalog.build`, in addition to `--canonical` (required):

| Option | Default | Effect |
|---|---|---|
| `--out-dir` | `data/processed/catalog` | directory where it is published and, afterwards, pruned |
| `--min-artists` | 3000000 | with fewer artists loaded it is not published |
| `--min-albums` | 4000000 | with fewer albums loaded nothing is published or deleted; `0` allows deliberately publishing a canonical without albums |
| `--keep-previous` | 2 | previous versions kept when publishing; the rest **are deleted**. Does not accept negatives |
| `--baseline` | the one served in `--out-dir` | catalog that coverage is compared against |
| `--no-baseline` | | publishes without comparing |
| `--allow-drop` | | facet (`table.facet`, e.g. `artists.scene`) that is allowed to drop; repeatable |

Nothing is published, and nothing is deleted, if a facet that the reference catalog gave to 1,000
entities or more drops by more than 2%. Each catalog's coverage is stored in `meta`
(`coverage`); that of one prior to this check is measured by reading its tables, which
lengthens the first build. In a rehearsal with an empty `--out-dir` there is no reference.

### Rehearsal before publishing

Building with `--out-dir` pointing to a new, empty directory publishes there and deletes
nothing outside it: `data/processed/catalog/` stays as it was. The canonical is only read.
Check the free space first (the 2026-12-04 version takes up 8.45 GB) and afterwards
delete the rehearsal directory by hand, with the user's permission if it is under `data/`.

First terminal (builds the rehearsal and serves it):

```sh
S=data/processed/snapshots/YYYY-MM-DD      # with canonical/ already built
R=data/processed/rehearsal-YYYY-MM-DD      # new and empty
.venv/bin/python -m src.catalog.build --canonical $S/canonical --out-dir $R
.venv/bin/python -m src.service.app --catalog $R/catalog.sqlite --port 8078 \
  --miss-log $R/misses.jsonl
```

Second terminal, where `$R` is not defined (needs Postgres):

```sh
.venv/bin/python -m src.eval.run_eval --url http://127.0.0.1:8078 \
  --catalog data/processed/rehearsal-YYYY-MM-DD/catalog.sqlite
```

Stop the rehearsal API (Ctrl+C in the first terminal) before publishing or reusing
port 8078: if it is still running, the next instance cannot open the port and
queries would keep going to the rehearsal catalog.

If the rehearsal is good, publish **only once** with the command without `--out-dir`. Repeating the
build over the same canonical counts as a new version (suffix `-N`) and prunes
again: with the default value, three publications in a row leave only versions of
that canonical (except those with a later date). To avoid losing previous versions, raise
`--keep-previous`.

### Evaluating

The evaluation also asks for things the catalog does not have. So that those failures do not enter
the real log of uncovered queries, serve the catalog you are going to measure on a
separate instance with its own `--miss-log`:

```sh
.venv/bin/python -m src.service.app --port 8078 \
  --miss-log data/processed/service/eval-misses.jsonl
.venv/bin/python -m src.eval.run_eval --url http://127.0.0.1:8078      # in another terminal
```

### Tables and publishing

Besides `artists`, `names`, `names_fts`, `vocabulary` and `meta`, the catalog has:

| Table | Columns | Indexes |
|---|---|---|
| `albums` | `rg_mbid` (key), `artist_mbid`, `title_norm`, `first_date`, `official`, `profile_json`, `facets_json` | `rg_mbid`; `artist_mbid` + order by date; `title_norm` + `artist_mbid` + order by date |
| `tracks` | `entity_id` (key), `recording_mbid`, `artist_key`, `title_norm`, `profile_json`, `facets_json` | `entity_id`; `recording_mbid` |
| `featured_labels` | `slug` (key), `name`, aliases, MBIDs, Discogs IDs, `tag_match`, `takes_genre`, records by role and artists | `slug` |
| `album_labels` | `rg_mbid` + `slug` (key), `artist_mbid`, `label_mbid`, `role`, `confidence`, sources, first year, editions of that year with the label and totals, countries | `slug` + `role` + `rg_mbid`; `artist_mbid` |
| `release_years` | `release_mbid` (key), `rg_mbid`, `year`, `first_year`: dated official editions | `release_mbid` |
| `scenes` | `slug` (key), `name`, `first_year`, `last_year` (only the reviewed ones), `artists` | `slug` |
| `scene_artists` | `slug` + `mbid` (key) | `slug` + `mbid` |

`artists` also gains the column `principal_decades`. Catalogs built with this
code no longer have the `labels` table of labels for tags.

A canonical directory without `albums.parquet` or `tracks.parquet` (prior to phase 2) is
loaded with the table empty; without albums, the command only publishes it with `--min-albums 0`. If
its `manifest.json` declares albums, tracks, record–label relations or edition years,
the number loaded has to match: a missing or truncated file is not published. A
canonical prior to featured labels leaves those tables empty.

**Publishing irreversibly deletes the old versions:** the newly published one remains and,
by default (`--keep-previous`), the two previous ones, ordered by catalog date and
numeric suffix (`-10` is later than `-2`). The one in service (the one `catalog.sqlite`
pointed to) is never deleted in that publication: if it is not among the kept ones, for
example after going back to an old version or when publishing an earlier date, it is kept
in addition to them. Only
`catalog-YYYY-MM-DD[-N].sqlite` files are deleted; those of a snapshot whose directory is not
named like a date accumulate.

A snapshot whose `mb_artist` was extracted without the `begin_area_iso` column can no longer be
merged (`build_canonical` fails when reading it) and the extractor considers it complete: `mb_artist`
has to be extracted into a new snapshot directory.

Likewise, an `mb_release_group` extracted before it stored `title` and the table
`links` (Discogs masters) is considered complete and does not gain them: it too has to be extracted
into a new snapshot directory.

A `discogs_release` extracted before it stored the `unofficial` column (the releases
marked `Unofficial Release`) stops the merge with an error asking for it to be
extracted again into a new snapshot directory; counting it as is would bring in bootleg labels.
A snapshot without `discogs_release` is still merged.

A complete `local_library` but extracted before it stored the `tracks` table
also stops `build_canonical`, before writing anything: it has to be extracted again into a
new snapshot directory. A snapshot without `local_library` is still merged: without
tracks or any other library data.

### Snapshots on disk

`auto/2026-12-04` is the one from the first update. State of `phase2b` checked on
2026-12-04; that of the others, in their manifests on 2026-12-03 (`check-local`, on
2026-12-04). Under `data/processed/snapshots/`:

| Directory | Contents | With the current code |
|---|---|---|
| `auto/2026-12-04` | **the current one**: all the sources and `canonical/`, from the first update (7.8 GB) | origin of the `2026-12-04` and `2026-12-04-2` catalogs (the published one) |
| `2026-12-03` | phase 1 sources and its `canonical/`; origin of the `2026-12-03-4` catalog, now deleted | does not merge: `mb_artist` without `begin_area_iso`, `mb_release_group` without `title` or `links` and `local_library` without `tracks` |
| `phase2/2026-12-03` | first extraction of phase 2 | does not merge: `discogs_release` without the `unofficial` column |
| `phase2b/2026-12-03` | like the previous one, with `discogs_release` re-extracted and `local_library` extracted on 2026-12-04; origin of `2026-12-03-5` | does not merge: `local_library` without `entity_uid` |
| `check-local` | only an old `local_library`, without the `tracks` table | does not merge: the `tracks` table is missing |

`phase2` and `phase2b` share the unchanged sources by hard link. In
`phase2b` (about 8.4 GB with `canonical/`, of which `canonical/` is about 2.3 GB): 3,054,843 artists, 4,673,291 `release-group`, 5,967,375 releases (5,415,003
official, 59,265,820 tracks) and 357,542 MusicBrainz labels, and 19,658,112 Discogs
releases (608,362 marked `Unofficial Release`). The extractors for `mb_label`,
`mb_artist`, `mb_release_group`, `mb_release` and `discogs_release` took in sequence
39.6 min, with peak memory of 1.2 GB and no erroneous records; the repetition of
`discogs_release`, 1,503 s and 224 MB. The 1.2 GB were measured with `os.wait4` on each
extractor process, which in the MusicBrainz ones includes its `xz` child: it is the peak
resident memory of the larger of the two, not the sum. Each extractor's log only measures the
Python process (598 MB at most, in `mb_release`). The directory name
(`2026-12-03`) is the version it is published with (with suffix `-N` if it already exists).

### API

| Route | Returns |
|---|---|
| `GET /v1/artists/{mbid}` | profile and provenance |
| `GET /v1/artists?q=name` | `found`, `ambiguous` with candidates, or 404 |
| `GET /v1/albums/{rg_mbid}` | album profile and provenance |
| `GET /v1/artists/{mbid}/albums?limit=100&offset=0` | the artist's albums by first date |
| `GET /v1/albums?artist={mbid}&q=title` | `found`, `ambiguous` with candidates, or 404 |
| `GET /v1/tracks/{recording_mbid or entity_id}` | profile of a track: the library's own row if it has one, else the MusicBrainz recording (no audio analysis: `audio` is all `null` and `moods` empty) |
| `GET /v1/tracks?artist={mbid}&q=title` | `found`, `ambiguous` with candidates (`id`, `title`, `album`, `first_date`) or 404; the title must match exactly once normalized |
| `GET /v1/tags/normalize?q=80s%20spanish%20rap` | breaks the tag down into `genres`, `eras`, `origin_countries`, `labels`, `scenes`, `moods` and `sonic_traits` |
| `GET /v1/labels?q=` | featured labels whose name or alias contains `q`, with records by role and artists |
| `GET /v1/labels/{slug}` | one label, with its MBIDs and Discogs IDs |
| `GET /v1/labels/{slug}/albums?role=original&limit=100&offset=0` | its albums by first date; `role` is `original` (default), `reissue` or `undated`, repeatable; `min_confidence` (`low` by default, `medium`, `high`) filters by the confidence of the relation |
| `GET /v1/labels/{slug}/artists?limit=100&offset=0` | artists with at least one `original` record, the one with the most first, each with the best confidence of those records; with `min_confidence` only those that reach it count |
| `GET /v1/scenes?q=` and `GET /v1/scenes/{slug}` | scenes, with their years (only the reviewed ones) and artists |
| `GET /v1/scenes/{slug}/albums?limit=100&offset=0` | albums by its artists released within the scene's years; none if it has no years |
| `GET /v1/scenes/{slug}/artists?limit=100&offset=0` | its artists, the most prolific first, with how many albums they have within the years |
| `POST /v1/artists/batch` | up to 200 artists by `id` and `name`; each result indicates `name_match` |
| `POST /v1/albums/batch` | up to 200 albums by `id` (`release-group`), `title` and `artist`, and optionally `release_mbid` (your copy); indicates `title_match` and `artist_match` |
| `POST /v1/tracks/batch` | up to 200 tracks, each by `id` (recording MBID or entity ID) or by its `artist` MBID and exact `title`; by `id` it also indicates `title_match` and `artist_match` when you send them, and a name lookup can answer `ambiguous` |
| `GET /v1/health` | version, counts (artists, albums, tracks, recordings) and missing sources |

The API listens on `127.0.0.1` unless `--host` is given; it has no authentication, so
outside this machine it must only be reachable on a private network. The image
(`docker build -t crate-brain:dev .`, with the base pinned by digest) carries the code and
the dependencies of `requirements-service.txt`, without data: it starts on `0.0.0.0:8077` as an
unprivileged user, reads `/catalog/catalog.sqlite` and records unanswered queries in
`/state/misses.jsonl`.

**CI and image.** `.github/workflows/tests.yml` runs `pytest -q` (without dumps, without
Postgres and without secrets) on every PR and on every push to `main`. `build-image.yml` builds
the image for `linux/amd64` and `linux/arm64` and publishes it to
`ghcr.io/<owner>/crate-brain` with a single tag, the commit's full SHA, and
writes the digest of the list in the job summary so it can be pinned in Crate.
**Merging into `main` publishes the image** and needs express permission (see `AGENTS.md`).
Neither of the two workflows has been run yet and there is no published image; the `arm64`
build only runs on GitHub's native runner, it has not been tested locally.

#### Metrics

The service exposes Prometheus metrics on a port separate from the API's, off by
default:

```sh
.venv/bin/python -m src.service.app --metrics-port 9108 \
  --status-file /path/to/status/status.json
```

- `--metrics-port` (0 = off) and `--metrics-host` (default `127.0.0.1`). Like the
  API, it has no authentication: keep it on a private network.
- `--status-file` is the activator's `status/status.json`; without it there are no
  activation metrics.
- The image opens it on port 9200 (`--metrics-host 0.0.0.0 --metrics-port 9200
  --status-file /catalog/status/status.json`). Do not publish it: reach it only from the
  internal metrics network.

The names, types and label values are a contract that Crate reads
(`METRIC_NAMES` in `src/service/metrics.py`; all of them start with `crate_brain_`):

| Metric | What it counts |
|---|---|
| `http_requests_total` (`route`, `method`, `status_class`) and `http_request_duration_seconds` (`route`) | requests; `route` is the FastAPI template (`/v1/artists/{artist_id}`) or `other`, never the requested path |
| `batch_items` (`kind`: `artist`, `album`, `track`) | size of batch requests (buckets 1–200) |
| `lookups_total` (`kind`, `outcome`) | lookups found and not found; `kind` is one of a closed set (`batch_artist`, `batch_album`, `batch_track`, `name`, `id`, `album_id`, `album_title`, `artist_albums`, `track`, `track_title`) |
| `batch_mismatches_total` (`kind`, `field`) | items in a batch whose name or title does not match the catalog |
| `catalog_available`, `catalog_info` (`version`), `catalog_version_timestamp_seconds`, `catalog_loaded_timestamp_seconds`, `catalog_entities` (`kind`) | served version, its date (00:00 UTC; absent if the version is not a date), the file's modification time and the counts from `meta` |
| `activation_state` (`state`) and `activation_timestamp_seconds` | last result of the activator (`active`, `rejected`, `rolled_back`) |
| `miss_log_bytes` and `miss_log_write_errors_total` | size of the miss log and failed writes |

The catalog is read from `meta` at collection time, cached per file (inode, mtime and size),
so a new version is reflected without restarting. If it cannot be read, `catalog_available`
is 0 and the exposition keeps working. The metrics never change a response: a
failure to record them is ignored.

In tag normalization, `origin_countries` comes from `src/merge/demonyms.py`:
demonyms in English and Spanish, adjectives and region names (`vasco`, `catalan`,
`andaluz`, `sicilian`) and abbreviations (`uk`, `usa`, `EE.UU.`), with the country written as in
`origin.country`. A genre that carries the demonym (`french house`) keeps its name
and also gives the country. Regions spanning several countries (`latin`, `african`,
`scandinavian`), `americana`, an adjective that names the language (`rap en español`,
`spanish vocals`, `german audiobooks`) and `andalusian classical` and `jungle dutch`, which do not come from where
their name says, give no country. Decades also work in Spanish (`años 90`, `de los ochenta`). A
reviewed scene adds the countries of its places and the decades that its years touch (`rock
radical vasco`, 1980–1990, gives Spain, `1980s` and `1990s`); a decade written in the tag
takes precedence. All of this describes the tag and does not change any artist. It does not recognize cities.

`labels` are the featured labels that the tag names (see "Featured labels"): the facet's
name and its aliases (`sub pop` → `sub pop`, `sub pop records`). No other label is
recognized. Each entry says how it applies in a tag (`src/merge/labels.py`):

- `anywhere`: any of its spellings, with or without a marker (`records`, `record`,
  `recordings`, `discos` or `label`), anywhere in the tag;
- `marked`, for names that are also ordinary words: the whole tag equal to one
  spelling, or a spelling with a marker. If the name is a single word, the marker is only valid at the
  start of the tag (`sun records` yes, `blue sun records` no).

An entry with `takes_genre` keeps the genre of its name (`sub pop grunge` →
`grunge`, without `pop`). The whole tag of a `marked` label is enough, so tags that perhaps
do not talk about the label (`sarah`, `sun`, `chess`) give a label. The `munster` entry is
`anywhere` and is compared without the diaeresis: `münster` names it also inside a longer
tag. A catalog built before featured labels answers `labels: []`.

The batch routes receive `{"items": [...]}` and return `{"catalog_version",
"results"}` in the requested order, with `status` (`found` or `not_found`; a track asked by artist and
title can also be `ambiguous`, with its `alternatives`), `profile`, `meta` and
the matches, which are `null` if nothing was found. A name matches if, normalized,
it is a name or alias of the artist. What is not found goes to the lookup log.

All the artist, album and track queries respond with `status`, `profile`,
`meta` and `alternatives`:

- In an album, `meta` carries `id`, `catalog_version`, `first_date` (that of the
  `release-group`; its decade only counts if there is a `decade` facet), `official` (`null` if the
  catalog was built without releases) and `facets`. In a track, `id` (its `entity_id`),
  `catalog_version` and `facets`.
- An artist's album list adds `total`, `limit` (1 to 500), `offset` and
  `albums`, each with its `profile` and its `meta`; at the top, `profile` is `null` and `meta`
  identifies the artist. The order is by first date: a partial date counts as the
  end of its period and albums without a date go last. A known artist without
  albums gives an empty list; an unknown one, 404.
- The search by title requires artist and title (up to 200 characters each) and
  compares the whole normalized title, with no fuzzy search. Only a single candidate
  is `found`; with several (an album and a single of the same name, for example) it returns
  `ambiguous` with up to 10, each with `id`, `album`, `artist`, `primary_type`,
  `secondary_types`, `first_date` and `official`.
- A catalog published before there were albums and tracks is still served:
  `health` counts 0, the queries give 404 and the lists come out empty.

Queries without an answer are recorded in `data/processed/service/misses.jsonl` (`kind`:
`id`, `name`, `album_id`, `album_title` —with `artist`—, `artist_albums`, `track`, `label`
or `scene`). If it cannot be written, the response is still 404 and the API leaves a warning
in its log.

The log has a cap: when it exceeds `--miss-log-max-bytes` (64 MiB by default; 0 = no
cap) it becomes `misses.jsonl.1`, replacing the previous copy, and a new one is started. Only
that copy is kept, so whoever analyzes it must read both files. If the rotation
fails, the response does not change: a warning is given and it is counted in `miss_log_write_errors_total`.

`src.eval.run_eval` also measures the latency of albums (by ID, by title and the
artist's list) and of tracks, how many artists and albums have labels (`label_coverage`) and
how many library recording MBIDs the API resolves (`local_recording_resolution`,
which reads `library_tracks` from Postgres).

Measured on 2026-12-03 with synthetic data (2,000,000 albums and 137,000 tracks, in
tmpfs; not with the dumps): build in 57 s, peak memory 696 MB (607 MB with
500,000 albums), catalog of 3.5 GB. Serially and in-process, p95 of 3.4 ms by ID,
title or track, 14 ms for a page of 100 albums of an artist with 60,000 and 41 ms
for one of 500. The measurements with the real data are in "Results".

`src.merge.build_canonical.changed_artists(previous, new)` compares two canonical
directories (`canonical/`) and returns the added, changed and removed artists.

### Facets

With a catalog built with this code, `meta` of artists, albums and tracks carries
`facet_values`: a list of values with `dimension` (`origin`, `era`, `scene`, `label` or
`version`), `slug`, `name`, `confidence`, `sources` and, in labels, `role` and
`label_mbid`. They are derived when answering (`src/merge/facet_values.py`); without evidence there is no
value.

| | Artist | Album | Track |
|---|---|---|---|
| `origin` | city and country | those of the artist | those of the artist |
| `era` | main decades: those that gather at least 15% of its studio albums and EPs, at most 4 | that of its first release | that of its album |
| `scene` | those of the profile | those of the artist with reviewed years, if the album falls within them | those of its album |
| `label` | those of its `original` records, the one with the most records first | its own, with role; never those of the artist | those of its album |
| `version` | | type of the `release-group` (`studio`, `live`, `compilation`, `ep`…) and, with `release_mbid`, the edition of your copy | those of its album and the title markers (`live`, `remix`, `demo`, `acoustic`), with low confidence |

The edition of your copy (`original edition` or `later edition`) is only requested through the
album batch, compares its year with the first of the group and has medium confidence; an
unknown `release_mbid`, one from another group or one without a date adds nothing.

### Featured labels

Only these labels give a facet, record–label relationships, navigation and labels in the tags.
The registry is `src/merge/featured_labels.toml`: per entry, `facet`, MusicBrainz
`mbids`, `discogs_ids` (in addition to those linked from them), `aliases`, `tag_match`,
`takes_genre` and `reviewed`. Only entries with `reviewed = true` take effect. Today
there are 77, validated on 2026-12-05 as an initial sample. The `labels` field of the profiles does not
change: it still comes from all the releases.

For each `release-group` and label, **all** the official MusicBrainz editions
and those of the linked Discogs master are examined (`src/merge/memberships.py`):

- `original`: the label is in some edition of the first year (MusicBrainz or Discogs).
  High confidence if it is in the majority of the MusicBrainz editions of that year, medium
  if in a minority and low if only Discogs says so. First-year licenses count.
- `reissue`: only in later editions.
- `undated`: without enough dates.

To review the list:

1. Generate the report on a snapshot with its `canonical/` (read-only). It names
   library artists: write it outside the repository and do not version it.

   ```sh
   .venv/bin/python -m src.eval.label_report \
     --snapshot-dir data/processed/snapshots/auto/2026-12-04 \
     --out /path/outside/the/repo/label-report.md      # --overwrite to regenerate it
   ```

2. Adjust the registry and mark `reviewed`.
3. Rebuild by hand (merge and catalog), with permission. **The updater does not detect
   changes to the registry or to the merge code**: without rebuilding, a new label has no
   effect until the next run with new dumps.

**With the monthly timer active, that happens without asking for permission:** the first
run that rebuilds with this code publishes the reviewed labels, `facet_values` and
the labels in the tags (locally and, if the upload is configured, on the server), whether
or not the accuracy has been measured. Today there is no timer installed.

To measure the accuracy, on a canonical built with this code:

```sh
.venv/bin/python -m src.eval.accuracy_sample sample \
  --snapshot-dir data/processed/snapshots/<snapshot> --out-dir /path/outside/the/repo/sample
# fill in the correct column of labels.csv and titles.csv with yes or no
.venv/bin/python -m src.eval.accuracy_sample score /path/outside/the/repo/sample/labels.csv
```

It writes 200 record–label relationships and 200 title markers from the library
(`--size`, `--seed`) and does not overwrite a sample. Target: 95% on the relationships.

Measured on 2026-12-05 on `auto/2026-12-04` with the current registry (read-only,
low priority): the report took 18 s with 1.8 GB of peak memory; all 77 entries
have records and no MBID is missing from the dump. Of the library records with role
`original` in some label (record–label relationships, a record can count for several),
1,276 have high confidence, 317 medium and 136 low. Several labels outside the registry
are named like one inside and have many editions in MusicBrainz (`Rough Trade` 957,
`Domino` 553, `Nuclear Blast Records` 297, `Trax` 164, `Def Jam Recordings` 117,
`Revelation` 115, `Victory` 105, `Chess` 69): not reviewed whether they are divisions to add or
namesakes.

### Scenes

A scene is a place, an era and a sound (Madchester, East Bay punk); subcultures
and ideologies do not count. The dictionary is in `src/merge/scenes.toml`:
per scene, `name`, `aliases`, `places` (country and optional city, written as the
catalog publishes them), `genres` (taxonomy names), `first_year`, optional `last_year` and
`reviewed`. A genre can be the scene's own name. Only entries with
`reviewed = true` take effect:

- Their names and aliases give the scene in tags and P135, except those that are already a genre, a
  mood or a trait: those remain so and the scene only comes from the rule. The nine
  names that the taxonomy already recognized (`SCENES` in `taxonomy.py`) continue to be
  recognized without review.
- The rule (source `scene_rule`, medium confidence; low with `name_match`) only gives scenes
  to groups: same country (and city, if the place has one), some genre of the scene,
  some active decade that overlaps its years and a debut (formation or first release
  that counts for the era) no later than `last_year`. People and the other types
  only receive scenes by tag or P135.
- At most 5 scenes, those from tag or P135 first.

The current draft has 105 scenes and one reviewed, Basque radical rock. In the
published catalog there is a scene on 844 artists (23 from the library): the reviewed one on 36 (8
from the library) and, the rest, by tags and P135. To review the draft against a published catalog and a snapshot with `mb_artist` and `mb_release_group` complete (read-only; from `mb_release` it takes the official status and never reads `discogs_release`):

```sh
.venv/bin/python -m src.eval.scene_report --catalog data/processed/catalog/catalog.sqlite \
  --snapshot-dir data/processed/snapshots/phase2b/2026-12-03 \
  --out data/processed/reports/scenes-draft-5.md     # --overwrite to regenerate it
```

The report to review is `data/processed/reports/scenes-draft-5.md`, generated on
2026-12-04 with the catalog `2026-12-03-5` and `phase2b/2026-12-03`. Adding up the 105
definitions, the rule would reach 2,228 group matches, 73 of them from library
groups; a group that meets several definitions counts several times, so they
are not distinct groups. The earlier ones (`scenes-draft.md` to `scenes-draft-4.md`) are
superseded; the first two still say that a discarded definition is deleted: do not
do it.

The report gives, per definition, reviewed or not, how many groups meet the rule, how many
are from the library, how many are left out for debuting late and how many artists are not
groups. It shows the 10 groups with the most `release-group` and a sample of the rest, with the
matching genre and the debut year, and warns of places or genres that the catalog does not
publish and of names that today are a genre. With a catalog without albums it also warns
that it may predate the phase 2 rules. To approve a scene, set
`reviewed = true` in its entry; it applies in the next merge. To discard it,
**leave it with `reviewed = false`**, which has no effect, and do not delete the entry:
a test requires between 100 and 150 definitions and there are 105.

### Albums

`build_canonical` also writes `canonical/albums.parquet` (`rg_mbid, artist_mbid,
title_norm, first_date, official, profile_json, facets_json, content_hash`), one
`AlbumProfile` per `release-group` (`src/merge/albums.py`):

- The artist is the first credit. Groups whose first credit is a wildcard
  artist (`Various Artists`, `[unknown]`…) give no album, nor do those without a title or a
  first credit present in `mb_artist`.
- `genres` comes only from the group's own tags, with the artists' threshold rule
  (they are not inherited from the artist); `raw_genres`, up to 20 tags with positive votes.
- `editions`: official releases by date, at most 20. A partial date counts
  as the end of its period: `1971` goes after all the dated editions of 1971
  and before 1972, and `1971-08` after the days of August; without a date, last. The
  date is shown as it was published. Among editions with the same sort date, first
  go those with a track list, then those with a label, then those with the
  track count and the label set most repeated among them; the MBID only makes
  the order deterministic. Each edition carries its labels without `[no label]` or
  `Not On Label`, the MusicBrainz country code and the group's Discogs master,
  only if exactly one links.
- `track_count` is that of the first edition; an edition without a track list gives `null`.
- Confidence: high with genres and an official release, medium with one of the two, low with
  neither.
- `facets_json` gives source and confidence of `genres`, `decade` (first date of the group;
  low without an official release), `labels` (those of the first edition; medium), `editions`,
  `track_count` (high) and `discogs_master_id`. If the editions tied with the first one
  still do not agree (among those with tracks, or among those with a
  label), `track_count` drops to medium and `labels` to low.

On `phase2b/2026-12-03` (albums only, DuckDB at 2 GB and 8 threads, 2026-12-03): between
403 and 571 s and peak memory between 1.88 and 2.34 GB in three runs. 4,368,882
albums out of 4,673,291 groups: 304,409 are omitted, of them 301,563 because of `Various Artists`
or `[unknown]` and the rest because of other wildcard artists. With genres, 1,512,722; high
confidence 1,420,644, medium 2,679,227 and low 269,011; without an official release, 361,089. Because of
ties without agreement, 75,289 `track_count` drop to medium and 47,348 `labels` to low
(108,120 albums in total). Parquet of 1.5 GB. The real build of 2026-12-04 gave
the same totals of albums (4,368,882) and of albums with genres (1,512,722).

### Library tracks

`extract_local_library` also stores the `tracks` table: one row per recording, fingerprint
or local ID (the `TRACKS_SQL` query of `build_music_entity_profiles.py`), read in
batches. Each track points to the library artist by its artist name (the album's
if there is one): the exact name or, failing that, the only one that matches ignoring case and
outer whitespace. Its release MBID is its own and, if it has none, that of its album. The
snapshot records whether the link to the artist was made without the exact name and which of the two
releases it is. `build_canonical` writes `canonical/tracks.parquet`
(`entity_id, recording_mbid, artist_key, title_norm, profile_json, facets_json`) with a
`TrackProfile` per track (`src/merge/tracks.py`); those without a title or artist are
omitted.

- `artist_key` is the artist's local identity: MBID or `local:<entity_uid>`.
  `artist_mbid` is that MBID, or `null` with `local:<entity_uid>`. Both are `null` without
  an artist in the library or if its MBID is that of a wildcard artist (the name is
  kept). A track without recording MBID or fingerprint is identified as
  `local-track:<entity_uid>`. Both `entity_uid` come from the library database;
  a `local_library` extracted without them stops the merge.
- `release_group_mbid` comes only from `mb_release` by that release MBID; never from the title
  nor from the `release-group` that the library stores.
- `genres` reads the genre of the track (or of its album), split by `, ; /`, with the
  catalog taxonomy; `raw_genres` keeps the original text.
- `moods` follows the rule of the artists' local audio: a score of 0.5 or more,
  `acoustic` and `electronic` are not moods, maximum 4, strongest first.
- Confidence: high with recording MBID and artist MBID, medium only with recording MBID, low
  without it. A join by name always leaves it at low: that of the library artist
  with MusicBrainz, or that of the track with the library artist ignoring case and outer
  whitespace (the exact name does not count as a join by name).
- `facets_json` gives source and confidence of each non-empty facet: `genres`
  (`local_library`, medium), `audio` and `audio.moods` (`local_audio`, high), `artist_mbid`
  (`local_library`, high; with either of those joins by name, `name_match` and low) and
  `release_group_mbid` (`musicbrainz_release` plus `track_release_id`, high, or
  `album_release_id`, medium). The rest of the facets do not depend on the artist.

`build_music_entity_profiles.py` does not change its output.

Measured on 2026-12-03 on a temporary snapshot with the other origins of
`phase2b/2026-12-03`: `local_library` extraction in 35 s, peak memory 700 MB,
136,681 tracks and 365 MB on disk (almost all of it fingerprints; a second extraction over the
first replaces it without leftovers). The tracks step (DuckDB at 2 GB and 8 threads) took
26 s, peak memory 938 MB: 136,662 profiles (19 without title or artist), 47,802 with
recording MBID, 118,414 with release MBID and 118,185 with `release_group_mbid` (32,450 through
the album's release), 133,585 with artist MBID (3,722 with `name_match`: 1,986 joined by
name to MusicBrainz and 1,736 to the library; 1,806 are `local:<id>` and 1,271 have no
identity: 1,117 without an artist in the library and 154 from wildcards), 64,770 with genres,
128,550 with moods; high confidence 44,105, medium 1,733 and low 90,824. Parquet of 33 MB.

In the real build of 2026-12-04, `extract_local_library` over `phase2b` read
136,682 records without errors in 44 s (peak memory 704 MB; 136,681 tracks) and the
canonical has 136,662 track profiles, 64,770 with genres. The rest of the breakdown
above has not been counted again.

## Updating with new dumps

```sh
.venv/bin/python -m src.update.run --check          # only reports: downloads nothing
.venv/bin/python -m src.update.run                  # updates
.venv/bin/python -m src.update.run --resume YYYY-MM-DD   # continues the failed run
.venv/bin/python -m src.update.run --no-library --no-publish   # what `make catalog` runs
```

The same, through the Makefile: `make check`, `make catalog` (no library, no publishing) and
`make catalog-publish LIBRARY=auto` (publishes when `CRATE_BRAIN_PUSH_TARGET` is set). The
machine whose catalog must keep its library tracks should set `CRATE_BRAIN_LIBRARY=required`
in its `update.env`, so that an unreachable database stops the run instead of dropping them.

The command looks for the most recent verifiable dump of MusicBrainz, Discogs and Wikidata,
downloads it to `data/downloads/` (resumable) and, **with the correct checksum, replaces and
permanently deletes the previous one**. Then it extracts into `data/processed/snapshots/auto/<date>/`
(unchanged sources are linked), exports the library from the local Postgres if there is one
(see `--library` in "The Crate library is optional"), merges, builds and publishes the catalog with the
coverage limit, and keeps **only the two most recent completed automatic snapshots**
(the remains of failed runs are deleted when a later one completes); the ones made by
hand are not touched. If there are no new dumps or extractors, it builds nothing. If
anything fails, it stops, does not retry, and the served catalog does not change.

With `CRATE_BRAIN_PUSH_TARGET` (an `rsync` destination, outside the repository) the last
stage sends the catalog to the server and waits for it to be in service; without the variable, the
publication is local only. By hand: `.venv/bin/python -m src.publish.push --catalog
data/processed/catalog/catalog.sqlite`. A completed run, also with
`--no-publish`, is recorded in `data/processed/update/last.json`: the following ones do not
build or send anything until a dump or an extractor changes, so the `2026-12-04`
catalog will only reach a server through that manual push. The catalog arrives in `incoming/` and its checksum afterwards;
on the server, `src.publish.activate` verifies it, switches the link, checks that the API
reports the new version and, if not, goes back to the previous one. There **the new version
and the previous one remain; the others are deleted**.

The deployment on the server, the limited key and the monthly timer are in
[`deploy/README.md`](deploy/README.md). None of that is installed or deployed.

The state and the log of each stage are left in `data/processed/update/<date>/`. Wikidata
is only updated if there is a dated dump covered by its checksum file. The first
run computes the checksum of the dumps already in `data/` so as not to download them
again if they match. `--no-publish` skips the push to the server.

The first real update is in "Results". Checked beforehand, on 2026-12-04, without
actually updating:

- `--check` against the origins found MusicBrainz `20261202-001001`, Discogs
  `20261201` and Wikidata `20261130`, all three with a checksum. At most 144.2 GB would have to be downloaded,
  with 188.7 GB free; the files that are already there are checked first by their
  checksum (that time is not measured).
- With the two containers locally and synthetic catalogs: without a catalog the API
  responds 503; two pushes were in service in 21 and 31 s; a broken file was rolled back
  after 60 s, without ceasing to serve the previous version.
- Batch routes on the published catalog, 100 requests of 200 items: p95 of
  72 ms on artists and 92 ms on albums (target, under 500 ms).
- An extraction of the library into a temporary directory: 136,662 tracks and no numeric
  local identifier.

## Previous pipeline

The following scripts precede the catalog, which does not read their outputs. They are replaced,
and kept without being deleted:

| Old script | Replaced by |
|---|---|
| `parse_musicbrainz.py` | `extract_mb_artists` |
| `parse_musicbrainz_releases.py` | `extract_mb_releases` |
| `parse_musicbrainz_reference.py` | `extract_mb_labels`; places have no replacement |
| `parse_discogs.py` | `extract_discogs_artists`, `extract_discogs_masters` and `extract_discogs_releases`; the labels dump has no replacement |
| `parse_wikidata.py` | `extract_wikidata` |
| `build_master_kb.py` | `build_canonical` |

`enrich_lastfm.py` remains the only Last.fm importer until phase 4.
`build_music_entity_profiles.py` and `aggregate_audio_features.py` keep their output,
and the new extractors reuse part of their code.
[`src/etl/README.md`](src/etl/README.md) summarizes the current and the old extractors.

A DuckDB file open for writing is locked for other processes: check for active
imports first. The new extractors are launched as a module (`src.etl.…`) and the
old ones by path (`src/etl/…`), so the filter covers both forms:

```sh
ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep
```

All of them are run from the root with `.venv/bin/python`.

| Order | Script | Output |
|---|---|---|
| 1 | `src/etl/aggregate_audio_features.py` | `artist_audio_profiles` in `music_kb.duckdb` |
| 2 | `src/etl/parse_musicbrainz.py` (replaced) | artists, tags and links |
| 3 | `src/etl/parse_musicbrainz_reference.py` (replaced) | labels and places |
| 4 | `src/etl/parse_musicbrainz_releases.py` (replaced) | releases, credits and labels |
| 5 | `src/etl/parse_discogs.py [--include-releases]` (replaced) | `discogs_staging.duckdb` |
| 6 | `src/etl/enrich_lastfm.py` | `lastfm_staging.duckdb` |
| 7 | `src/etl/parse_wikidata.py data/latest-all.json.bz2` (replaced) | `wikidata_staging.duckdb` |
| 8 | `src/merge/build_master_kb.py` (replaced) | Parquet and ChatML of artists |
| 9 | `src/merge/build_music_entity_profiles.py` | JSONL of albums, tracks and tags |
| 10 | `src/dataset/build_entity_sft_dataset.py` | ChatML of entities |

The pilot is explained in
[`src/distillation/README.md`](src/distillation/README.md). The ChatML output of
steps 8 and 10 belongs to the parked track.

## Catalog limitations

- **Featured labels and facets:** the served catalog (`2026-12-04-2`) is older: it
  does not give `facet_values`, its label and scene routes come back empty or with 404 and its tags do not
  recognize labels. On 2026-12-05 it was rebuilt locally only as a rehearsal, without publishing,
  with the dumps of 2026-12-04: merge in 985 s (peak of 2.8 GB), catalog in 382 s
  (peak of 986 MB, 8.97 GB) and `release_years.parquet` of 348 MB. Serially against the API
  of the rehearsal, in three passes, p95 of 1.4–1.8 ms on artist by ID, album and track, and of
  1.5 ms on artist by name (one pass). The album pages of the ten largest labels
  are not queries by ID or name, so they fall outside the 50 ms target, and
  exceed it: p95 of 67 to 74 ms with 500 albums, and of 67 ms with 100 in the first pass
  (24–25 ms in the following ones).
- Accuracy of the record–label relations and of the title marks, measured on 2026-12-06
  on the rehearsal of 2026-12-05 with 200 rows of each kind (`src.eval.accuracy_sample`).
  It was scored by a model (Opus) against MusicBrainz and Discogs, not by a person: 194 of 199
  relations judged (97.5%; one was left without a verdict) and 200 of 200 marks. Of the five
  errors, two come from misplaced dates, two from labels that only appear on reissues
  marked `original` and one from a store-exclusive edition mistaken for the label;
  the five and the row without a verdict were of medium or low confidence. It does not measure the labels that the catalog does not relate, and it shares
  sources with the build. It is pending review by a person.
- The `Various Artists` compilations, important at some labels, are left out:
  the catalog does not have them as an album. A shared record counts only for the artist of the
  album, the first one credited.
- An `original` can come from a license of the first year or only from Discogs (medium
  or low confidence). The routes of a label do not filter unless `min_confidence` is requested.
  Requiring high confidence is not valid as is: in `creation` only 1 of the 232 `original`
  tracks of the library has it.
- The year of first release is that of the oldest dated edition: a wrong, early
  date turns originals into reissues.
- `labels` comes from the releases: `release-group` with an official release in MusicBrainz and
  Discogs masters. A
  Discogs label without a link in `mb_label` is identified by its name without the
  ` (n)` suffix, so two Discogs labels with the same name count as one; if several
  MusicBrainz labels link to it, it takes the one the artist themself uses in MusicBrainz. Wikidata (P264, with
  low confidence) remains only for artists without labels from releases, and in it
  labels are mixed with record groups. A snapshot without `mb_release`, `mb_label` or
  `discogs_release` is still merged: without labels from releases and with all the
  `release-group` counting for the decades. Among the labels from releases, radio syndicators
  and licensees (Westwood One, Hispavox, Traffic) and
  bootlegs that Discogs does not mark as `Unofficial Release` keep appearing.
- An artist whose Discogs link is shared by another MBID gets nothing from Discogs (Aphex
  Twin).
- `language` only exists where Wikidata records languages for a person; bands
  almost never have it. It always carries low confidence: they are not necessarily the ones sung.
- `scene` comes almost only from tags: of the Wikidata movements, only those
  that the taxonomy recognizes as a scene count, and its list of scenes is very short. The rules
  of place, era and sound are only applied to the reviewed definitions of
  `src/merge/scenes.toml`: today one, `rock radical vasco`, which in `2026-12-04` is received by 36
  artists (8 from the library). They compare by decade and by debut year, so
  a band that debuted on time and stayed active afterwards receives it even if its
  best-known work is later. In the `2026-12-03-5` catalog, the full draft would give
  2,192 band matches (65 from the library), summed by definition.
- The Wikidata genres require the whole label to be a known term, so
  compound variants are lost (`traditional folk music`, `French hip-hop`).
- `sonic_peers`, `rhythm` and the audio mood only exist for library artists
  with 3 tracks or more and an MBID without collision. Wildcard artists are removed from
  `sonic_peers` when merging, without refilling the gap.
- The city comes from `begin-area`, which the dump does not type: areas with a
  country code are discarded, but a region may remain.
- A deceased solo artist or composer with no recorded releases in their lifetime is left without
  active decades.
- Partial search only considers the first 50 matches by popularity
  (number of `release-group`).
- The album search by title admits 200 characters at most and compares the whole title:
  386 `release-group` of `phase2b` have longer titles, and their albums can only
  be reached by ID or through the artist's list.
- Accuracy is not measured: `eval/gold_artists.jsonl`, regenerated on 2026-12-04 over
  phase 2, has 100 unverified candidates (20 per stratum: `popular`, `long_tail`,
  `homonym`, `person` and `local`) with the expected values blank.
- In albums, the "first edition" (its `track_count` and its labels) is the official one with the
  earliest date, counting a partial date as the end of its period; if the
  original only has the year, a dated reissue of that year goes before it. Among
  editions of the same day the majority decides, not which one is the original: Taylor
  Swift's `Red` takes 22 tracks because deluxe editions of that day abound, and with tied
  majorities the MBID rules. In those cases the confidence of the facet drops, but the value
  may still be that of a special edition.
- The decade of an album has no upper bound: a wrong future first date
  is published. Its confidence is high if the band has any official release, even if that first
  date comes from another one that is not.
- A copy of a track without a recording MBID is not joined with another that shares its fingerprint but
  does have one: two entries remain.
- No update has been run in which new dumps of the three sources
  have to be downloaded at once; see "First real update".
- Historical countries are published with the long name of the ISO standard (for example,
  `USSR, Union of Soviet Socialist Republics`).

## Previous pipeline limitations

- **The Discogs cross-matching of `parse_discogs.py` goes in the wrong direction.** It looks for
  MusicBrainz URLs, present in 2,641 of 10.3 million Discogs artists. The new
  catalog cross-matches from MusicBrainz. `--artist-mbids-file` will find very few.
- `parse_musicbrainz.py` only stores artists with tags, genres, area or start date.
- Loads with `executemany` are very slow: 288 versus 46,903 rows/s in bulk,
  in a test of 20,000 rows.
- `parse_musicbrainz_releases.py` does not store tracks or recordings.
- `build_master_kb.py` only uses the local library: `labels` comes out empty, and `language`,
  `city` and `peak_era` always `null`. By default it reads `audio_profiles_pilot.duckdb`.
- It computes the decades with `formed` and `ended`; without `ended` they run to today, and
  for solo artists those dates may be birth dates.
- Its genre classification searches for substrings (`rap` also matches `trap`) and is
  different from that of `genre_normalizer.py`.
- The tag vocabulary contains noise, such as purely numeric strings.
- The entity dataset asks in the answer for acoustic data and internal IDs that cannot
  be deduced from the name. It must not be used for training as is.
- The old scripts have no tests.

## First real update (2026-12-04)

`src.update.run --no-publish`, from 12:33 to 15:25, with no failed stages or resumptions.
It downloaded MusicBrainz `20261202-001001` (27.4 GB), which replaced the four previous
dumps. Discogs `20261201` and Wikidata `20261130` matched by checksum those that were already
in `data/` and were not downloaded. Nothing was sent to any server.

| Stages | Time | Peak memory |
|---|---:|---:|
| discover and download MusicBrainz | 2,886 s | not measured |
| check the Discogs and Wikidata checksum | 111 s | not measured |
| `mb_label`, `mb_artist`, `mb_release_group` and `mb_release` | 902 s | 1,194 MB |
| `discogs_artist`, `discogs_master` and `discogs_release` | 1,730 s | 227 MB |
| `wikidata` | 3,175 s | 485 MB |
| local library | 35 s | 705 MB |
| merge (`canonical`) | 962 s | 2,591 MB |
| catalog: build, check coverage and publish locally | 502 s | 678 MB |
| **total** | **10,304 s (2 h 52 min)** | 7,307 s (2 h 2 min) without downloads or checksums |

**Estimate**, not measured: if Discogs (12.6 GB) and Wikidata
(104.2 GB) also had to be downloaded, at the rate observed with MusicBrainz (about 9.5 MB/s) it would be about 3.4 h more,
about 6 h in total. The speed of those two origins is not measured.

The `2026-12-04` catalog takes up 8.46 GB, has no missing sources and contains 3,058,622
artists (+3,753 over `2026-12-03-5`), 4,377,009 albums (+8,127) and 136,662 tracks. It passed
the coverage limit. The only facet that drops is `release_group_mbid` in tracks
(118,185 → 118,176); the cause has not been investigated.

| Artists with the facet | `2026-12-04` | `2026-12-03-5` |
|---|---:|---:|
| country | 1,523,421 | 1,521,395 |
| era | 1,043,968 | 1,042,513 |
| labels | 1,022,940 | 1,022,028 |
| genre | 932,468 | 931,731 |
| city | 439,428 | 438,936 |
| language | 148,405 | 148,401 |
| peak era | 112,190 | 112,036 |
| sonic traits | 34,679 | 34,666 |
| mood | 2,870 | 2,862 |
| rhythm | 1,126 | 1,126 |
| Bliss peers | 1,125 | 1,125 |
| scene | 844 | 807 |

Of the albums, 1,513,496 have genres and 2,612,533 labels; of the tracks, 64,770 have
genres. `rock radical vasco`, the only reviewed definition, is published for 36 artists, 8
from the library. The library takes up 1,140 entries: 1,128 with genre, 1,088 with labels
and 23 with scene. The 25 artists without an MBID and the 14,261 `local-track:` tracks already use
`entity_uid`.

Checked on the published catalog with the API running: `/v1/health` reports
`2026-12-04`, a batch of 200 library artists is found whole and with the
matching name, and a local track responds. The latency has not been measured again.

### Rebuild with the labels table

On 2026-12-04, from 19:02 to 19:13 (about 11 min), `src.catalog.build` rebuilt and
published the canonical of `auto/2026-12-04` with the code that computes `labels`: catalog
`2026-12-04-2`, 8.47 GB. Same artists, albums and tracks as `2026-12-04` and the same
coverage per facet, plus 23,848 labels. The publication deleted `2026-12-03-4`. Peak
memory not measured. With the local API restarted, eight example tags gave the expected results.

## Results (2026-12-04, phase 2)

Acceptance on `2026-12-03-5`, built from `phase2b/2026-12-03` with no missing
sources: 3,054,869 artists (3,054,843 from MusicBrainz and 26 contributed by the library),
4,368,882 albums and 136,662 tracks. It takes up 8.45 GB.

The evaluation with the API was done first on the rehearsal catalog, built from
the same canonical, and repeated on the published one. The figures in this section are
those of the published one, unless otherwise indicated.

| Target | Status | Result |
|---|---|---|
| 700,000 artists or more with canonical genre | met | 931,731 |
| 100% of local MBIDs resolved | met | 1,079 of 1,079 |
| p95 by identifier or name under 50 ms, in artists, albums and tracks | met | next table |
| Non-empty facets with source | met | the builder rejects the opposite |
| `labels` comes from releases | met | 1,022,028 artists with labels: 1,017,829 from releases and 4,199 from Wikidata only (low confidence); 2,608,130 albums with labels |
| Memory of each ETL process under 4 GB | met | maximum observed 2,677 MB (merge); extraction, 1.2 GB (see "Snapshots on disk") |
| Rebuild from the dumps under 12 h | met | 2 h 52 min with the MusicBrainz download, see "First real update" |
| Accuracy | **not measured** | the reference set is unverified |

With no fixed target: the 47,802 recording MBIDs of the library are resolved (47,802 of
47,802) and The Rolling Stones now has peak era `1960s` (before `1990s`) and
labels Decca Records, London Records, Rolling Stones Records, ABKCO and Virgin.

### Latency

On the same machine and serially, over a random sample of 2,000 requests per type
(1,438 in the partial search):

| Query | p50 (ms) | p95 (ms) |
|---|---:|---:|
| artist by MBID | 0.74 | 1.04 |
| artist by name | 0.88 | 1.26 |
| artist, partial search | 1.14 | 2.63 |
| album by `release-group` | 0.77 | 1.01 |
| album by artist and title | 0.90 | 1.19 |
| albums of an artist (default page, 100) | 1.12 | 2.67 |
| track | 0.85 | 1.18 |

In the rehearsal, evaluated right after building it, the p95 were somewhat higher (between
1.9 and 13 ms). Separately, also in the rehearsal, a page of 500 albums of the longest
discography (5,829 albums), 20 requests: p50 42.3 ms and maximum 72.3 ms. That list can
exceed 50 ms.

### Build

| Step (2026-12-04) | Time | Peak memory |
|---|---:|---:|
| `extract_local_library` (136,682 records, 0 errors) | 44 s | 704 MB |
| `build_canonical` | 1,004 s | 2,677 MB |
| rehearsal of `src.catalog.build` (8.45 GB) | 403 s | 604 MB |
| publication (8.45 GB) | 416 s | 669 MB |

### Coverage

| Facet | Artists (`2026-12-03-5`) | Phase 1 (`2026-12-03-4`) |
|---|---:|---:|
| country | 1,521,395 | 1,517,945 |
| era | 1,042,513 | 1,084,732 |
| labels | 1,022,028 | 52,635 |
| genre | 931,731 | 754,849 |
| city | 438,936 | 440,110 |
| language | 148,401 | 148,401 |
| peak era | 112,036 | 117,010 |
| sonic traits | 34,666 | 34,667 |
| mood | 2,862 | 2,863 |
| rhythm | 1,126 | 1,127 |
| Bliss peers | 1,125 | 1,126 |
| scene | 807 | 5,375 |

Of the albums, 1,512,722 have genres and 2,608,130 labels; of the tracks, 64,770 have
genres. The scene comes only from tags and P135 with the names that the taxonomy already
recognized; no definition in the dictionary is reviewed.

The library takes up 1,140 entries: 1,128 with genre, 1,126 with local audio, 1,087 with
labels and 15 with scene. 12 are left without genre. Of the artists without an MBID, 36 were joined by
name to their MusicBrainz record (marked `name_match`) and 25 have a local identifier
(numeric in that catalog; from the next build, `local:<entity_uid>`).

### Problems seen and state on disk

- The merge uses 8 DuckDB threads, a memory limit of 2 GB and builds each list
  by artist partitions. With 2 GB and the 22 threads of the machine, the label aggregation
  reached 4.4 GB of resident memory or ran out of memory.
- Mood and traits require 5% of the tag votes; it is strict and uncalibrated.
- Joins by name can pick the wrong homonym and are unverified.
- An artist repeated in the library with two spellings is left as two entries.
- Three versions remain in `data/processed/catalog/`: `2026-12-03-5` (8.45 GB),
  `2026-12-04` (8.46 GB) and `2026-12-04-2` (8.47 GB), to which `catalog.sqlite` points.
  The publications of 2026-12-04 deleted `2026-12-03`, `2026-12-03-2`,
  `2026-12-03-3` and `2026-12-03-4`.
- The rehearsal (`data/processed/rehearsal`) was deleted on 2026-12-04.
- 161 GB were left free (`df -h`) after the first update and 153 GB after publishing
  `2026-12-04-2`. Each new version
  takes up about 8.5 GB, at least three are kept, and each automatic snapshot about 7.8 GB
  (two are kept).

## Other processes and data

- No imports of the previous pipeline are running. The Discogs one finished on
  2026-12-03 (10,327,729 artists and 2,448,631 labels). The MusicBrainz releases one
  was stopped that day with a checkpoint at line 1,980,000. The catalog does not use their databases;
  `extract_mb_releases` has since read the whole dump.
- Generated before the catalog: ChatML datasets and album and track profiles.
- The Gemini pilot has not sent any request.

## Roadmap

0. Version control and tests. Done.
1. Bulk writing, correct cross-matching with Discogs, catalog and API of artists and tags.
   Done and published; accuracy is still not measured.
2. Releases, labels, scenes, albums and tracks. Built and published on 2026-12-04;
   the scene dictionary still needs review, and accuracy is still not measured.
   - 2b. Integration with Crate and automatic update (section 15 of the design). The
     `crate-brain` delivery is implemented and the first real update done;
     what is missing is the Crate part, the library export, the deployment and enabling
     the timer.
3. Tag taxonomy with a frontier model.
4. Extension of Last.fm and artists that are only in Discogs (Wikidata, already done).
5. AcousticBrainz, popularity and listening-based similars.
6. Decide, with usage data, whether a model-based fallback is needed.

## Data and licenses

The terms of use of the sources have not yet been reviewed for distributing a
derived catalog. Do not publish `data/` or its derivatives.
