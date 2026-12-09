# AGENTS.md

Instructions for the agents working on `crate-brain`.

## What we are building

A precomputed music catalog and an API that return facets of artists, albums and library
tracks in milliseconds, without a GPU and with the greatest possible coverage. Read
before changing anything:

1. [`README.md`](README.md): actual status, commands and limitations.
2. [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](docs/superpowers/specs/2026-12-03-music-catalog-service-design.md): design.

The goal is a very large, curated brain of the music industry: every artist, release and
label the open sources let us consolidate, with facets and evidence for each. A Crate
library is never a requirement and never a limit. It only marks priority and adds local
tracks. A new user must be able to build the whole catalog from the public dumps alone
(`make catalog`), with no Crate and no Postgres running. Do not add a step, a table or a
feature that cannot work without a library; if some part still needs one, say so in the
README.

The SFT/QLoRA of an SLM is shelved. Do not generate more training datasets or
launch trainings unless asked.

## Critical rules

### Processes and data

- Before running an ETL, look at what is running:
  `ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep`.
- Do not stop, restart or relaunch an import without express permission. Each permission
  is valid for that action.
- Exception approved with the phase 2b plan (2026-12-04): the monthly runs
  of the update timer (`deploy/`), with their deletions of replaced dumps,
  automatic snapshots and old catalogs. Enabling it is done by the user. Resuming or
  relaunching a failed run, or updating by hand, still needs permission.
- Before saying that something can be resumed, check the saved checkpoint (table or
  manifest) and that the in-memory process is writing it. A process launched before
  a code change keeps running the old code. Work has already been lost by
  not checking.
- Do not open for writing a DuckDB that another process has in use. If it is locked,
  say so; do not invent counts.
- With active imports, run analyses and tests with `nice -n 19 ionice -c3` and
  write to a temporary directory.
- Do not delete or overwrite anything in `data/` without permission. Check the free space
  before generating large outputs.
- The working database is the local Postgres (`127.0.0.1:55439`). Do not connect to
  production servers without an express request in the current conversation.

### Contract with Crate

- The metrics in `src/service/metrics.py` (`METRIC_NAMES`, types and label values)
  are a contract that Crate reads. Changing them requires changing Crate at the same time (its dashboard and its
  rules) and updating the "Metrics" table in `README.md`.
- A label never carries an open value (requested paths, identifiers, queries):
  only closed sets.
- Merging into `main` publishes `ghcr.io/<owner>/crate-brain:<sha>` (`build-image.yml`).
  Merging, pushing or launching a workflow requires express permission, and each permission
  is valid for that action. Crate pins the image by the digest that the job prints.

### Memory

- Loading complete dumps is forbidden (`json.load`, `ElementTree.parse`).
- Use `tarfile` line by line (`src/etl/streaming_tar.py`), `iterparse` freeing the
  element and its previous siblings, `ijson`, DuckDB or SQLite.
- For bulk loads write Arrow or Parquet batches. Do not use `executemany` in DuckDB.

### Identity

- `artist_mbid` is the canonical key. Normalized names are the last resort,
  only with a single candidate, and the join is marked with low confidence.
- Discogs is joined from the MusicBrainz relations towards `discogs.com/artist/<id>`.
- Wikidata is joined by P434.
- The local library sets priority; it never limits which artists are imported.
- A local artist without an MBID is joined by name only with a single candidate (`name_match`);
  otherwise it keeps `local:<entity_uid>`.
- Deduplicate tracks by recording MBID, then by Chromaprint fingerprint and finally by
  local ID.

### Veracity

- Do not invent facets. Without evidence: `null` or `[]`.
- Each non-empty facet keeps source and confidence.
- `sonic_peers` comes only from Bliss vectors. Other similarities go in another field.
- For solo artists, MusicBrainz's `life-span` is birth and death, not career.
- Profiles comply exactly with `ArtistProfile`, `AlbumProfile` and `TrackProfile`
  (`src/dataset/schema.py`). Changing those contracts requires approval.
- From `src/merge/scenes.toml` only the scenes with `reviewed = true` are published; do not
  mark any without review by the user. The discarded ones stay with
  `reviewed = false`. Separately, the nine fixed names in `SCENES`
  (`src/merge/taxonomy.py`) are published from tags and P135 without going through review:
  `madchester`, `detroit techno`, `seattle grunge`, `east bay punk`,
  `bristol trip hop`, `motown`, `riot grrrl`, `new york punk` and `c86`. Six of them
  are also unreviewed entries in `scenes.toml` (all except `madchester`, `motown`
  and `riot grrrl`); their place, era and sound rule is not applied until they are reviewed.

### External services, secrets and publishing

- Do not send requests to Gemini or any other paid API without express approval.
  `run_gemini_pilot.py` only sends with `--execute`; without it, it is a simulation.
- Keys go in environment variables, never in files or in the chat.
- `data/` and `.venv/` are not versioned. `crate-prod.dump` contains production data.
- Do not write server addresses, credentials or personal data in the repository.
- Do not publish derived data before reviewing the licenses of each source.

## Way of working

- Architecture changes: design and plan approved before implementing.
- New code with tests in `tests/`. Test the parsers with small samples, never
  with the complete dump.
- Rust is postponed, not ruled out: see the design's risks before proposing it.
- Present estimates as such, separate from what was measured.
- When reporting on an ETL state: process, time, last confirmed checkpoint and what
  could not be checked.
- If you change the status, the commands or the limitations, update `README.md`.
- Documentation, code, identifiers, docstrings and messages in English. (Dated plans and
  specs under `docs/superpowers/` written before 2026-12-07 stay in Spanish as records.)

## Code conventions

- Python with type annotations and `from __future__ import annotations`.
- One extractor per source in `src/etl/`, with `argparse` and resumption from the
  manifest of `src/etl/snapshot.py`.
- MusicBrainz JSON is decoded with typed `msgspec` structures.
- Run from the root as a module: `.venv/bin/python -m src.…`.
- Atomic writing: temporary file and rename.
- Strict Pydantic models (`extra="forbid"`) for everything that is published.
- Dependencies in `requirements.txt` with version bounds.

## Layout

| Path | Contents |
|---|---|
| `src/etl/` | extractors, snapshots and acoustic aggregation |
| `src/merge/` | taxonomy, scenes, evidence, facet rules and canonical tables |
| `src/catalog/`, `src/service/` | SQLite catalog and local API |
| `src/eval/`, `eval/` | evaluation, scene report and reference set |
| `src/common/` | shared utilities |
| `src/update/`, `src/publish/`, `deploy/` | updating with new dumps, sending and activation on the server |
| `src/dataset/` | Pydantic contract; shelved ChatML generators |
| `src/distillation/` | Gemini pilot |
| `data/`, `data/processed/` | dumps and derivatives |

## Verification

```sh
.venv/bin/pytest -q                                              # without dumps or Postgres
.venv/bin/python src/distillation/run_gemini_pilot.py --limit 3   # simulation, no network
docker compose ps
```

A change in extractors, rules or catalog is considered good when the tests pass.
To check it with real data, use a new snapshot directory.
