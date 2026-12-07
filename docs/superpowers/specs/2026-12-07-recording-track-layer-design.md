# Design: a recording layer that needs no library

Date: 2026-12-07. Status: proposed, not approved. Extends
[the catalog design](2026-12-03-music-catalog-service-design.md) (sections 5, 7 and 14).

## 1. Goal

Today a catalog built without a Crate library has no tracks: `TrackProfile` rows come only
from the library (`src/merge/tracks.py`). crate-brain is meant to be a very large brain of
the music industry, so every recording MusicBrainz lists on an official release must be in
the catalog, with identity, place on a release, duration and the facets that follow from
them, and nothing invented.

Decided with the owner on 2026-12-07: **all recordings**, not a subset by library or
popularity.

Success means:

- `make catalog` on a machine with no Crate and no Postgres publishes a catalog whose
  `GET /v1/tracks/{recording_mbid}` answers for any recording on an official release whose
  first credited artist is known.
- A library, when present, still wins for the tracks it holds. Nothing it provides today
  is lost or changed.
- The public contract (`TrackProfile`, the metric names and their label sets) does not
  change.

Out of scope: acoustic features and `sonic_peers` (they need audio, and AcousticBrainz is
discontinued), a popularity score from plays (section 6 has the estimate that needs none), and any fuzzy merge of different
recordings of the same song. Signals of breadth and attention are in section 6.

## 2. What the data already holds

The MusicBrainz `release` dump (`release.tar.xz`, 24 GB, already downloaded and already
streamed by `extract_mb_releases`) carries, for every track of every medium: the track
`title`, `position`, `number` and `length`; the track's `artist-credit`, with each artist's
MBID; and a `recording` object with its `id`, `title`, `length`, `artist-credit`, `isrcs`,
`tags` and `genres`. A sample record was read on 2026-12-07.

`extract_mb_releases` keeps only `(release_mbid, recording_mbid)` per track today. No new
download is needed: the layer needs a wider extraction of a dump the update already fetches.

Measured on the 2026-12-03 snapshot (DuckDB over `mb_release/tracks-*.parquet`, 2026-12-07):

| Scope | Release tracks | Distinct recordings |
|---|---|---|
| all releases | 59,265,820 | 40,984,494 |
| `status = 'Official'` | 53,248,105 | 36,793,645 |

## 3. Decisions

1. **Scope.** One row per distinct recording that appears on at least one official release.
   Unofficial, bootleg and promotional-only recordings are left out, as for albums.
2. **Key.** `entity_id = recording_mbid`, the same key library tracks with an MBID use, so
   the two layers meet on it. No fuzzy matching between recordings.
3. **Artist.** From the recording's own credit, not the release's: a compilation credited
   to Various Artists still gives each track its real artist. `artist` is the full credited
   string (names with their join phrases); `artist_mbid` is the first credited artist, which
   must be known to `mb_artist` and not a placeholder (`Various Artists`, `[unknown]`...,
   as in `src/merge/albums.py`). A recording with no usable first artist, or with no title,
   gives no row and is counted.
4. **Place on a release.** The representative release is the first of the recording's
   official releases in the album edition order (`edition_sort_key`: date with a partial date
   counting as the end of its period, then a tracklist, then a label, then the MBID). It
   gives `release_mbid`, `release_group_mbid`, `album` (the group's title),
   `track_number` and `disc_number`. The track's own `position` and its medium's `position`
   are used, never a parsed `number` such as `A1`.
5. **Duration.** The recording's `length` in milliseconds; absent when MusicBrainz has
   none. `duration_seconds` is that over 1000.
6. **Genres.** Only the recording's own `genres` and `tags`, read with the catalog
   taxonomy, as for albums (D2). Never inherited from the artist. Empty is the usual value.
7. **Audio.** `TrackAudioFeatures` all `null` and `moods` empty. There is no evidence.
8. **Confidence.** `track_confidence(recording_mbid, artist_mbid)`: `high` here, since both
   MBIDs are always present. It is the identity's confidence; each facet keeps its own.
9. **Facets.** Computed with the existing `track_values`: the artist's origin, what the
   track takes from its album, and the marks in its title (`live`, `remix`...).
10. **Library overlap.** For a recording the library also holds, the library row is served
    unchanged, as today. The MusicBrainz row is the fallback. Library tracks without an MBID
    stay library-only (`fp:...`, `local-track:...`).

`TrackProfile` is not modified: a MusicBrainz-only track is a valid profile with an empty
`audio`. The contract stays as approved.

## 4. Architecture

```
release.tar.xz ──► extract_mb_releases ──► mb_release/tracks-*.parquet (wider)
                                              │
mb_artist, mb_release_group, mb_release ──► src/merge/recordings.py ──► canonical/recordings.parquet
                                              │
                                  src/catalog/build.py ──► catalog.sqlite  table `recordings`
                                              │
                                  src/service/resolve.py ──► /v1/tracks/...
```

### Extraction

`extract_mb_releases` adds columns to its `tracks` table, all nullable: `medium_position`,
`position`, `track_title`, `recording_title`, `length_ms`, `artist_credit_name` (the joined
string), `artist_mbid` (first credited), `genres_json` and `tags_json` of the recording.
`msgspec` structs decode only these fields. ISRCs are not kept: `TrackProfile` has no place
for them.

A snapshot extracted before this change lacks the columns. It is not an error: the merge
builds no recordings, the manifest does not declare them and `missing_sources` says so,
the same way an absent `local_library` is handled. `make catalog` always extracts into a
new snapshot, so a fresh build has them.

### Merge

`src/merge/recordings.py` builds `recordings.parquet` in DuckDB, one slice of recordings at a
time under the memory limit already used by `albums.py`. It reuses `_placeholders`,
`edition_sort_key`, `Taxonomy` and `track_values`; it adds no new rule engine.

### Catalog table

36.8M rows stored as `profile_json` would be about 20 GB; the whole catalog is 8.45 GB
today. So a MusicBrainz recording is stored as columns, not JSON:

```sql
CREATE TABLE recordings(
  recording_mbid TEXT PRIMARY KEY,     -- 36 characters; a 16-byte blob is the fallback
  artist_mbid TEXT, title TEXT, title_norm TEXT,
  release_mbid TEXT, rg_mbid TEXT,
  track_number INTEGER, disc_number INTEGER, length_ms INTEGER,
  genres_json TEXT                      -- NULL when empty
) WITHOUT ROWID;
CREATE INDEX recordings_artist ON recordings(artist_mbid, title_norm);
```

The service assembles and validates the `TrackProfile` on read from this row, the artist
and the group's album, exactly as `facets.for_track` already assembles facets on read. A
test pins that the assembled profile validates against `TrackProfile` and that a library
row and a MusicBrainz row of the same recording differ only where the library has evidence.

**Estimate, not measured:** 4 to 8 GB added. Phase R0 measures it.

### Service

- `GET /v1/tracks/{key}`: unchanged URL. Looks in `tracks` (library) first, then in
  `recordings`. A catalog with no `recordings` table behaves as today.
- `GET /v1/tracks?artist={mbid}&q=title`: `found` when exactly one recording of the artist
  has that normalized title, `ambiguous` with up to 20 candidates (ordered by the
  representative release's date) when several do, 404 otherwise. A merely approximate match
  is never `found`, as for albums. An artist with several recordings of one title (live
  versions, remasters) is therefore `ambiguous`, and says so.
- `POST /v1/tracks/batch`: up to 200 items of `{id | artist + title}`, mirroring
  `/v1/albums/batch`.
- `GET /v1/health`: adds `recordings`; `tracks` keeps counting library tracks.

Listing an artist's tracks is left out until something asks for it.

### Metrics

No metric name changes. The route label takes two new values, the templates of the two new
routes; the label set stays closed. The plan checks the "Metrics" table in `README.md` and
Crate's dashboard for route lists before it ships.

### Update, publish and coverage

- `--min-recordings` (default 20,000,000, about half of the measured 36.8M) stops a
  publication built from a truncated source, as `--min-albums` does. `0` allows a catalog
  without recordings.
- Coverage records `recordings`, `recordings_with_album`, `recordings_with_duration` and
  `recordings_dropped_no_artist`; a publication whose coverage drops against the baseline is
  refused, as for albums.
- `make catalog` needs nothing new: the stage list and the dumps are those of today.

## 5. Evidence and veracity

- Every row has an artist MBID known to `mb_artist` and a recording MBID, so no name match is
  involved.
- A facet is published only with its source (the existing names in `SOURCE_NAMES`, plus one
  for MusicBrainz recordings) and confidence; `genres` empty means `[]`, never a guess.
- No similarity of any kind is produced; `sonic_peers` stays Bliss-only.

## 6. Signals

Enrichment mostly from data the update already downloads, plus a few public dumps listed below, so artists, albums and recordings
carry more than identity and facets. A **signal** is a number with its source. It is not a
facet and not part of any profile: it travels in `meta.signals` of the response, next to
`meta.facet_values`, and is omitted when there is no evidence. `ArtistProfile`,
`AlbumProfile` and `TrackProfile` do not change, and no metric name changes.

| Entity | Signal | Source | Needs |
|---|---|---|---|
| recording | `appearances`: distinct official release groups carrying it | MusicBrainz releases | the recordings merge (section 4); one integer column |
| album | `editions`, `countries`: official releases and their distinct countries | MusicBrainz releases | already in `editions`; exposed |
| album | `discogs_versions`: Discogs releases of its master | Discogs releases | join on the existing `discogs_master_id`; no extraction change |
| album, artist | `rating`: `{value, votes}` | MusicBrainz `rating` | two columns in the artist and release-group extractors |
| artist, album, recording | `sitelinks`: Wikipedia language editions of its Wikidata entity, and the article titles | Wikidata | counts and titles in `extract_wikidata`; a re-extraction of about 1 h; albums and recordings need the P436 and P4404 entities, which the first pass skips today |
| artist, album, recording | `pageviews`: user page views of its Wikipedia articles over a window | Wikimedia pageviews | phase R7; joins on the sitelink titles |
| work (shown on its recordings) | `recordings_of_work`: how many recordings the work has, a count of covers and versions | MusicBrainz `work` | phase R6 |
| artist | `events`: events where it is the main performer | MusicBrainz `event` | phase R6 |
| recording, album, artist | `listens`, `listeners` | ListenBrainz | phase R8 |

`appearances` measures how widely a recording was released, not how often it was played.
Measured on the 2026-12-03 snapshot over the 36,793,645 official recordings: 34,303,048
(93%) appear in one release group, 2,279,799 in 2 to 4, 191,894 in 5 to 19 and 18,904 in 20
or more, with a maximum of 705. It separates the tail of hits and is flat for the rest; the
response says so by naming it `appearances`.

A `rating` is shown with its vote count and never alone; MusicBrainz ratings are sparse and
often rest on one or two votes. In a sample of the first 20,000 records of the dumps, 23% of
the artists and 27% of the release groups had votes. The sample is the start of the dump,
not representative.

`external_ids` is a separate block for artists, from the URL relations of the MusicBrainz
artist dump that the update already downloads: streaming services, AllMusic, Last.fm,
Songkick, IMDb, the official site, and the artist's ISNI and IPI codes. These are
identifiers, not popularity. In a 20,000-record sample the most frequent relation types were
other databases, free streaming, streaming, Discogs and Wikidata. The plan starts by reading
which kinds `extract_mb_artists` keeps in `links`.

### 6.1 Prominence: an estimated 0-100

Without plays, the closest honest number is a **prominence** estimate, published as
`meta.signals.prominence`: an integer from 0 to 100 for every artist, album and recording
with enough evidence, with `basis` (which signals entered) and `coverage` (how many of
the kind's signals the entity has). It is not called popularity: the name `popularity` is
reserved for a score built from listens (R8).

Method, the same for the three kinds:

1. Each signal becomes its percentile rank among the entities of that kind that have it.
   Ranks absorb the heavy tail: 705 appearances or 1,000 editions do not dominate.
2. The score is the weighted mean of the available percentiles, rescaled to 0-100. The
   weights are not set by hand: they are chosen to order a reference set correctly (below).
3. With fewer than two independent signals the value is `null`, not 0.

| Kind | Signals that can enter |
|---|---|
| artist | `pageviews`, `sitelinks`, `rating`, `events`, discography size, streaming presence |
| album | `pageviews`, `sitelinks`, `editions`, `countries`, `discogs_versions`, `rating`, its artist's prominence |
| recording | `pageviews`, `sitelinks`, `appearances`, `recordings_of_work`, its album's and its artist's prominence |

A recording's own signals are flat for 93% of them (`appearances` = 1), so most of its score
is inherited from its album and artist. It ranks the tracks of a well known artist above
those of an obscure one; it does not tell the hit from the b-side of one album, unless the
track has its own article or its work has many recordings. The response says which.

Known biases, stated in the response's documentation: MusicBrainz, Discogs and Wikipedia
cover Western and older music better; a recent viral track scores low until it has an
article; the score is a rank, so 97 against 99 means nothing.

**Acceptance.** A reference set of about 50 pairs (a well known artist or album against an
obscure one) curated by the owner, in `eval/`. The score must order at least 90% of the
pairs correctly (a proposed threshold, to be confirmed) before it is published. A recording
column `prominence SMALLINT` is added to `recordings`; albums and artists keep it in
`signals_json`.

### ListenBrainz

The only source of real play counts that is keyed by MBID, so the join is exact and no name
matching is involved. It is optional and comes last (R8), because it is a new download and
three things are unverified: which file holds the per-recording, per-artist and
per-release-group counts, its size, and how often it changes. The public dump documentation
lists `listenbrainz-public-dump.tar.zst` as holding "statistics derived from listens...
calculated from users, artists, recordings etc.", without a schema. The per-MBID API is not
a bulk route: 36.8M recordings would be as many requests. The first task of R8 is to read
the real dump and report its fields before any design is fixed. Like the library, it is
a stage that may be absent: a catalog without it simply has no `listens`.

### Storage

Recordings keep `appearances` as a column of `recordings`. Albums and artists get one small
table, with rows only where there is evidence:

```sql
CREATE TABLE signals(
  kind TEXT, mbid TEXT, signals_json TEXT, PRIMARY KEY(kind, mbid)) WITHOUT ROWID;
```

A library track served from `tracks` takes its `appearances` from `recordings` by recording
MBID, when it has one.

### Other public dumps not downloaded today

Checked on 2026-12-07 against the official listings.

| Dump | Verified | Gives | Cost |
|---|---|---|---|
| MusicBrainz JSON `work.tar.xz` | listed in `json-dumps/20261205-001001/`, 680 MB | work-to-recording relations, so `recordings_of_work` (covers and versions); work language and type | trivial; same extractor pattern, same host as the dumps we fetch |
| MusicBrainz JSON `event.tar.xz` | listed, 49 MB | concerts and festivals with performers, dates and places: `events` per artist | trivial |
| MusicBrainz JSON `series.tar.xz`, `instrument.tar.xz`, `area.tar.xz` | listed, 31 MB, 459 KB and 34 MB | series membership (box sets, "best of" lists), instrument names, area hierarchy | not needed yet |
| Wikimedia `pageviews-YYYYMM-user.bz2` | listed for 2026-11: 3.86 GB (`-automated` is 12.9 GB and is not wanted) | page views per article per month: the strongest public proxy for how well known an artist, album or song is | about 4 GB per month; a 12-month window is about 46 GB. The monthly line format is not documented in the readme and must be read first |
| AcousticBrainz high-level and low-level dumps | the official page lists 29,460,584 submissions (2022-07-06) and the two JSON dump types; sizes are not on the page (a 2015 paper put the whole set at about 118 GB) | per recording MBID: BPM, key, danceability, mood and genre estimates, so `TrackAudioFeatures` without a library | large; R8, and it is not the same analysis as Crate's |
| ListenBrainz public dump | `listenbrainz-public-dump.tar.zst`, described as statistics derived from listens "by users, artists, recordings etc."; the schema could not be read | real listen counts per MBID | unknown size; R8 |
| MusicBrainz canonical data dump | not reachable when checked; a mapping of each release and recording to one canonical version | would replace the own edition order of section 3, decision 4 | read it before R2 |
| Million Song Dataset metadata | the paper lists artist familiarity, artist hotness and song hotness; the current download location was not found | 2011 popularity numbers for about a million songs | low value, not planned |

### More from the dumps already downloaded

Sampled on 2026-12-07 from the start of each archive (not representative). None of this is
extracted today.

| Entity | Field | What it gives |
|---|---|---|
| release | `text-representation.language` (85% `eng` in the sample), `script` | a language facet for albums and recordings |
| release | `cover-art-archive` (72% had a front image) | whether cover art exists, and its count |
| release | `relations`: producer, mastering, photography, instrument | credits |
| recording | `relations`: `performance` to a work (65% of recordings), `recorded at` a place, `mix` and `engineer` credits, `phonographic copyright` label | the work link for covers and versions, recording locations, credits |
| artist | `relations`: `member of band` and `main performer at event`, plus instrument, vocal, producer and conductor credits on recordings | band membership beyond what `memberships.py` reads, live activity, credits |
| artist | `gender`, `ipis`, `isnis`, `annotation` | identity data and a free-text note |
| Wikidata | the six claims kept today; the rest of an entity's claims (awards, occupation, instrument, citizenship, official site, streaming IDs) | awards count as a prominence signal; biography facts |
| Discogs | releases: formats and their descriptions (LP, 12", reissue, limited), credits, barcodes; artists: profile text, real name, aliases, members; labels: parent and sub-labels | a richer `version` facet, bios, the label hierarchy (the labels dump is not extracted at all) |

Each row becomes its own small task in R6; none changes a profile. A new field on a profile
needs the owner's approval, so facts such as language or credits start as signals or
`external_ids`-style blocks in `meta`.

## 7. Phases

| Phase | Content | Accepted when |
|---|---|---|
| R0 | prototype on a 1M-recording sample, in a new snapshot directory | the table size and the merge time are measured and the projection to 36.8M fits the disk and the rebuild target |
| R1 | extraction of the wider `tracks` table; parser tests with small samples | a sample and a real slice decode, with the malformed-record limit unchanged |
| R2 | `src/merge/recordings.py`, `recordings.parquet`, manifest | tests for the representative release, placeholder artists, missing titles and the library overlap pass |
| R3 | builder, coverage, service routes, health | tests pass; an old catalog without the table is still served; real responses shown to the owner before any upload |
| R4 | `README.md`, `deploy/README.md`, the catalog design sections 7 and 14, Crate's `docs/technical/crate-brain.md` | the library-optional section no longer lists tracks as library-only |
| R5 | full rebuild end to end, with the owner's permission | size, time and coverage measured and reported as measured |
| R6 | the other signals of section 6 and `external_ids`: ratings, Discogs versions, sitelinks and titles, the `work` and `event` dumps, links, and the extra fields of "More from the dumps already downloaded" | each appears in `meta.signals` with its source; the profiles and metrics are unchanged |
| R7 | Wikipedia pageviews and `prominence` (6.1) | the reference set is ordered correctly at the accepted threshold; a catalog without pageviews still builds, with a lower `coverage` |
| R8 | ListenBrainz and AcousticBrainz, optional | each one's real files and fields are documented first; a catalog without them still builds and serves |

R0 gates the rest: if 36.8M rows do not fit, the table design is reworked (blob keys, a
narrower index) before R1, not the scope.

## 8. Tests

- Parser: a track with a Various Artists release credit and a real recording credit; a
  recording without a credit; a multi-disc release; a release with no tracklist; a track
  with a `length` of `null`.
- Merge, on tiny Parquet fixtures: the same recording on three releases picks the oldest
  official one; an unofficial-only recording is absent; a placeholder first artist drops the
  row and is counted; a title mark (`Live at ...`) reaches the facets; a recording with
  no title is dropped.
- Library overlap: a recording in both layers is served from the library row, field for
  field as before; a library track without an MBID is unaffected.
- Builder and coverage: a catalog built with `--library off` from fixtures has `recordings`
  rows and no `tracks` rows; `--min-recordings` stops a truncated build.
- Signals: `appearances` counts a recording once per release group however many editions
  carry it; a rating without votes is omitted; a catalog without the `signals` table answers
  as before; `meta.signals` is absent, not empty, when there is no evidence.
- Service: lookup by MBID, `found`, `ambiguous`, 404, batch, health counts; a catalog
  with no `recordings` table answers as before. The assembled profile validates against
  `TrackProfile`.

## 9. Risks

- **Size and time** are projections until R0. The albums merge took 1,004 s and the
  publication 416 s on 2026-12-04. No estimate is made for the recordings: they are 36.8M
  rows against far fewer albums, so R0 measures the merge on the sample before any
  projection.
- **Release extraction gets slower** because more fields are decoded from a 24 GB archive.
  `msgspec` parsed 609-723 MB/s per core on 2026-12-03, so decoding more fields should
  stay small next to xz decompression; R0 measures it.
- **Ambiguity** is real: the same title by the same artist recurs across live and studio
  recordings. The API reports `ambiguous` instead of choosing.
- **Duplicate recordings** exist in MusicBrainz (the same performance entered twice). They
  are different MBIDs and stay separate.
- **Signals mislead if misread.** `appearances` is breadth, `rating` is a handful of votes.
  Each carries its name and source, and none is combined with another.
- **Disk:** a version grows by the table's size, and at least three are kept when
  publishing. Check the free space before R0 and R5.
