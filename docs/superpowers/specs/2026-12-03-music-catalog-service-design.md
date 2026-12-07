# Design: precomputed music catalog

Date: 2026-12-03. Status: approved on 2026-12-03. Phases 0 and 1 built and published
([plan](../plans/2026-12-03-catalog-phases-0-1.md)); phase 2 approved that day and
built and published on 2026-12-04 (`2026-12-03-5`), with the rebuild goal
not yet demonstrated end to end
([plan](../plans/2026-12-03-catalog-phase-2.md), section 14); phase 2b proposed, not
approved (section 15). The detailed status is in the repository's `README.md`.

## 1. Goal

Given an artist, return in milliseconds and without a GPU a JSON of cultural,
historical and acoustic facets; since phase 2, also profiles of albums and of the
library tracks. Coverage must be as broad as the sources allow, not only the
local library.

The deliverable is a **service with its database**, not a model. The previous plan
(SFT/QLoRA of Qwen 2.5 3B) is parked until we measure which queries the
catalog does not cover.

### Assumptions to confirm

- The main consumer is Crate, through a local HTTP API.
- The service runs on a machine of our own, CPU only.
- When there is no evidence, the right answer is `null` or `[]`.

### Success criteria

Targets set before implementing. The phase 2 build (2026-12-04) meets
artists, resolution, sources, memory and latency, including that of albums and tracks; see
"Results" in the `README.md`. The rebuild time is not demonstrated end to
end: it has only been estimated per stage (about 2 h 10 min).

| Criterion | Target |
|---|---|
| Artists with at least one canonical genre | 700,000 or more |
| Local library artists with an MBID that resolve | 100% |
| p95 query latency by MBID or name, on CPU | under 50 ms |
| Non-empty facets with a recorded source | 100% |
| Rebuild from the dumps, phases 1 and 2 | under 12 h |
| Maximum memory of each ETL process | under 4 GB |

## 2. Evidence that motivates the change

Measured on 2026-12-03 on the dumps in `./data`.

| Measure | Result |
|---|---:|
| Artists in MusicBrainz | 3,054,843 |
| With artist tags or genres | 274,886 (9%) |
| Adding the tags of their `release-group` | 621,667 (20%) |
| Adding Discogs `masters` styles | 757,475 (25%) |
| Of the latter, with some origin data | 539,230 |
| MusicBrainz artists with a link to Discogs | 1,288,024 |
| Discogs artists with a MusicBrainz URL | 2,641 of 10,327,729 |
| DuckDB write with `executemany` (20,000 rows) | 288 rows/s |
| DuckDB bulk write with Arrow (same rows) | 46,903 rows/s |

The coverage figures count tags without normalization; some are not genres. The write
test used an empty table with a primary key and does not measure the whole pipeline.

On the model approach: [Gekhman et al.](https://arxiv.org/abs/2405.05904) associate
fine-tuning on new facts with more hallucinations, and
[Mallen et al.](https://arxiv.org/abs/2212.10511) observe that retrieval beats
the model's memory on unpopular entities.

## 3. Architecture

```
dumps (./data)             local Postgres (library and audio)
      │                                │
      ▼                                ▼
streaming extractors ──► Parquet per source and snapshot
                                       │
                                       ▼
                         merge and facet rules (DuckDB)
                                       │
                                       ▼
                    catalog.sqlite (read-only, versioned)
                                       │
                                       ▼
                        HTTP API (resolution and query)
                                       │
                                       ▼
                          log of uncovered queries
```

Each block has a single responsibility:

| Unit | Input | Output |
|---|---|---|
| `src/etl/` | a dump or Postgres | Parquet files of that source |
| `src/merge/` | Parquet of all sources | canonical tables of artists, albums and tracks, with provenance |
| `src/catalog/` | canonical tables | validated `catalog.sqlite` |
| `src/service/` | `catalog.sqlite` | HTTP API (FastAPI) |
| `src/eval/` | catalog, local library and reference set | quality and scene reports |

It is published in SQLite because the service runs point, concurrent, read-only
queries, with FTS5 text search. DuckDB stays in the merge.

## 4. Identity

1. `artist_mbid` is the canonical key.
2. Discogs is joined by the `discogs.com/artist/<id>` link in the MusicBrainz
   relations. The reverse URL, from Discogs to MusicBrainz, is only a complement.
3. Wikidata is joined by property P434.
4. Normalized text is the last resort, only if the candidate is unique. The join
   is marked `name_match` with low confidence.
5. A Discogs link shared by several MBIDs is not used to merge facets.
6. All MusicBrainz artists go into the catalog, whether or not they have facets, so
   their name can be resolved.
7. Artists that exist only in Discogs come in later with ID `discogs:<id>`.
   A library artist without an MBID is joined by name or alias (rule 4) if the
   candidate is unique, no other local artist occupies it and the countries do not
   contradict each other; otherwise it comes in with ID `local:<id>`.
8. Belonging to the local library is an attribute (`local_priority`), never a filter.
9. If two library artists share an MBID, their acoustic data is not assigned
   until it is resolved.

## 5. Extraction and snapshots

- Streaming is mandatory: `tarfile` line by line and `iterparse` freeing elements.
- Each extractor writes batches with `pyarrow` to
  `data/processed/snapshots/<date>/<source>/<table>-NNNNN.parquet`; the parts of
  `local_library` go in a subdirectory of `local_library/`, one per extraction.
- Each part is written to a temporary file and renamed when finished.
- A manifest per source records the dump (name and size), the complete parts,
  the last confirmed line or record and whether it finished.
- On resume, the dump is decompressed from the start and the confirmed records are skipped.
  The local library has no dump and does not resume: a new extraction only replaces
  the previous one when it finishes.
- The extractors do not share an output file, so they can run in parallel.
- `executemany` is not used for bulk loads.
- Incremental update is kept in a different way: the canonical rows of artists
  and albums carry a content hash (those of tracks and names do not), and the changed
  artists come from comparing two canonical directories. This replaces the current
  `*_entity_hashes` and `*_changes` tables.

### What is extracted

| Source | Content | Phase |
|---|---|---|
| MusicBrainz `artist` | name, aliases, type, area, dates, tags, genres, links; unfiltered | 1 |
| MusicBrainz `release-group` | credits, type, first date, tags, genres; since phase 2, title and Discogs master | 1 |
| Discogs `artists` and `masters` | names; styles and genres per artist | 1 |
| Local Postgres | artists, genres, acoustic profiles and Bliss neighbors; since phase 2, tracks | 1 |
| MusicBrainz `release` and `label` | status, date, country, labels, number of tracks and recordings; label names and links to Discogs | 2 |
| Discogs `releases` | artists, master, year, country, labels, styles, genres and unofficial flag. The `labels` dump is not extracted: each release carries the label name and ID | 2 |
| Wikidata | P135, P136, P264, P495, P740, P1412 of the entities with P434 | 4, brought forward to 1 |
| Last.fm | weighted tags | 4 |
| AcousticBrainz (to be downloaded) | BPM, key, danceability, mood per recording | 5 |

## 6. Facet rules

The models do not invent facets. The weights and thresholds are initial values that are
calibrated against the evaluation set.

| Facet | Rule |
|---|---|
| `artist` | canonical MusicBrainz name |
| `origin.country` | MusicBrainz `country`; if missing, Wikidata |
| `origin.city` | MusicBrainz `begin-area` if it does not match the country. In the reviewed sample the area does not indicate its type, so confidence is medium until it is checked against the `area` dump |
| `era.active_decades` | decades with original releases (album, single or EP; no compilations, live or remixes) according to `release-group` (those without any official release do not count), up to the year of death or dissolution; for groups the formation decade is added. For people, `life-span` is birth and death and does not count as activity |
| `era.peak_era` | decade with the most studio albums, with a minimum of 3; otherwise `null` |
| `genres` | weighted vote: artist tags 1.0; `release-group` 0.8; Discogs `masters` 0.8; Wikidata 0.6; Last.fm 0.4. Score: `Σ(weight × proportion) / Σ weights of the sources that contribute some genre`. At most 5 genres with 0.15 or more; if none reaches it, the first is kept with low confidence |
| `scene` | tags classified as scene and P135 labels that the taxonomy recognizes as a scene, with the taxonomy name. Since phase 2, also place, era and sound rules from a reviewed dictionary (section 14) |
| `labels` | up to 5, only from official releases in both sources. MusicBrainz counts distinct `release-group` with some official release of that label; Discogs, distinct masters (or the release if it has no master) of the artists of the join, without the releases marked `Unofficial Release`. The count of a label is the maximum of the two sources, and ties break by name. Confidence high if all the labels shown are in both sources; medium if not. `[no label]` and `Not On Label` are excluded. Without labels from releases, Wikidata with low confidence |
| `language` | Wikidata; if there is no data, `null`. The language of the text of a release is not used |
| `mood` | local audio with a mean of 0.5 or more (`acoustic` and `electronic` are not moods); then AcousticBrainz; then tags. At most 4 |
| `rhythm` | local audio; then AcousticBrainz; otherwise `null` and `[]` |
| `sonic_traits` | local audio and tags classified as sonic trait |
| `sonic_peers` | only Bliss neighbors from the local library, at most 5; outside it, `[]` |

Wikidata was brought forward on 2026-12-03. Since phase 2, P264 only gives `labels` to artists
without labels from releases: up to 5, with low confidence and without the generic values
`[no label]`, `Not On Label`, `independent record label` and `independent music`. The
key of a label is its MBID. A Discogs label linked from a single MusicBrainz label
takes that MBID; if several link it, it takes, for each artist, the one most
used by that artist's MusicBrainz releases; with none, and for any other
label, its normalized name without the ` (n)` suffix. The keys of an artist with the same
visible name are a single label: each source keeps its higher count and the
name of the key with an MBID prevails. The styles of Discogs releases (also the unofficial
ones) vote as `discogs` only if the artist has no styles from masters. A
snapshot without release sources is merged all the same: without labels from releases and without
official status in the `release-group`. A `discogs_release` extracted without the `unofficial`
column stops the merge: it has to be extracted again. P135 mixes scenes with artistic movements and ideas, so
a label only counts as `scene` if the taxonomy recognizes a scene in it, and
the taxonomy name is used (`baroque music`, `romanticism` or `atheism` give
nothing). A P136 label only votes genre if, whole, normalized and without an optional
trailing `music`, it is a known term or alias (`alternative rock music` yes; `abstract art`
no). `language` takes the first P1412 claim, always with low confidence: they are the
languages a person speaks, writes or signs, not necessarily those they sing in.
`origin.country` falls back to P495 when MusicBrainz does not give it. Similar artists by listens,
if added, will go in a field different from `sonic_peers`.

The local acoustic data is only used with 3 tracks or more and an MBID without collision.
The artist tags and album genres of the library vote genre as source
`local_library`, with weight 0.6. Every facet that receives data joined by name adds
`name_match` to its sources and drops to low confidence.

- A mood or trait taken from tags needs at least 5% of the artist's tag
  votes; at most 5 traits from tags. Words that are already part of a genre
  (`heavy metal`) do not count. If audio and tag traits are mixed, confidence is
  medium.
- `era.peak_era` carries its own provenance entry (`era.peak`) with low
  confidence. Since phase 2, decades and peak ignore the `release-group` without any official
  release, but the threshold is uncalibrated and mistyped reissues still count.
- The MusicBrainz wildcard artists (`Various Artists`, `[unknown]` and those with a name
  in brackets marked as *special purpose artist*) do not accumulate evidence, nor
  genres or library audio. A local artist is never joined to them by name and
  they do not appear in `sonic_peers`.

### Tag taxonomy

`taxonomy.py` classifies with fixed rules over a vocabulary that gathers the
own aliases, the genres that MusicBrainz marks as such and the Discogs `masters`
styles. The styles that describe a recording and not a genre (`vocal`, `comedy`,
`interview`…) are left out; the variants `&`, `and` and `n` are unified and the
MusicBrainz spelling is shown. The normalization of a tag also gives the country it names
(`origin_countries`, decided on 2026-12-04) with a demonym in English or Spanish, a
region or an abbreviation: also when it is part of a genre (`french house`), but not
when it names a language (`rap en español`) or a region of several countries (`latin`).
It recognizes decades in Spanish, and a reviewed scene adds its countries and the decades of its
years. None of this feeds the artists' facets, with one exception:
a decade in Spanish dates a bare `hardcore` and changes its genre vote (no case in
the entries of the 2026-12-04 merge). In phase 3
a frontier model classifies once the complete vocabulary
of tags (75,803 distinct analyses in the last profile build of the
previous pipeline) into canonical genre, scene, era, mood, sonic trait or noise. The
result is stored as a versioned, reviewable table. Sending paid requests
requires express approval.

### Labels in tag normalization

> **Superseded on 2026-12-05** by section 7 of the
> [facets and labels design](2026-12-05-facets-and-labels-design.md): tags only
> recognize the labels of the registry and the catalog no longer computes the `labels` table.

`GET /v1/tags/normalize` adds `labels`: the labels that the tag names, with the spelling
that the catalog publishes. If a label has several spellings, all are returned, the one with
the most artists first (`sub pop` → `Sub Pop Records`, `Sub Pop`). It does not change any facet
of artists, albums or tracks.

Decided on 2026-12-04: the output, the recognized labels, the table in the catalog, the
scope and comparison rule D. The latter replaces a first one, approved that same
day, in which a single word named the label if it was the whole tag, and a phrase without a
genre inside, anywhere: the audit with Last.fm tags refuted it.

**Which labels are recognized.** Those of the `labels` facet of at least 20 artists and all
those of the library artists, both those of their facet (which stays at 5) and
those of the editions of their albums. Measured on 2026-12-04 on the `2026-12-04` catalog:

| Origin | Names |
|---|---:|
| facet of 20 artists or more | 20,011 |
| added by the facet of library artists | 1,348 |
| added by editions of library albums | 2,489 |
| **total** | **23,848** |

The artist facet has 447,017 distinct names. `Soñua` (9 artists) comes in through the
library. `Factory Records` (12 artists, none local) does not come in, although
`factory records` returns the spelling `Factory` (59).

**Rule (D).** The key of a label is its normalized name without the trailing suffixes
`records`, `record`, `recordings`, `music` and `discos`. A **label word** is
`records`, `record`, `recordings`, `discos` or `label`; `music` is not one. A multi-word
key is **common** if it is a genre of the vocabulary, a mood, a trait, a
demonym, region or abbreviation, a non-genre term, or is in the list of common
phrases in `src/merge/labels.py`. Scenes do not count.

| Form in the tag | When it names the label |
|---|---|
| key or full name followed by a label word, or full name that contains it | anywhere |
| multi-word key that is not common, without a label word | only if it is the whole tag |
| single-word key, without a label word | only if it is the whole tag and is in the list of single-word labels |
| labels from the list that keep the genre (`sub pop`) | anywhere, with or without a label word |

- List of single-word labels: `4ad`, `dischord`, `epitaph`, `factory`,
  `island`, `motown`, `soñua`, `virgin` and `warp`.
- A label cannot take only part of the name of a genre: `hip hop records` does not
  name `Hop Records` (added after the branch review, on 2026-12-04).
- A label without a genre inside keeps its words: they do not also give mood, trait or country.
- A label with a genre inside returns label and genre (`classic metal`); `sub pop` also
  keeps the genre (`sub pop grunge` no longer gives `pop`).
- A list of filler names is never a label: `white label`, `no label`,
  `independent`, `unknown`, `official`…

**Collision audit** (23,848 names, 22,441 keys: 10,240 single-word and
12,201 multi-word, 1,068 of them with a genre inside; 123 keys equal to a genre).

Artist–tag pairs in which a label **without a label word** would be asserted. Not all are
errors: some really do name the label.

| Rule | Genres of library artists (6,859 pairs, 843 tags) | Last.fm tags of the library (79,459 pairs, 33,355 tags) |
|---|---:|---:|
| A, the approved one, with 122 common words taken from the MusicBrainz tags | 0.34% (15 keys) | 5.37% (1,296 keys) |
| C, a single word only with a label word | 0.19% (7 keys) | 0.39% (153 keys) |
| **D, the chosen one: C plus the list of single-word labels** | **0.23% (9 keys)** | **0.43% (159 keys)** |

- With A, of the 30 most frequent keys in Last.fm (`favorite`, `amazing`, `best`,
  `memories`, `nice`, `perfect`…) only `motown` seems to name the label (manual reading).
  No list of common words covers that: there are 1,312 single-word labels with
  100 artists or more outside the list. A minimum number of artists does not separate them either: `King`
  (1,276) and `Delta` (519) sit next to `Island` (1,102) and `Motown` (530).
- With D, of the 30 most frequent in Last.fm about 10 look like labels (`motown`,
  `def jam`, `ninja tune`, `studio one`…) and the rest are phrases (`stand up`,
  `i feel good`, `at ease`). In the library, 8 of the 9 look like labels.
- Labels seen only in library editions cause 37 of the appearances without a
  label word under D in Last.fm (of about 340) and 1 in the library genres.

**Where it lives.** The catalog gains the table `labels(name, artists)`, computed when
building it; the comparison rules live in the code and changing them does not force a
rebuild. A catalog without the table serves `labels: []`. The merge does not use labels
when normalizing tags.

**Scope.** Only tag normalization. The artists' genres do not change: the tags
that match the 282 labels of 50 artists or more with a genre inside appear in
43 artists and 56 `release-group` (48 distinct tags, such as `classic metal`,
`a state of trance` or `grand piano`).

## 7. Output contract and API

`profile` complies exactly with `ArtistProfile` of `src/dataset/schema.py` (`AlbumProfile`
and `TrackProfile` for albums and tracks). Provenance goes apart, in `meta`, so as not to
alter those schemas. Artist example:

```json
{
  "status": "found",
  "profile": {
    "artist": "Example Band",
    "origin": { "city": null, "country": "Spain" },
    "era": { "active_decades": ["1990s"], "peak_era": null },
    "genres": ["post rock"],
    "scene": [],
    "labels": [],
    "language": null,
    "mood": [],
    "rhythm": { "tempo_profile": null, "feel": [] },
    "sonic_traits": [],
    "sonic_peers": []
  },
  "meta": {
    "id": "00000000-0000-0000-0000-000000000000",
    "catalog_version": "2026-12-03",
    "local_priority": false,
    "facets": { "genres": { "sources": ["musicbrainz"], "confidence": "high" } }
  },
  "alternatives": []
}
```

| Endpoint | Use | Phase |
|---|---|---|
| `GET /v1/artists/{id}` | query by MBID | 1 |
| `GET /v1/artists?q=<name>` | resolution by name or alias | 1 |
| `GET /v1/tags/normalize?q=<tag>` | `80s spanish rap` → era, country of origin and canonical genre; `sub pop grunge` → label and genre | 1 |
| `GET /v1/health` | version, counts and missing sources | 1 |
| `GET /v1/albums/{rg_mbid}` | album by `release-group` | 2 |
| `GET /v1/artists/{id}/albums?limit=&offset=` | albums of an artist by first date | 2 |
| `GET /v1/albums?artist={id}&q=<title>` | album by artist and exact normalized title | 2 |
| `GET /v1/tracks/{recording_mbid or entity_id}` | library track | 2 |

Resolution by name: exact name or alias matches, together; only if there is
none, FTS5 search. With several exact candidates the first is returned only if it
has at least ten times more `release-group` than the second; otherwise `status` is `ambiguous`,
`profile` is `null` and `alternatives` lists candidates with country, dates and
disambiguation. A merely approximate match is never returned as `found`.

A missing artist returns 404 with `status: "not_found"` and is recorded in the log of
uncovered queries.

## 8. Errors and publishing

- A malformed record is counted and its position is saved; if it exceeds 0.1% of the
  source, the extractor fails. Wikidata only decodes part of the lines, so
  its 0.1% is measured over the decoded ones, in each pass and also after resuming.
- A truncated file or one with a compression error makes the whole source fail.
- The merge only reads sources whose manifest indicates they finished. The missing ones
  are noted in the catalog version.
- The catalog is built in a temporary location, validated (integrity, facets with a source,
  counts and control cases) and published with an atomic rename. By default the
  two previous versions are kept and, in that publication, the one that was
  in service (section 14).

## 9. Tests and evaluation

- Unit tests of each facet rule and each parser with small samples.
- Resume test: interrupt an extractor and compare with a complete pass.
- A set of 100 hand-verified artists, with popular artists, long-tail ones,
  namesakes, soloists and library artists. The Gemini pilot sample
  can serve as a starting point, but today it is unreviewed.
- Precision and coverage per facet are measured, and p95 latency.

## 10. Phases

| Phase | Content | Accepted when |
|---|---|---|
| 0 | version control, `.gitignore`, tests | the tests run clean |
| 1 | bulk write, phase 1 sources, correct join with Discogs, catalog and API | meets coverage, resolution and latency |
| 2 | releases, labels, scenes, albums and tracks | `labels` comes from real releases and the rebuild meets the time |
| 2b | integration with Crate and automatic update (section 15) | Crate uses the catalog without overwriting curated data and a single command updates it |
| 3 | tag taxonomy with a frontier model | improves the precision of genres and scenes in the evaluation |
| 4 | Wikidata (brought forward), Last.fm expansion, Discogs-only artists | improves `language`, `scene` and coverage |
| 5 | AcousticBrainz, popularity and similar artists by listens | licenses confirmed |
| 6 | decide whether a model fallback is needed | there is data from the log of uncovered queries |

There is an implementation plan for phases 0 and 1 and another for phase 2.

## 11. Existing code

| File (in `src/`) | Fate |
|---|---|
| `etl/streaming_tar.py` | reused |
| `etl/parse_*.py` | replaced by the `etl/extract_*.py` extractors; they are kept. The places and the Discogs labels dump have no replacement |
| `etl/incremental.py` | `content_hash` is reused; the change tables are only used by the old importers |
| `etl/aggregate_audio_features.py` | `extract_local_library` reuses its computation; output to Parquet |
| `etl/enrich_lastfm.py` | reused in phase 4 |
| `merge/genre_normalizer.py` | reused |
| `merge/build_master_kb.py` | replaced by the new merge |
| `merge/build_music_entity_profiles.py` | tracks reuse its query and its profile; albums have a new rule (`merge/albums.py`). Its output does not change |
| `dataset/schema.py` | output contract |
| `dataset/build_entity_sft_dataset.py` | parked |
| `distillation/` | repurposed to taxonomy and evaluation |

## 12. Transition

When this design was written there were two active imports, Discogs artists and MusicBrainz
releases. The first finished on 2026-12-03 and the second was stopped that day without
completing. The catalog does not use their databases: since the old releases importer did not
store recordings or tracks, `extract_mb_releases` read the dump again.

## 13. Risks and open questions

- **Licenses.** Discogs, Last.fm, Wikidata, MusicBrainz and AcousticBrainz have
  terms that must be reviewed before distributing the catalog. The AcousticBrainz
  download page does not state a license.
- **AcousticBrainz** is discontinued, with dumps from 2022, and does not use the same
  analysis as Crate.
- **Last.fm** only covers 4,833 tracks and 2,334 artists today, through the bridge of
  `lastfm_subset.zip`. The full metadata database of the Million Song Dataset could
  extend it; its availability could not be verified.
- **Wikidata:** the risk of the old importer (Python `bz2` decompression over
  about 100 GB) was resolved with `extract_wikidata`, which decompresses in parallel with
  `indexed_bzip2`; it takes about an hour.
- **Rust, postponed but not discarded.** On 2026-12-03 a Rust prototype
  (`serde_json`, one thread) parsed at 604–621 MB/s per core and Python with typed
  `msgspec` at 609–723 MB/s, against 88–93 MB/s with `json`. We stay on Python with
  `msgspec`. Reconsider Rust for Wikidata, for the Discogs releases or if the
  rebuild does not meet its target.
- **Disk:** with albums and tracks a version takes 8.45 GB (2026-12-04; those of phase 1,
  2.21 GB), and by default at least three are kept when publishing.
- **Popularity:** without it, the tie-break of namesakes is approximate.
- **Rebuild time:** extracting the new or expanded sources of phase 2
  took 39.6 min on 2026-12-03; on 2026-12-04, the merge took 1,004 s and the publication 416 s.
  The complete rebuild has not been run end to end: the per-stage estimate
  (`README.md`) is around 2 h 10 min.

## 14. Phase 2 detail

Approved on 2026-12-03 together with its plan,
[`../plans/2026-12-03-catalog-phase-2.md`](../plans/2026-12-03-catalog-phase-2.md); the
scenes were added as a task that day. The code is implemented and tested with
synthetic data, and on 2026-12-04 it was built with the real data and published
(`2026-12-03-5`: 3,054,869 artists, 4,368,882 albums and 136,662 tracks, 8.45 GB). At
acceptance, `labels` comes from releases and memory and latency are met. The
rebuild in under 12 h was measured afterwards, in the first real update
(2 h 52 min, without downloading Discogs or Wikidata). Precision is still unmeasured and of the
scenes draft there is only one reviewed definition.

- **Labels:** official MusicBrainz releases and Discogs releases not marked
  `Unofficial Release`, per distinct `release-group` or master, joined by the label
  link to Discogs. Wikidata remains as a fallback. Full rules in section 6.
- **Eras:** a `release-group` without any official release does not count.
- **Scenes** (decided on 2026-12-03): a scene is a place, an era and a sound,
  like Madchester or East Bay punk. Subcultures and ideologies do not count.
  A versioned dictionary defines name, aliases, places, genres and years. Only the
  reviewed definitions are published. An artist receives the scene by tag or P135 if the
  name or an alias is not already a genre, a mood or a trait; if it is, it keeps voting as
  such and the scene only comes from the rule (the nine names that the
  taxonomy already recognized stay as they were). The rule, with source `scene_rule` and
  medium confidence (low with `name_match`), only applies to groups: same country (and city, if
  the place has one), some genre of the scene, some active decade that overlaps its years
  and a debut no later than the last year. The debut is the lesser of the formation year
  and the first release that counts for the era. People and the other types only
  receive scenes by tag or P135: their city is the birth city. At most 5
  scenes, those from tag or P135 first. Basque radical rock counts as a scene even though it
  has a political identity (decided on 2026-12-04) and is the first reviewed definition.
  The draft (`src/merge/scenes.toml`, 105 scenes, 1 reviewed) is reviewed with
  `src.eval.scene_report`, which counts only
  groups with the type and the debut from a snapshot. A discarded definition is left with
  `reviewed = false`: a test requires between 100 and 150 entries.
- **Albums:** one `AlbumProfile` per `release-group` with a title and a known first credit
  that is not a wildcard artist; genres only from their own tags and official
  editions, at most 20. Editions are ordered by date; a partial
  date counts as the end of its period (`1971` goes after all the dated editions
  of 1971 and before 1972; `1971-08`, after the days of August) and those
  without a date go last. With the same date, those with a track list come first, then those
  with a label and then those with the most common track count and set
  of labels; the MBID only breaks ties so that the order is deterministic. The
  first in that order gives `track_count` and the label; if those tied with it disagree,
  that facet drops one degree of confidence.
- **Tracks:** only those of the library, with `TrackProfile`, linked by recording and
  release MBID (the track's or, if it has none, its album's). Publishing the ~41 M
  recordings is out of scope. The artist comes from the local identity (`artist_mbid` `null`
  with `local:<id>`; joined by name to MusicBrainz, or to the library without the exact
  name, low confidence and `name_match` in `artist_mbid`); a wildcard artist is not an
  identity and leaves `artist_key` and `artist_mbid` as `null`. `release_group_mbid` comes only
  from `mb_release` by the release MBID. Genres are read with the catalog taxonomy
  and moods with the local audio rule of the artists; `entity_id`, deduplication and
  confidence are those of the previous profile builder. Each non-empty facet carries
  source and confidence in `facets_json`; `release_group_mbid` says whether the release MBID was
  the track's or the album's, with less confidence in the second case. A `local_library` without
  the `tracks` table stops the merge, and a new extraction of `local_library` only
  replaces the previous one when it finishes.
- **Catalog:** `albums` and `tracks` tables; the new version and the two
  previous ones are kept (`--keep-previous`), and the one that was in service is never deleted
  when publishing. They prevent publishing, and therefore pruning, a non-empty facet without a source, album
  or track counts different from those of the manifest (they are the only ones that are
  compared against it), fewer artists than `--min-artists` or fewer albums than
  `--min-albums` (4,000,000; `0` deliberately publishes a canonical without albums). The
  routes are in section 7.

## 15. Phase 2b: integration with Crate and automatic update

Status: delivery 1 (`crate-brain`) is implemented according to its
[plan](../plans/2026-12-04-catalog-phase-2b-service.md); the others are pending. The
first real update was done on 2026-12-04, local only; there is no deployment or
installed timer. Confirmed on 2026-12-03: Crate
queries the catalog on demand and there will be album "Infer facets" with genres, decade and
label.
Confirmed on 2026-12-04: the service runs on the Crate server in its own container,
low-confidence facets are hidden, publishing to the server is
automatic, album "Infer facets" has an LLM fallback and Crate talks to the
service through a REST API. It runs after phase 2 and before phases 3 to 5.
It requires one plan per repository.
The design of
[artist, album and track facets](2026-12-05-facets-and-labels-design.md), approved on
2026-12-05, supersedes sections 15.5 to 15.7 and the labels of section 6.

### 15.1 Starting point in Crate (checked on 2026-12-03)

- `library_artists` stores MBID, country, area, dates and tags; the enrichment runs
  daily and when new content arrives.
- The MBID is taken from the first of five search results by name with a similarity
  of 80 or more (`app/crate/musicbrainz_ext.py`), so it may be wrong.
- PR #487, merged into `main` on 2026-12-03 (`ca057d8e1`), lets a raw tag be
  translated into a genre and a facet (`80s hardcore` → `hardcore punk` and era 1980s),
  adds artist facets (`scene`, `era`, `origin`, `label`) with confidence and
  provenance, the "Infer facets" action for review only and its use in smart
  lists, radio, Paths and start mixes. It adds migrations 173 to 178.
- "Infer facets" exists only for artists (task `infer_artist_facets`). Albums
  have "Enrich" (`process_new_content`), without facet inference.
- Periodic jobs are declared in `app/crate/scheduler.py`. The exploration did not
  find an "artist added" event to rely on.

Measured on the local copy of the library, with the phase 1 catalog (2026-12-03)
and with the phase 2 one (`2026-12-03-5`, 2026-12-04):

| Local artists (1,140) with | Phase 1 | Phase 2 |
|---|---|---|
| genres | 1,128 (1,080 with high or medium confidence) | 1,128 (1,080) |
| era | 1,101 | 1,101 |
| country | 1,077 | 1,077 |
| city | 836 | 836 |
| labels | 526, all of low confidence | 1,087, none of low confidence |
| scene | 27 | 15 |

Of 11,806 albums, 10,306 have a `release-group` MBID, 10,294 of them are in the
dump and 8,403 have some tag with positive votes. That is the maximum of albums with
a genre before applying the taxonomy.

### 15.2 Goal and success criteria

| Criterion | Proposed target |
|---|---|
| New artist with a correct MBID | its facets appear in under 24 h |
| Album with `release-group` MBID and data in the catalog | "Infer facets" proposes genres, decade and label without calling any model |
| Manual or approved data overwritten | none |
| Calls to the catalog inside a user request | none |
| Catalog off or not configured | Crate works the same as without it |
| Update with new dumps | a single command, no intervention except on failure |

### 15.3 Engines and served data

| Piece | Engine | Use |
|---|---|---|
| Build | Parquet and DuckDB | each update, on the workstation |
| Served catalog | read-only SQLite with FTS5 | API queries |
| Data applied to the library | Crate's Postgres | interface, radio, mixes and lists |

SQLite is used because in service nobody writes: it is a file (8.45 GB the one published on
2026-12-04, with albums and tracks), it adds no other database server, and it is published or
reverted by changing a link. Search by name does not tolerate typos. The API has
no authentication. The p95 of artist queries by MBID, name or partial
search, measured on the workstation on the catalog published on 2026-12-04,
is between 1.0 and 2.6 ms; it has not been measured on the server.

| Route | Status |
|---|---|
| `GET /v1/artists/{id}` | exists |
| `GET /v1/artists?q=` | exists |
| `GET /v1/albums/{rg_mbid}` | exists (phase 2) |
| `GET /v1/albums?artist=&q=` | exists (phase 2) |
| `GET /v1/artists/{id}/albums` | exists (phase 2) |
| `GET /v1/tracks/{recording_mbid or entity_id}` | exists (phase 2) |
| `POST /v1/artists/batch` | phase 2b: up to 200 artists with ID and name; indicates whether the name matches the name or an alias |
| `POST /v1/albums/batch` | phase 2b: up to 200 albums with ID, title and artist; indicates whether they match |

Since phase 2, an album response includes in `meta` the first date, whether there is an
official release and the confidence and sources of each facet, including genres, decade
and label.

### 15.4 Deployment

- The catalog is built on the workstation, which has the dumps. The
  server only receives `catalog.sqlite`.
- `crate-brain` is one more service of Crate's compose, on its internal network, with no published
  port and with the catalog mounted read-only.
- In this repository an option for the listen address (today fixed at
  `127.0.0.1`) and an image with only the service's dependencies are needed.
- Publishing copies to a temporary location, verifies a checksum and changes the link. The API already
  picks up the new catalog without restarting.

**Channel:** REST API over HTTP on the internal network (decided on 2026-12-04). Alternatives
considered:

| Channel | In favor | Against |
|---|---|---|
| REST API over HTTP on the internal network | already exists; Crate talks this way to other containers of its own; the catalog changes without touching Crate | an HTTP client and a network hop |
| SQLite file mounted in Crate's workers | no service or network | Crate would depend on the schema, name resolution would have to be moved or duplicated and each file change affects several containers |
| Queue in Redis | reuses the workers | question and answer through a queue is more complex and adds nothing at this volume |
| gRPC | typed contract | new tooling with no benefit at this volume |

### 15.5 Querying from Crate

New client, disabled if no URL is configured, with timeouts. All
calls come from background tasks, idempotent and cancellable, and what is received is
stored in Postgres.

| Moment | What it asks for | What it does with the response |
|---|---|---|
| Enrichment | the artist and the new albums | applies what is of high or medium confidence according to precedence |
| Artist "Infer facets" | the artist | proposes it for review |
| Album "Infer facets" (new) | the album | proposes it for review |
| First load and `catalog_version` change | the library, in batches | refreshes what is stored |

If the service does not respond, the task goes on without catalog data and the entity stays
pending. A daily maintenance job retries what is pending and checks
`catalog_version`.

### 15.6 "Infer facets"

**Artist.** The catalog is queried first. A dimension (`scene`, `era`, `origin`,
`label`) is covered if the catalog gives a value of high or medium confidence. The LLM is
used only for the others and receives the catalog values as starting data; if all
four are covered, it is not called. Low-confidence values are shown marked
and do not cover the dimension. Everything comes out in the same review dialog with its origin
(sources or model) and nothing is saved without approval. Without a catalog, it works as it does today.

With scene at 15 of 1,140 artists, almost all will keep calling the LLM. The initial
gain is that origin and era arrive with a source, not making fewer calls. What the
catalog does not cover feeds the phase 6 decision.

**Album.** New function in Crate, after phase 2:

- Genres: from the `release-group`'s own tags; they are not inherited from the artist.
- Decade: from the first date of the `release-group`, only if the response carries the facet
  `decade`.
- Label: those of the first official edition.
- There is no scene.
- Without a `release-group` MBID it is searched by artist MBID and title; only a unique
  candidate is valid and it is never applied without review.
- LLM fallback, as for artists: only for the dimensions without a value of high
  or medium confidence, with the catalog values as starting data and always for
  review. If all three are covered, it is not called. Automatic enrichment does not
  call the LLM.

### 15.7 Storage, precedence and identity

- Own table with entity (artist or album), facet, value, confidence, sources and
  catalog version. It is not written with the function that replaces the set of
  facets, because it would erase the curation, nor in `album_genres`, whose default
  origin is the tags.
- Precedence: manual, approved AI, catalog with high or medium confidence, old data.
  What is of low confidence is stored, but not shown outside the review nor does it feed
  radio or mixes.
- Artist mapping: `era` from the decades, `origin` from city and country,
  `scene` and `label` direct, lowercase as in Crate. Genre, mood, rhythm, traits
  and similar artists are stored; using them is left for a later delivery.
- If the name or the title does not match the MBID, nothing is applied and the entity stays
  listed for review.
- Before integrating, the `local:<id>` IDs switch to using `entity_uid`, stable across
  copies of the database.

### 15.8 Library data toward the catalog

Today a full copy of the production database is needed. Instead, a Crate job
will export in Parquet only what `local_library` uses: artists, aggregated audio,
genres and tracks. That way `crate-brain` no longer needs Postgres or the full dump.

### 15.9 Automatic update

- A single command: check for new dumps, download and verify, extract into a
  new snapshot, merge, build, validate and publish locally.
- Validation requires the control cases and that no facet that the served catalog
  gave to 1,000 entities or more drops by more than 2%; an intended drop is allowed facet
  by facet. If anything fails, the previous catalog stays in service.
- Each stage resumes. A `systemd` user timer launches it once a
  month and inhibits suspension while it runs (a suspension stopped the Wikidata
  extraction for three hours).
- Disk: two full sets of dumps do not fit. Each source is replaced after
  verifying its download; two snapshots are kept. This deletion is approved with the
  plan.
- Publishing to the server is automatic: after building and validating, the same
  command sends the catalog by `rsync` and, afterwards, its checksum. A server process
  verifies it, changes the link, checks the health of the service and, if it fails, goes back to
  the previous one; the workstation reads the result. The credential only transfers files to the
  catalog directory and is stored outside the repository.
- On the server the new version and the previous one are kept. With 8.45 GB per version
  about 25 GB free are needed while copying (estimate).

### 15.10 Deliveries

1. `crate-brain`: batch routes, listen option, image, update command
   with publishing to the server and timer. The album `meta` was already given by
   phase 2.
2. Crate, artists: table, client, query in enrichment and in "Infer facets",
   synchronization and a read-only administration view. Part of the facet model
   of PR #487; its migrations come after 178.
3. Crate, albums: query in enrichment and album "Infer facets" with
   LLM fallback.
4. Crate and `crate-brain`: library export.
