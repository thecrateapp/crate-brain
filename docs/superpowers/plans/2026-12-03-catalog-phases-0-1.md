# Catálogo musical, fases 0 y 1: plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** un catálogo SQLite con todos los artistas de MusicBrainz, sus géneros, origen, época y datos acústicos locales, servido por una API HTTP local.

**Architecture:** extractores en streaming escriben Parquet por fuente con checkpoint por manifiesto. Una fusión en DuckDB reúne la evidencia por MBID, reglas puras en Python construyen cada perfil y un constructor publica `catalog.sqlite` de forma atómica. La API solo lee ese fichero.

**Tech Stack:** Python 3.14, msgspec, pyarrow, DuckDB, lxml, pydantic, SQLite FTS5, FastAPI, uvicorn, pytest.

**Spec:** [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](../specs/2026-12-03-music-catalog-service-design.md)

## Global Constraints

- Streaming obligatorio: nada de `json.load` ni `ElementTree.parse` sobre un volcado.
- Cargas masivas con Arrow o Parquet; nunca `executemany` en DuckDB.
- Memoria máxima de cada proceso ETL: menor de 4 GB. DuckDB con `memory_limit='3GB'`.
- `artist_mbid` es la clave canónica; la biblioteca local marca prioridad, nunca filtra.
- `profile` cumple exactamente `ArtistProfile` (`src/dataset/schema.py`), sin cambios.
- Sin evidencia: `null` o `[]`. Cada faceta no vacía lleva fuentes y confianza.
- Máximo 5 géneros, 4 moods y 5 `sonic_peers`. `sonic_peers` solo de vectores Bliss.
- En fase 1, `labels` es `[]`, `language` es `null` y no se usan AcousticBrainz, Wikidata ni Last.fm.
- Objetivos: 700.000 artistas o más con un género canónico; 100 % de los MBID locales resueltos; p95 por MBID o nombre menor de 50 ms.
- No detener ni relanzar importaciones activas. No abrir `music_kb.duckdb` ni `discogs_staging.duckdb`. Con importaciones activas, ejecutar con `nice -n 19 ionice -c3`.
- No llamar a APIs de pago. No versionar `data/`. Sin direcciones ni credenciales de producción.
- Código, identificadores y mensajes en inglés; documentación en español.
- Ejecutar todo desde la raíz, como módulo: `.venv/bin/python -m src.…`.

## Decisiones que concretan o cambian el diseño

Aprobar el plan incluye aprobarlas. La tarea 12 las incorpora al diseño.

| # | Decisión | Motivo |
|---|---|---|
| D1 | La puntuación de un género es `Σ(peso × proporción) / Σ pesos de las fuentes que aportan algún género`, entre 0 y 1 | el diseño no fija la normalización |
| D2 | Si hay votos pero ningún género llega a 0,15, se conserva el primero con confianza `low` (**cambia el diseño**) | un artista con votos repartidos no debe quedar sin género |
| D3 | El vocabulario canónico añade los géneros que MusicBrainz marca como tales y los estilos de Discogs | con unos 75 géneros fijos la cobertura quedaría corta |
| D4 | Un mood local entra solo si su media es 0,5 o más; `acoustic` y `electronic` no son moods | hoy salen combinaciones contradictorias |
| D5 | Los lanzamientos posteriores a la muerte o disolución no cuentan para las décadas | evita décadas activas póstumas |
| D6 | Datos acústicos solo con 3 tracks o más y sin colisión de MBID | umbral que ya usa `build_master_kb.py` |

## Review Focus

1. Nombres sin letras latinas (`!!!`, `†††`, japonés con dakuten): se resuelven y no se confunden entre sí (test en tarea 10).
2. Consultas con sintaxis de FTS5 (`AC/DC`, comillas, `NOT`, `*`): nunca un error 500 (tarea 11).
3. Compositores y solistas fallecidos con reediciones: sin décadas posteriores a su muerte (tarea 9).
4. Códigos de país no ISO (`XW`, `XE`, desconocidos): `null`, nunca el código crudo (tarea 9).
5. MBID de la biblioteca local ausente del volcado: el artista se resuelve igualmente (tareas 8 y 10).

## Estructura de ficheros

| Fichero | Responsabilidad |
|---|---|
| `pyproject.toml`, `tests/conftest.py` | configuración de pytest y volcados de muestra |
| `src/etl/snapshot.py` | partes Parquet, manifiesto, reanudación y umbral de errores |
| `src/etl/extract_mb_artists.py` | MusicBrainz `artist` |
| `src/etl/extract_mb_release_groups.py` | MusicBrainz `release-group` |
| `src/etl/discogs_xml.py` | iteración de XML con memoria acotada |
| `src/etl/extract_discogs_artists.py`, `extract_discogs_masters.py` | Discogs |
| `src/etl/extract_local_library.py` | biblioteca y audio desde Postgres |
| `src/merge/taxonomy.py` | vocabulario canónico y análisis de tags |
| `src/merge/evidence.py` | cruce de fuentes por MBID en DuckDB |
| `src/merge/facets.py` | reglas puras de faceta |
| `src/merge/build_canonical.py` | evidencia a `canonical/` y diff entre snapshots |
| `src/common/names.py` | normalización de nombres, compartida por catálogo y API |
| `src/catalog/build.py` | `catalog.sqlite`: construir, validar y publicar |
| `src/service/resolve.py`, `src/service/app.py` | resolución y API |
| `src/eval/run_eval.py` | cobertura, resolución, latencia y precisión |

Rutas de datos: `data/processed/snapshots/<fecha>/<fuente>/`, `data/processed/snapshots/<fecha>/canonical/`, `data/processed/catalog/catalog.sqlite` y `data/processed/service/misses.jsonl`.

---

### Task 1: Rama y pruebas (cierra la fase 0)

El repositorio y `.gitignore` ya existen.

**Files:**
- Create: `pyproject.toml`, `tests/conftest.py`, `tests/test_baseline.py`
- Modify: `requirements.txt`

**Interfaces:**
- Produces: fixtures `make_tar_xz` (devuelve `f(path: Path, member: str, lines: list[dict | str]) -> Path`; los `str` se escriben tal cual), `make_xml_gz` (devuelve `f(path: Path, root: str, body: str) -> Path`) y `empty_profile` (diccionario con todas las claves de `ArtistProfile`, `artist="X"`).

- [ ] **Step 1:** `git switch -c feat/catalog-phases-0-1`
- [ ] **Step 2:** añadir a `requirements.txt`: `fastapi>=0.115,<1`, `uvicorn>=0.30,<1`, `httpx>=0.27,<1`, `pytest>=8,<10`. En `pyproject.toml`, solo `[tool.pytest.ini_options]` con `pythonpath = ["."]` y `testpaths = ["tests"]`. Instalar con `.venv/bin/pip install -r requirements.txt`.
- [ ] **Step 3: pruebas de base**

```python
def test_tar_stream_resumes_after_line(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "a.tar.xz", "mbdump/artist", [{"id": "a"}, {"id": "b"}])
    assert [(n, r["id"]) for n, r in iter_jsonl_member(dump, "mbdump/artist", start_after=1)] == [(2, "b")]

def test_profile_rejects_unknown_field(empty_profile):
    with pytest.raises(ValidationError):
        ArtistProfile.model_validate({**empty_profile, "extra": 1})
```

- [ ] **Step 4:** `.venv/bin/pytest -q` → `2 passed`.
- [ ] **Step 5:** commit `test: add pytest harness and dump fixtures`.

### Task 2: Snapshot Parquet con checkpoint

**Files:**
- Create: `src/etl/snapshot.py`, `tests/etl/test_snapshot.py`

**Interfaces:**
- Produces:
  - `class SourceError(RuntimeError)`
  - `SnapshotWriter(root: Path, source: str, dump: Path | None, schemas: dict[str, pa.Schema], batch_records: int = 50_000, max_error_ratio: float = 0.001)`
  - `.resume_after: int`, `.completed: bool`
  - `.add(position: int, rows: dict[str, list[dict]]) -> None`, `.error(position: int) -> None`, `.finish(position: int) -> dict`
  - `read_manifest(root: Path, source: str) -> dict | None`
  - `part_paths(root: Path, source: str, table: str) -> list[Path]`: solo las partes citadas en el manifiesto
- Manifiesto `root/source/manifest.json`: `source`, `dump {name, size}` (o `null`), `parts {tabla: [fichero]}`, `position`, `errors`, `error_positions` (máximo 100), `completed`.

`position` es el último registro de entrada consumido. Orden de escritura de un lote: cada parte a `.tmp` y renombrado; después el manifiesto, igual. Una parte no citada se ignora y se sobrescribe. `finish` imprime registros, errores y memoria máxima (`resource.getrusage`). Con `dump=None` se descarta el contenido anterior de la fuente.

- [ ] **Step 1: pruebas** (esquema `{"t": pa.schema([("id", pa.int64())])}`, `batch_records=2`)

```python
def test_resume_equals_single_pass(tmp_path):
    # add records 1..3, drop the writer without finish(), reopen, replay from resume_after+1 to 5
    assert second.resume_after == 2
    assert read_ids(tmp_path) == [1, 2, 3, 4, 5]

def test_unlisted_part_is_ignored(tmp_path):
    # stray t-00099.parquet in the source dir
    assert all(p.name != "t-00099.parquet" for p in part_paths(tmp_path, "s", "t"))

def test_changed_dump_is_rejected(tmp_path):
    # same root and source, dump file with a different size
    with pytest.raises(SourceError):
        SnapshotWriter(tmp_path, "s", other_dump, SCHEMAS)

def test_error_ratio_over_limit_leaves_source_incomplete(tmp_path):
    # 1 error in 10 records
    with pytest.raises(SourceError):
        writer.finish(10)
    assert read_manifest(tmp_path, "s")["completed"] is False

def test_one_error_in_two_thousand_is_accepted(tmp_path):
    assert writer.finish(2000)["completed"] is True

def test_completed_source_reports_completed(tmp_path):
    assert reopened.completed is True
```

- [ ] **Step 2:** `.venv/bin/pytest tests/etl/test_snapshot.py -q` → fallan por import.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** misma orden → `6 passed`.
- [ ] **Step 5:** commit `feat: add resumable parquet snapshot writer`.

### Task 3: Extractor de artistas de MusicBrainz

**Files:**
- Modify: `src/etl/streaming_tar.py`
- Create: `src/etl/extract_mb_artists.py`, `tests/etl/test_extract_mb_artists.py`

**Interfaces:**
- Consumes: `SnapshotWriter`.
- Produces:
  - `iter_jsonl_member(..., on_error: Callable[[int], None] | None = None)`: sin callback mantiene el comportamiento actual.
  - `run(dump: Path, root: Path, batch_records: int = 50_000, xz_threads: int = 0) -> dict` (manifiesto). CLI: `--dump --snapshot-dir --batch-records --xz-threads`, con ruta de volcado por defecto en `data/`. Las tareas 4 y 5 usan la misma forma.
  - Fuente `mb_artist`, tablas:
    - `artists`: `mbid, name, sort_name, type, country, area_name, area_iso, begin_area_name, begin_date, end_date` (texto), `ended` (bool), `disambiguation`
    - `aliases`: `mbid, alias`
    - `tags`: `mbid, tag, votes` (int64), `is_genre` (bool)
    - `links`: `mbid, kind` (`discogs` | `wikidata`), `external_id`

Los volcados de MusicBrainz se decodifican con estructuras tipadas de `msgspec` y `xz` usa todos los núcleos (`--xz-threads 0`); aplica también a la tarea 4.

`tags` une los arrays `tags` y `genres` sin duplicar por nombre; `is_genre` si el nombre está en `genres`. `area_iso` es el primer valor de `area["iso-3166-1-codes"]`. De `relations` solo `discogs.com/artist/<dígitos>` y `wikidata.org/wiki/Q<dígitos>`.

- [ ] **Step 1: pruebas**

```python
def test_artist_without_tags_or_area_is_kept(...):
    assert [a["mbid"] for a in table("artists")] == [BARE_MBID]

def test_tags_and_genres_merge(...):
    # tags=[rock:5, british:2], genres=[rock:5]
    assert rows == {("rock", 5, True), ("british", 2, False)}

def test_discogs_and_wikidata_links(...):
    assert links == {("discogs", "20991"), ("wikidata", "Q11036")}

def test_truncated_dump_leaves_source_incomplete(...):
    # cut the .tar.xz in half
    with pytest.raises(Exception):
        run(dump, root)
    assert not (read_manifest(root, "mb_artist") or {}).get("completed")

def test_bad_line_is_counted(...):
    # 2000 good records plus one "{not json"
    assert run(dump, root)["errors"] == 1
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** commit `feat: extract all MusicBrainz artists to parquet`.

### Task 4: Extractor de release-groups

**Files:**
- Create: `src/etl/extract_mb_release_groups.py`, `tests/etl/test_extract_mb_release_groups.py`

**Interfaces:**
- Produces: fuente `mb_release_group`, miembro `mbdump/release-group`, tablas:
  - `release_groups`: `rg_mbid, primary_type, secondary_types` (lista de texto), `first_release_date`
  - `credits`: `rg_mbid, artist_mbid` (de `artist-credit[].artist.id`, sin repetidos)
  - `tags`: `rg_mbid, tag, votes, is_genre`

- [ ] **Step 1: pruebas**

```python
def test_collaboration_credits_each_artist_once(...):
    assert credits == [("rg1", "a"), ("rg1", "b")]

def test_missing_date_and_type_become_null(...):
    # "first-release-date": "", no "primary-type"
    assert (row["first_release_date"], row["primary_type"], row["secondary_types"]) == (None, None, [])
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** commit `feat: extract MusicBrainz release groups`.

### Task 5: Extractores de Discogs (artistas y masters)

**Files:**
- Create: `src/etl/discogs_xml.py`, `src/etl/extract_discogs_artists.py`, `src/etl/extract_discogs_masters.py`, `tests/etl/test_extract_discogs.py`

**Interfaces:**
- Produces:
  - `iter_xml_records(path: Path, tag: str, root_tag: str, start_after: int = 0) -> Iterator[tuple[int, etree._Element]]`: solo hijos directos de la raíz; limpia cada elemento y sus hermanos anteriores.
  - Fuente `discogs_artist`: `artists(discogs_id int64, name, mbid_url)`.
  - Fuente `discogs_master`: `master_artists(master_id int64, discogs_id int64)` y `styles(master_id int64, value, kind)` con `kind` `style` o `genre`.

Un registro sin ID numérico llama a `writer.error`.

- [ ] **Step 1: pruebas**

```python
def test_nested_artist_elements_are_not_records(...):
    # <members><artist> inside a top-level <artist>
    assert [n for n, _ in iter_xml_records(dump, "artist", "artists")] == [1]

def test_master_styles_and_genres(...):
    assert set(styles) == {(113, "Techno", "style"), (113, "Electronic", "genre")}

def test_mbid_url_is_optional(...):
    assert [a["mbid_url"] for a in artists] == ["b071f9fa-14b0-4217-8e97-eb41da73f598", None]

def test_truncated_gzip_leaves_source_incomplete(...):
    with pytest.raises(Exception):
        run(dump, root)
    assert not (read_manifest(root, "discogs_master") or {}).get("completed")
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** commit `feat: extract Discogs artists and masters`.

### Task 6: Biblioteca local y audio

**Files:**
- Modify: `src/etl/aggregate_audio_features.py`
- Create: `src/etl/extract_local_library.py`, `tests/etl/test_local_library.py`

**Interfaces:**
- Produces:
  - `compute_profiles(pg) -> list[dict]` en `aggregate_audio_features.py`, con `artist_id, artist_mbid, artist, track_count, tempo_profile, mood_scores: dict[str, float], rhythm_feel, sonic_traits, sonic_peers, mbid_collision` y las estadísticas actuales. `main()` sigue escribiendo la misma tabla DuckDB a partir de ella.
  - `extract_local_library.run(dsn: str, root: Path) -> dict`, fuente `local_library`:
    - `artists`: `local_id int64, name, mbid, country, area`
    - `audio`: `local_id, mbid, track_count, tempo_profile, mood_scores_json, rhythm_feel` (lista), `sonic_traits` (lista), `sonic_peers` (lista), `mbid_collision`

La fuente local se reescribe entera en cada ejecución (`dump=None`). La conversión de perfiles a filas es una función pura, `audio_rows(profiles: list[dict]) -> list[dict]`.

- [ ] **Step 1: pruebas** de funciones puras, sin Postgres (las de tempo y vecinos fijan el comportamiento actual)

```python
def test_audio_rows_serialise_mood_scores():
    assert json.loads(audio_rows([PROFILE])[0]["mood_scores_json"]) == {"sad": 0.7}

@pytest.mark.parametrize("bpm,label", [
    (None, None), (94.9, "Slow (<95 BPM)"), (95, "Mid-tempo (95-125 BPM)"),
    (150, "Fast (125-150 BPM)"), (150.1, "High-speed (>150 BPM)")])
def test_tempo_profile(bpm, label):
    assert tempo_profile(bpm) == label

def test_peers_exclude_same_mbid_and_cap_at_five():
    assert "Duplicate Of A" not in peers[1] and len(peers[1]) == 5
```

- [ ] **Step 2:** ejecutar → falla por no existir `audio_rows`.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** comprobar contra Postgres: `.venv/bin/python -m src.etl.extract_local_library --snapshot-dir data/processed/snapshots/check-local` → 1.141 artistas y unos 1.139 perfiles de audio.
- [ ] **Step 6:** commit `feat: export local library and audio profiles to parquet`.

### Task 7: Taxonomía

**Files:**
- Create: `src/merge/taxonomy.py`, `tests/merge/test_taxonomy.py`
- Modify: `src/merge/genre_normalizer.py` (`analyze_tag` y `unique_genres` delegan en una `Taxonomy()` por defecto)

**Interfaces:**
- Produces:
  - `Taxonomy(extra_genres: Iterable[str] = ())`
  - `.analyze(raw_tag: str, context: Sequence[str] = ()) -> GenreTagAnalysis`
  - `.discogs_genre(value: str) -> list[str]`: géneros generales de Discogs; `Funk / Soul` → funk y soul; `Folk, World, & Country`, `Non-Music`, `Stage & Screen`, `Brass & Military` y `Children's` → `[]`

Coincidencia por n-gramas de tokens, el más largo primero, contra un diccionario construido una sola vez; no se recorren todos los alias con expresiones regulares por cada tag. Un término de `SCENES`, `MOODS` o `TRAITS` nunca entra como género extra. Se conservan los alias, la regla contextual de `hardcore` y la detección de décadas actuales.

- [ ] **Step 1: pruebas**

```python
def test_hybrid_tag():
    a = Taxonomy().analyze("80s hardcore")
    assert a.eras == ["1980s"] and [g.name for g in a.genres] == ["hardcore punk"]

def test_hardcore_follows_context():
    assert [g.name for g in Taxonomy().analyze("hardcore", ["techno"]).genres] == ["hardcore techno"]

def test_no_substring_match():
    assert "hip hop" not in [g.name for g in Taxonomy().analyze("trap").genres]

def test_extra_genre_longest_match_wins():
    assert [g.name for g in Taxonomy(["tech house"]).analyze("Tech House").genres] == ["tech house"]

def test_trait_is_not_added_as_genre():
    assert Taxonomy(["instrumental"]).analyze("instrumental").genres == []

@pytest.mark.parametrize("junk", ["0", "0 37117 04321 1", "british", "!!!"])
def test_junk_is_unmapped(junk):
    assert Taxonomy().analyze(junk).status == "unmapped"
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/merge -q` → pasan.
- [ ] **Step 5:** commit `feat: extensible n-gram music taxonomy`.

### Task 8: Evidencia por MBID

**Files:**
- Create: `src/merge/evidence.py`, `tests/merge/conftest.py`, `tests/merge/test_evidence.py`

**Interfaces:**
- Consumes: `SnapshotWriter`, `part_paths`, `read_manifest` y las tablas de las tareas 3 a 6.
- Produces:

```python
@dataclass(frozen=True)
class ReleaseGroup:
    primary_type: str | None
    secondary_types: tuple[str, ...]
    first_release_date: str | None

@dataclass(frozen=True)
class LocalAudio:
    tempo_profile: str | None
    mood_scores: dict[str, float]
    rhythm_feel: tuple[str, ...]
    sonic_traits: tuple[str, ...]
    sonic_peers: tuple[str, ...]

@dataclass(frozen=True)
class ArtistEvidence:
    mbid: str; name: str; artist_type: str | None; disambiguation: str | None
    country_code: str | None; area_name: str | None; area_iso: str | None; begin_area_name: str | None
    begin_date: str | None; end_date: str | None; ended: bool
    aliases: tuple[str, ...]
    mb_tags: dict[str, int]; rg_tags: dict[str, int]
    discogs_styles: dict[str, int]; discogs_genres: dict[str, int]
    release_groups: tuple[ReleaseGroup, ...]
    audio: LocalAudio | None
    local_priority: bool; from_local_only: bool

def iter_evidence(root: Path, work_db: Path, batch_size: int = 5_000) -> Iterator[ArtistEvidence]
def genre_vocabulary(root: Path) -> list[str]   # distinct is_genre tags plus Discogs styles
def missing_sources(root: Path) -> list[str]
```

Reglas:
- `mb_artist` incompleta o ausente: `SourceError`. Las demás fuentes ausentes o incompletas se omiten y aparecen en `missing_sources`.
- Un `discogs_id` enlazado desde más de un MBID no aporta facetas. La URL inversa (`mbid_url`) solo se usa si el MBID no tiene enlace propio y un único artista de Discogs apunta a él.
- No se agregan evidencias a los artistas especiales: MBID `89ad4ac3-39f7-470e-963a-56509c546377` y `125ec42a-7229-4250-afc5-e057484327fe`, e IDs de Discogs 194 y 355.
- `rg_tags` suma votos entre release-groups; `discogs_styles` y `discogs_genres` cuentan masters. Solo votos positivos.
- `audio` solo si `track_count >= 3` y sin `mbid_collision`.
- Un MBID local ausente de `mb_artist` produce evidencia con nombre, país y área locales y `from_local_only=True`.
- La agregación ocurre en DuckDB (fichero `work_db`, `memory_limit='3GB'`) y se lee por lotes Arrow.

- [ ] **Step 1: pruebas** sobre snapshots diminutos (fixture `snapshot_root`; `ev` es un diccionario por MBID)

```python
def test_discogs_styles_join_through_musicbrainz_link(ev):
    assert ev["A"].discogs_styles == {"Blues Rock": 2}

def test_shared_discogs_link_contributes_nothing(ev):
    assert ev["B"].discogs_styles == ev["C"].discogs_styles == {}

def test_reverse_url_used_only_without_forward_link(ev):
    assert ev["D"].discogs_styles == {"Dub": 1}

def test_release_group_votes_are_summed_and_positive(ev):
    assert ev["A"].rg_tags == {"rock": 7}

def test_local_only_mbid_is_included(ev):
    assert ev["LOCAL"].from_local_only and ev["LOCAL"].local_priority

def test_collision_or_few_tracks_get_no_audio(ev):
    assert ev["A"].audio is None

def test_missing_artist_source_fails(tmp_path):
    with pytest.raises(SourceError):
        list(iter_evidence(tmp_path, tmp_path / "w.duckdb"))

def test_missing_discogs_is_reported(root_without_discogs):
    assert "discogs_master" in missing_sources(root_without_discogs)
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/merge -q` → pasan.
- [ ] **Step 5:** commit `feat: join source snapshots by MBID`.

### Task 9: Reglas de faceta

**Files:**
- Create: `src/merge/facets.py`, `tests/merge/test_facets.py`

**Interfaces:**
- Consumes: `ArtistEvidence`, `ReleaseGroup`, `LocalAudio`, `Taxonomy`.
- Produces:
  - `country_name(code: str | None, area_iso: str | None = None) -> str | None`
  - `origin_of(ev) -> Origin`
  - `era_of(ev, today: date) -> Era`
  - `score_genres(sources: dict[str, dict[str, int]], taxonomy: Taxonomy) -> list[tuple[str, float]]`: todas las puntuaciones, sin umbral, ordenadas; claves de fuente `mb_artist`, `mb_release_group` y `discogs`
  - `build_profile(ev, taxonomy, today: date) -> tuple[ArtistProfile, dict[str, dict]]`
  - El diccionario usa las claves `origin.country, origin.city, era, genres, scene, mood, rhythm, sonic_traits, sonic_peers`, solo para facetas no vacías, con `{"sources": [...], "confidence": "high"|"medium"|"low"}`

Valores fijos:
- Pesos: `mb_artist` 1,0; `mb_release_group` 0,8; `discogs` 0,8. Umbral 0,15 y máximo 5, aplicados en `build_profile`; D1 y D2. Empates por nombre.
- `discogs` usa estilos; si no hay ninguno, `discogs_genres` a través de `Taxonomy.discogs_genre`.
- País: `common_name` de pycountry si existe, si no `name`; códigos desconocidos → `null`. Se usa `area_iso` si falta `code`.
- Ciudad: `begin_area_name`, salvo que coincida (sin distinguir mayúsculas) con un nombre de país de pycountry, con `England`, `Scotland`, `Wales` o `Northern Ireland`, o con `area_name` cuando hay `area_iso`.
- Décadas: release-groups `Album`, `Single` o `EP` sin tipo secundario `Compilation`, `Live`, `Remix` o `DJ-mix`; año entre 1860 y `today.year`; si `ended` y hay `end_date`, año ≤ año de fin (D5). Con `artist_type == "Group"` se añade la década de `begin_date`.
- `peak_era`: década con más `Album` sin tipos secundarios, mínimo 3; empate, la más antigua.
- Mood local: `sad→melancholic, dark→dark, happy→upbeat, party→energetic, relaxed→relaxed, aggressive→aggressive`, media ≥ 0,5, orden descendente, máximo 4. Si no queda ninguno, moods de tags ordenados por votos.
- `scene` y los rasgos de tags salen de `mb_tags` y `rg_tags`; `sonic_traits` pone primero los de audio.
- Confianza: país `high`; ciudad `medium`; época `high`; géneros `high` con dos fuentes o más, `medium` con una, `low` por D2; escena `medium`; mood de audio `high`, de tags `low`; `rhythm` y `sonic_peers` `high`; `sonic_traits` `high` con audio, si no `low`. Con `from_local_only`, la fuente del país es `local_library` y su confianza `medium`.

- [ ] **Step 1: pruebas** (helper `evidence(**overrides)` con todo vacío)

```python
@pytest.mark.parametrize("code,name", [
    ("GB", "United Kingdom"), ("KR", "South Korea"), ("XW", None), ("XE", None), ("ZZ", None), (None, None)])
def test_country(code, name):
    assert country_name(code) == name

def test_country_is_not_a_city():
    assert origin_of(evidence(country_code="GB", begin_area_name="England")).city is None

def test_city_kept():
    assert origin_of(evidence(country_code="GB", begin_area_name="London")).city == "London"

def test_person_birth_is_not_career():
    ev = evidence(artist_type="Person", begin_date="1937-08-08", release_groups=(album("1968"),))
    assert era_of(ev, TODAY).active_decades == ["1960s"]

def test_posthumous_releases_are_ignored():
    ev = evidence(artist_type="Person", begin_date="1770", end_date="1827", ended=True,
                  release_groups=(album("1995"), album("2004")))
    assert era_of(ev, TODAY) == Era(active_decades=[], peak_era=None)

def test_compilations_and_future_years_are_ignored():
    ev = evidence(release_groups=(album("1990", "Compilation"), album("2090")))
    assert era_of(ev, TODAY).active_decades == []

def test_group_includes_formation_decade():
    ev = evidence(artist_type="Group", begin_date="1969", release_groups=(album("1971"),))
    assert era_of(ev, TODAY).active_decades == ["1960s", "1970s"]

def test_peak_needs_three_albums():
    two = evidence(release_groups=(album("1971"), album("1972")))
    three = evidence(release_groups=(album("1971"), album("1972"), album("1973")))
    assert (era_of(two, TODAY).peak_era, era_of(three, TODAY).peak_era) == (None, "1970s")

def test_weighted_scores():
    src = {"mb_artist": {"rock": 3, "pop": 1}, "discogs": {"rock": 1}}
    assert score_genres(src, Taxonomy()) == [
        ("rock", pytest.approx((1.0 * 0.75 + 0.8 * 1.0) / 1.8)),
        ("pop", pytest.approx(0.25 / 1.8))]

def test_flat_votes_keep_top_genre_as_low():   # ten genres with one vote each
    assert len(profile.genres) == 1 and facets["genres"]["confidence"] == "low"

def test_max_five_genres():                    # six genres with equal votes
    assert len(profile.genres) == 5

def test_local_mood_threshold():               # sad .7, happy .49, acoustic .9
    assert profile.mood == ["melancholic"]

def test_no_evidence_gives_empty_profile():
    profile, facets = build_profile(evidence(), Taxonomy(), TODAY)
    assert profile.genres == [] and profile.labels == [] and profile.language is None and facets == {}

def test_every_non_empty_facet_has_source():   # evidence filled in every field
    assert set(facets) == non_empty_facet_keys(profile)
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/merge -q` → pasan.
- [ ] **Step 5:** commit `feat: deterministic artist facet rules`.

### Task 10: Tablas canónicas y catálogo

**Files:**
- Create: `src/common/names.py`, `src/merge/build_canonical.py`, `src/catalog/build.py`, `tests/catalog/test_build.py`

**Interfaces:**
- Consumes: `iter_evidence`, `genre_vocabulary`, `missing_sources`, `build_profile`, `Taxonomy`.
- Produces:
  - `normalize_name(value: str) -> str`: NFKD y `casefold`; quita marcas combinantes solo tras letras latinas y recompone en NFC; todo lo que no sea `\w` ni marca combinante pasa a espacio; si queda vacío, devuelve `value.strip().casefold()`
  - `build_canonical.run(root: Path, today: date) -> dict`: escribe en `root/canonical/` los ficheros `artists.parquet` (`mbid, name, disambiguation, country, begin_date, end_date, rg_count, local_priority, profile_json, facets_json, content_hash`), `names.parquet` (`mbid, name_norm, kind` = `name` | `alias`), `vocabulary.json` y `manifest.json` (`version` = nombre de la carpeta del snapshot, recuentos, `missing_sources`). CLI: `--snapshot-dir`
  - `changed_artists(old: Path, new: Path) -> tuple[list[str], list[str], list[str]]` (añadidos, cambiados y eliminados) por `content_hash`
  - `Control(mbid: str, country: str, genre: str)`, `class CatalogError(RuntimeError)`
  - `catalog.build.build(canonical: Path, out_dir: Path, min_artists: int, controls: list[Control]) -> Path`
  - CLI: `python -m src.catalog.build --canonical … --out-dir data/processed/catalog --min-artists 3000000`
- Esquema SQLite:
  - `artists(mbid TEXT PRIMARY KEY, name, disambiguation, country, begin_date, end_date, rg_count INTEGER, local_priority INTEGER, has_genres INTEGER, profile_json, facets_json)`
  - `names(name_norm TEXT, mbid TEXT, kind TEXT)` con índice en `name_norm`
  - `names_fts` FTS5 (`name_norm`, `mbid UNINDEXED`)
  - `vocabulary(term TEXT PRIMARY KEY)` y `meta(key TEXT PRIMARY KEY, value TEXT)`

`rg_count` cuenta todos los release-groups acreditados. Publicación: `catalog-<version>.sqlite` se construye como temporal, se valida y se renombra; `catalog.sqlite` es un enlace simbólico sustituido con `os.replace`. La versión anterior se conserva; reconstruir la misma versión añade un sufijo `-2`, `-3`… Validación: recuento ≥ `min_artists`, ninguna faceta no vacía sin fuente y todos los controles presentes. Control por defecto del CLI: `Control("b071f9fa-14b0-4217-8e97-eb41da73f598", "United Kingdom", "rock")`.

- [ ] **Step 1: pruebas**

```python
def test_punctuation_only_names_stay_distinct():
    assert normalize_name("!!!") and normalize_name("!!!") != normalize_name("†††")

def test_latin_accents_fold():
    assert normalize_name("Motörhead") == "motorhead"

def test_dakuten_is_preserved():
    assert normalize_name("が") != normalize_name("か")

def test_separators():
    assert normalize_name("AC/DC") == "ac dc"

def test_local_only_artist_is_in_catalog(db):
    assert db.execute("select local_priority from artists where mbid='LOCAL'").fetchone() == (1,)

def test_unchanged_rebuild_has_no_changes(a, b):
    assert changed_artists(a, b) == ([], [], [])

def test_changed_tag_is_reported(a, c):
    assert changed_artists(a, c) == ([], ["A"], [])

def test_failed_control_keeps_previous_catalog(canonical, out):
    previous = build(canonical, out, 1, [])
    with pytest.raises(CatalogError):
        build(canonical, out, 1, [Control("A", "Narnia", "rock")])
    assert (out / "catalog.sqlite").resolve() == previous.resolve()

def test_too_few_artists_is_rejected(canonical, out):
    with pytest.raises(CatalogError):
        build(canonical, out, 1_000, [])
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar. Se escribe por lotes; no se acumulan los 3 millones de perfiles en memoria.
- [ ] **Step 4:** `.venv/bin/pytest tests/catalog -q` → pasan.
- [ ] **Step 5:** commit `feat: build and publish versioned sqlite catalog`.

### Task 11: Resolución y API

**Files:**
- Create: `src/service/resolve.py`, `src/service/app.py`, `tests/service/test_api.py`

**Interfaces:**
- Consumes: `normalize_name`, `Taxonomy`, esquema SQLite de la tarea 10.
- Produces:
  - `get_by_id(db: sqlite3.Connection, mbid: str) -> dict | None`
  - `resolve(db: sqlite3.Connection, query: str) -> dict` con `status`, `profile`, `meta` y `alternatives`
  - `create_app(catalog: Path, miss_log: Path) -> FastAPI`
- `meta`: `id, catalog_version, local_priority, facets`. Cada alternativa: `id, name, country, begin, end, disambiguation`; máximo 10.

Reglas:
- Orden: nombre exacto; si no hay, alias exacto; si no hay, FTS5.
- Varios exactos: `found` solo si `rg_count` del primero ≥ 10 × `max(rg_count del segundo, 1)`; si no, `ambiguous` con `profile` y `meta` a `null`.
- Solo FTS5: `ambiguous`, nunca `found`. La consulta se tokeniza y cada token va entrecomillado.
- Rutas: `GET /v1/artists/{id}` (MBID sin distinguir mayúsculas), `GET /v1/artists?q=`, `GET /v1/tags/normalize?q=` (devuelve `GenreTagAnalysis`, con la taxonomía de `vocabulary` cacheada por versión) y `GET /v1/health` (`catalog_version, artists, with_genres, missing_sources`).
- `not_found` → 404 y una línea JSON `{ts, kind, q}` en `miss_log`. `q` vacío o de más de 200 caracteres → 422. Sin catálogo → 503.
- Conexión SQLite `mode=ro` por petición, así un catálogo nuevo se ve sin reiniciar.
- CLI: `python -m src.service.app --catalog … --port 8077`, escuchando solo en `127.0.0.1`.

- [ ] **Step 1: pruebas** con `TestClient` y un catálogo de muestra

```python
def test_found_by_id_case_insensitive(client):
    assert client.get(f"/v1/artists/{MBID.upper()}").json()["status"] == "found"

def test_profile_matches_contract(client):
    ArtistProfile.model_validate(client.get(f"/v1/artists/{MBID}").json()["profile"])

def test_dominant_homonym_is_found(client):      # rg_count 120 vs 12
    body = search(client, "Nirvana")
    assert body["status"] == "found" and len(body["alternatives"]) == 1

def test_close_homonyms_are_ambiguous(client):   # rg_count 50 vs 20
    body = search(client, "Ghost")
    assert body["status"] == "ambiguous" and body["profile"] is None

def test_alias_used_when_no_exact_name(client):
    assert search(client, ALIAS)["meta"]["id"] == ALIAS_MBID

def test_partial_match_is_never_found(client):
    assert search(client, "Rolling")["status"] == "ambiguous"

@pytest.mark.parametrize("q", ["AC/DC", 'a"b', "NOT", "*", "(", "x OR", "'; DROP TABLE artists;--", "!!!"])
def test_hostile_queries_never_500(client, q):
    assert client.get("/v1/artists", params={"q": q}).status_code in (200, 404)

def test_miss_is_logged(client, miss_log):
    search(client, "Nobody")
    assert json.loads(miss_log.read_text().splitlines()[-1])["q"] == "Nobody"

def test_empty_query_is_422(client):
    assert client.get("/v1/artists", params={"q": ""}).status_code == 422

def test_missing_catalog_is_503(tmp_path):
    app = create_app(tmp_path / "none.sqlite", tmp_path / "m.jsonl")
    assert TestClient(app).get("/v1/health").status_code == 503

def test_new_catalog_is_picked_up_without_restart(client, publish_second_catalog):
    publish_second_catalog()
    assert client.get("/v1/health").json()["catalog_version"] == "second"

def test_tag_normalize(client):
    assert client.get("/v1/tags/normalize", params={"q": "80s hardcore"}).json()["eras"] == ["1980s"]
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest -q` → todo pasa.
- [ ] **Step 5:** commit `feat: add local catalog API`.

### Task 12: Evaluación y documentación

**Files:**
- Create: `src/eval/run_eval.py`, `eval/gold_artists.jsonl`, `tests/eval/test_run_eval.py`
- Modify: `README.md`, `AGENTS.md`, el diseño (incorporar D1 a D6)

**Interfaces:**
- Produces:
  - CLI `python -m src.eval.run_eval --catalog … --url http://127.0.0.1:8077 --dsn … --gold eval/gold_artists.jsonl --sample 2000`: informe JSON con `artists_with_genres`, `facet_coverage` (artistas con cada faceta no vacía), `local_mbid_resolution`, `latency_ms {id: {p50, p95}, name: {p50, p95}}` y `gold {verified, country_accuracy, genre_precision, genre_coverage}`; `--draft N` escribe candidatos con `verified: false`
  - `percentile(values: list[float], p: float) -> float` (rango más cercano)
  - `score_gold(rows: list[dict], profiles: dict[str, dict]) -> dict`
- Fila de `gold_artists.jsonl`: `{"mbid", "name", "stratum", "expected": {"country", "genres"}, "verified"}`; estratos `popular`, `long_tail`, `homonym`, `person` y `local`.

- [ ] **Step 1: pruebas**

```python
def test_unverified_rows_do_not_score():
    report = score_gold([row(verified=False)], PROFILES)
    assert report["verified"] == 0 and report["country_accuracy"] is None

def test_genre_precision():   # predicted [rock, pop], expected [rock]
    assert score_gold([row(genres=["rock"], verified=True)], PROFILES)["genre_precision"] == 0.5

def test_p95():
    assert percentile(list(range(1, 101)), 95) == 95
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest -q` → todo pasa.
- [ ] **Step 5:** actualizar documentación: módulos y comandos nuevos en `README.md`, `.venv/bin/pytest -q` en la verificación de `AGENTS.md`, y qué scripts antiguos quedan sustituidos.
- [ ] **Step 6:** commit `feat: add catalog evaluation and update docs`.

### Task 13: Construcción real y aceptación

No crea código. Las cifras esperadas salen de las lecturas del 2026-12-03.

- [ ] **Step 1:** comprobar importaciones activas y disco: `ps -eo pid,etime,args | grep 'src/etl' | grep -v grep; df -h .`. Exigir 30 GB libres.
- [ ] **Step 2:** con `S=data/processed/snapshots/2026-12-03` y el prefijo `nice -n 19 ionice -c3 .venv/bin/python -u -m`, ejecutar los cinco extractores (`--snapshot-dir $S`). Esperado: cada manifiesto con `completed: true` y memoria máxima menor de 4 GB; 3.054.843 artistas, 4.673.291 release-groups y 10.327.729 artistas de Discogs, salvo registros contados como error.
- [ ] **Step 3:** `src.merge.build_canonical --snapshot-dir $S` y `src.catalog.build --canonical $S/canonical --min-artists 3000000`. Esperado: control de The Rolling Stones superado.
- [ ] **Step 4:** levantar la API y ejecutar `src.eval.run_eval`. Anotar cobertura, resolución local, p50, p95, tamaño del catálogo y duración total.
- [ ] **Step 5:** generar el borrador del conjunto de referencia (`--draft 100`) para verificación manual. La precisión queda **sin medir** hasta que una persona lo revise.
- [ ] **Step 6:** informar de cada objetivo como cumplido o no. Si la cobertura no llega a 700.000, informar de la cifra y de los 200 tags sin mapear más frecuentes; no rebajar el objetivo ni los criterios por cuenta propia.
- [ ] **Step 7:** actualizar la situación en `README.md` con las cifras medidas; commit `docs: record phase 1 acceptance results`.
- [ ] **Step 8:** preguntar si se detienen las importaciones antiguas que sigan activas. No detenerlas sin respuesta afirmativa.
