# Catálogo musical, fase 2 (lanzamientos): plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Estado (2026-12-04):** aprobado el 2026-12-03, con la tarea 12 (escenas) añadida por el usuario. Están hechas las tareas 1 a 10 y la 12; la 11 (construcción real y aceptación) se ejecutó el 2026-12-04, con las salvedades anotadas en ella. Durante la ejecución se enmendaron reglas (entre ellas, las de la tarea 12: solo los grupos reciben escenas por regla y su debut no puede ser posterior al último año; los empates entre ediciones de la tarea 7; `facets_json` en los tracks de la tarea 8). Donde este plan difiera, mandan la sección 14 del diseño y el código.

**Goal:** sellos y épocas calculados desde lanzamientos reales, y perfiles de álbum y de track en el catálogo y la API.

**Architecture:** fuentes nuevas o ampliadas escriben Parquet con el `SnapshotWriter` existente. DuckDB agrega por particiones; reglas puras construyen artistas, álbumes y tracks; el constructor añade las tablas `albums` y `tracks` a `catalog.sqlite`.

**Tech Stack:** Python 3.14, msgspec, lxml, pyarrow, DuckDB, SQLite, FastAPI, pytest.

**Spec:** [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](../specs/2026-12-03-music-catalog-service-design.md), incluida su sección 14.

## Mediciones de partida (2026-12-03)

| Medida | Valor |
|---|---:|
| Releases de MusicBrainz / oficiales | 5.967.375 / 5.415.003 |
| Oficiales con sello | 3.833.844 |
| Pistas / grabaciones distintas (estimadas) | 59.265.820 / ~41 M |
| `release-group` con release oficial (estimados) | ~4,26 M de 4,67 M |
| Lectura completa de `release` | 718 s, 304 MB |
| Releases de Discogs (extrapolado del 1,8 % inicial) | ~17 M, ~17 min de lectura |
| `musicbrainz_trackid` local que es ID de grabación | 47.503 de 47.802 |
| `musicbrainz_albumid` local presente en el volcado | 10.105 de 10.124 |
| Disco libre | 195 GB |

## Global Constraints

- Los del plan de fases 0 y 1: streaming, sin `executemany` en DuckDB, memoria de cada proceso ETL menor de 4 GB, `artist_mbid` como clave, sin evidencia `null` o `[]`, toda faceta no vacía con fuente y confianza, sin APIs de pago, `data/` sin versionar.
- Toda agregación que construya listas en DuckDB se hace por particiones y se comprueba sobre los datos reales con `memory_limit` de 2 GB.
- `ArtistProfile`, `AlbumProfile` y `TrackProfile` (`src/dataset/schema.py`) no cambian.
- Máximo 5 sellos por artista; se excluyen `[no label]` y las entradas `Not On Label`.
- p95 por identificador o nombre menor de 50 ms, también en álbumes y tracks. Reconstrucción completa menor de 12 h.
- Pruebas con muestras sintéticas; los volcados solo en las tareas 5, 6 y 11.

## Decisiones que apruebas con el plan

| # | Decisión | Motivo | Alternativa |
|---|---|---|---|
| D1 | Solo se publican como track los de tu biblioteca, no las ~41 M de grabaciones | sin audio solo aportarían título y duración, y ocuparían decenas de GB (estimación) | publicarlas todas |
| D2 | Se publican como álbum todos los `release-group`; sus géneros salen solo de sus propios tags | no se heredan géneros del artista | heredar con confianza baja |
| D3 | El volcado de sellos de Discogs no se extrae | nombre e ID ya vienen en cada release | extraerlo para sellos matriz |
| D4 | Al unir MusicBrainz y Discogs, el recuento de un sello es el máximo, no la suma | evita contar dos veces el mismo lanzamiento | sumar |
| D5 | Décadas y época pico ignoran los `release-group` sin ningún release oficial | corrige los piratas | contar todos |
| D6 | Los sellos de Wikidata quedan solo para artistas sin sellos por lanzamientos | los lanzamientos son mejor evidencia | mezclarlos |
| D7 | Al publicar se conservan la versión nueva y las dos anteriores del catálogo; **las demás se borran**. La que estaba en servicio nunca se borra en esa publicación | cada versión ocupa varios GB | no borrar ninguna |
| D8 | Escena es lugar, época y sonido (decidido el 2026-12-03); solo se publican las definiciones revisadas | un borrador sin revisar sería inventar facetas | publicar el borrador con confianza baja |

## Review Focus

1. Artista con solo autoediciones (`Not On Label (X Self-released)`): `labels` vacío o el de Wikidata, nunca `Not On Label` (tarea 6).
2. Recopilatorios de `Various Artists`: no dan sellos ni álbumes a nadie (tareas 6 y 7).
3. `release-group` sin release oficial: no mueve décadas; el álbum existe con confianza baja (tareas 6 y 7).
4. Releases sin fecha o con fecha parcial: ordenan al final y no rompen las ediciones (tarea 7).
5. Track local cuya grabación o release ya no está en el volcado: se publica igualmente, sin `release_group_mbid` inventado (tarea 8).

---

### Task 1: Revisión independiente de lo no revisado

La revisión anterior cubrió `f926add..1260c7d`. Quedan sus correcciones, el arreglo de memoria, Wikidata y la biblioteca (`1260c7d..36a97ca`).

- [ ] **Step 1:** generar el paquete con `review-package` sobre ese rango y encargar la revisión a un agente nuevo, con el diseño, este plan y `AGENTS.md`.
- [ ] **Step 2:** corregir críticos e importantes, cada uno con una prueba que falle antes; anotar los menores.
- [ ] **Step 3:** `.venv/bin/pytest -q` en verde y commit.

### Task 2: Deuda de la primera revisión

**Files:** Modify `src/etl/extract_mb_artists.py`, `src/merge/facets.py`, `src/merge/evidence.py`, `src/merge/build_canonical.py`, `src/catalog/build.py`, `src/service/app.py` y sus pruebas.

**Interfaces:**
- `mb_artist.artists` gana `begin_area_iso: str | None`; `ArtistEvidence.begin_area_iso`.
- `catalog.build.build(..., keep_previous: int = 2)`.

- [ ] **Step 1: pruebas**

```python
@pytest.mark.parametrize("code,name", [("SU", "USSR, Union of Soviet Socialist Republics"), ("XK", "Kosovo"), ("XW", None)])
def test_historic_and_special_codes(code, name):
    assert country_name(code) == name

def test_area_with_iso_code_is_not_a_city():
    assert origin_of(evidence(country_code="RU", begin_area_name="Russia", begin_area_iso="RU")).city is None

def test_unwritable_miss_log_still_answers_404(client_with_unwritable_log):
    assert client_with_unwritable_log.get("/v1/artists", params={"q": "Nobody"}).status_code == 404

def test_publication_keeps_two_previous_versions(canonical, out):
    for _ in range(4):
        build(canonical, out, 1, [])
    assert len(list(out.glob("catalog-*.sqlite"))) == 3

def test_corrupt_candidate_is_not_published(canonical, out, broken_integrity_check):
    with pytest.raises(CatalogError):
        build(canonical, out, 1, [])
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar. Los códigos históricos salen de `pycountry.historic_countries`, con `XK` → `Kosovo`, `XC` → `Czechoslovakia`, `XG` → `East Germany` y, como en MusicBrainz, `CS` → `Serbia and Montenegro` (pycountry da dos nombres para `CS`); `build_canonical` imprime su memoria máxima.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `fix: close the deferred review findings`.

### Task 3: Releases de MusicBrainz y títulos de álbum

**Files:** Create `src/etl/extract_mb_releases.py`, `tests/etl/test_extract_mb_releases.py`; Modify `src/etl/extract_mb_release_groups.py` y su prueba.

**Interfaces:**
- Fuente `mb_release`: `releases(release_mbid, rg_mbid, status, date, country, track_count int64)`, `labels(release_mbid, label_mbid, label_name, catalog_number)`, `tracks(release_mbid, recording_mbid)`.
- `mb_release_group.release_groups` gana `title`; tabla nueva `links(rg_mbid, discogs_master_id int64)`.
- CLI y `run(dump, root, batch_records=50_000, xz_threads=0)`, como los extractores existentes.

- [ ] **Step 1: pruebas**

```python
def test_tracks_and_count_span_all_media(extract):          # two media: 2 + 1 tracks
    assert table("releases")[0]["track_count"] == 3 and len(table("tracks")) == 3

def test_release_without_label_info_or_media(extract):
    assert (table("releases")[0]["track_count"], table("labels"), table("tracks")) == (0, [], [])

def test_release_group_title_and_discogs_master(extract):
    assert table("release_groups")[0]["title"] == "Tago Mago"
    assert table("links") == [{"rg_mbid": "rg1", "discogs_master_id": 11329}]
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar con estructuras `msgspec`; nunca `msgspec.Raw | None`.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** commit `feat: extract MusicBrainz releases and album titles`.

### Task 4: Sellos de MusicBrainz y releases de Discogs

**Files:** Create `src/etl/extract_mb_labels.py`, `src/etl/extract_discogs_releases.py`, `tests/etl/test_extract_releases_discogs.py`.

**Interfaces:**
- Fuente `mb_label`: `labels(mbid, name)`, `links(mbid, discogs_label_id int64)`.
- Fuente `discogs_release`: `releases(release_id int64, master_id int64, year int32, country)`, `artists(release_id, discogs_id int64)` (solo `artists/artist`), `labels(release_id, discogs_label_id int64, name, catalog_number)`, `styles(release_id, value, kind)`.

- [ ] **Step 1: pruebas**

```python
def test_extra_artists_are_not_credits(extract):
    assert [a["discogs_id"] for a in table("artists")] == [1]

def test_master_id_and_year_are_optional(extract):
    row = table("releases")[0]
    assert (row["master_id"], row["year"]) == (None, None)

def test_label_attributes(extract):
    assert [(l["discogs_label_id"], l["name"], l["catalog_number"]) for l in table("labels")] == [(5, "Svek", "SK032")]

def test_musicbrainz_label_discogs_link(extract):
    assert table("links") == [{"mbid": "L1", "discogs_label_id": 5}]
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar con `iter_xml_records` e `iter_jsonl_member`.
- [ ] **Step 4:** `.venv/bin/pytest tests/etl -q` → pasan.
- [ ] **Step 5:** commit `feat: extract MusicBrainz labels and Discogs releases`.

### Task 5: Extracción real temprana

- [ ] **Step 1:** crear un snapshot nuevo enlazando (`cp -al`) las fuentes que no cambian del actual, y ejecutar sobre él los extractores nuevos y los modificados (`mb_artist`, `mb_release_group`).
- [ ] **Step 2:** comprobar `completed: true`, errores por debajo del 0,1 %, memoria menor de 4 GB y 5.967.375 releases. Anotar duración y tamaño.

### Task 6: Sellos y épocas desde los lanzamientos

**Files:** Create `src/merge/releases.py`, `tests/merge/test_releases.py`; Modify `src/merge/evidence.py`, `src/merge/facets.py`, `tests/merge/conftest.py`.

**Interfaces:**
- `releases.aggregate(db) -> None`: crea `artist_labels(mbid, name, mb_count, discogs_count)` (máximo 5 por artista), `official_groups(rg_mbid)` y `release_styles(mbid, value, n)`.
- `ArtistEvidence` gana `release_labels: tuple[tuple[str, int, int], ...]` (nombre, recuento MusicBrainz, recuento Discogs); `ReleaseGroup` gana `official: bool | None = None` (`None` sin fuente de releases).

Reglas:
- MusicBrainz: `release-group` distintos con release `Official` por artista y sello; los artistas salen de los créditos del `release-group`.
- Discogs: `master_id` distintos (o `release_id` si falta) por artista del cruce y sello.
- Clave de sello: MBID; un sello de Discogs enlazado en `mb_label` usa ese MBID; si no, el nombre normalizado sin el sufijo ` (n)`.
- Orden por `max(mb, discogs)` y nombre (D4). Confianza `high` si el sello está en las dos fuentes, `medium` si en una; Wikidata `low` (D6).
- D5: décadas y pico ignoran `official is False`.
- Los estilos de releases de Discogs solo cuentan si el artista no tiene estilos de masters.

- [ ] **Step 1: pruebas**

```python
def test_labels_ordered_by_distinct_release_groups(ev):
    assert [name for name, *_ in ev["A"].release_labels] == ["United Artists", "Spoon"]

def test_same_label_in_both_sources_counts_once(ev):
    assert ev["A"].release_labels[0][1:] == (3, 2)

def test_self_released_and_no_label_are_excluded(ev):
    assert ev["SELF"].release_labels == ()

def test_various_artists_gives_nothing(ev):
    assert ev[SPECIAL_MBIDS[0]].release_labels == ()

def test_bootleg_group_does_not_move_decades():
    ev = evidence(release_groups=(album("1971", official=True), album("1995", official=False)))
    assert era_of(ev, TODAY).active_decades == ["1970s"]

def test_without_release_source_all_groups_count():
    assert era_of(evidence(release_groups=(album("1995"),)), TODAY).active_decades == ["1990s"]

def test_release_labels_replace_wikidata():
    profile, facets = build(release_labels=(("Spoon", 2, 0),), wikidata=wikidata("P264", "Other"))
    assert profile.labels == ["Spoon"] and facets["labels"]["confidence"] == "medium"
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest tests/merge -q` → pasan.
- [ ] **Step 5:** ejecutar la agregación sobre el snapshot real con 2 GB; anotar memoria y tiempo.
- [ ] **Step 6:** commit `feat: derive labels and eras from releases`.

### Task 12: Escenas (se ejecuta después de la 6 y antes de la 7)

Una escena es un lugar, una época y un sonido. Quedan fuera las subculturas y las ideologías (straight edge, mod, rave, skinhead, vegan).

**Files:** Create `src/merge/scenes.toml`, `src/merge/scenes.py`, `src/eval/scene_report.py`, `tests/merge/test_scenes.py`; Modify `src/merge/taxonomy.py`, `src/merge/facets.py`, `README.md`.

**Interfaces:**
- `scenes.toml`: una entrada `[[scene]]` por escena con `name`, `aliases`, `places` (lista de `{country, city}`; `city` opcional; nombres como los publica el catálogo), `genres` (nombres de la taxonomía), `first_year`, `last_year` (opcional) y `reviewed`.
- `scenes.load(path: Path = DEFAULT_PATH) -> tuple[SceneDefinition, ...]`
- `scenes.matching(definitions, *, city: str | None, country: str | None, genres: Sequence[str], decades: Sequence[str]) -> list[str]`
- Fuente nueva de faceta: `scene_rule`.

Reglas:
- Solo cuentan las definiciones con `reviewed = true`, tanto para reconocer tags y P135 (por `name` o `aliases`) como para las reglas. Los nueve nombres que ya están en `taxonomy.py` se siguen reconociendo.
- La regla exige las tres cosas: país igual y, si el lugar tiene ciudad, ciudad igual; al menos un género del artista entre los de la escena; y alguna década activa que solape `first_year`–`last_year`.
- Confianza: en grupos, `medium`. En personas u otros tipos, la ciudad es la de nacimiento: `low`, y si el artista ya tiene escena por tag o P135 no se le añaden las de regla. Con `name_match`, `low`.
- Máximo 5 escenas por artista; primero las de tag o P135.

- [ ] **Step 1: pruebas**

```python
def test_group_in_place_genre_and_years_gets_scene():
    profile, facets = build(artist_type="Group", city="Gothenburg", country_code="SE", tags=("melodic death metal",), first_album="1995")
    assert profile.scene == ["gothenburg melodic death metal"]
    assert facets["scene"] == {"sources": ["scene_rule"], "confidence": "medium"}

def test_same_city_in_another_country_gets_nothing():
    assert matching(DEFS, city="Manchester", country="United States", genres=["indie rock"], decades=["1980s"]) == []

def test_band_active_only_after_the_scene_gets_nothing():
    assert matching(DEFS, city="Seattle", country="United States", genres=["grunge"], decades=["2010s"]) == []

def test_unreviewed_definition_is_ignored():
    assert matching(UNREVIEWED, city="Seattle", country="United States", genres=["grunge"], decades=["1990s"]) == []

def test_person_scene_from_rule_is_low():
    _, facets = build(artist_type="Person", city="Seattle", country_code="US", tags=("grunge",), first_album="1992")
    assert facets["scene"]["confidence"] == "low"

def test_definitions_file_is_consistent():
    names = [d.name for d in load()]
    assert len(names) == len(set(names)) and 100 <= len(names) <= 150
    assert all(d.places and d.genres and (d.last_year is None or d.first_year <= d.last_year) for d in load())
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar con `tomllib`.
- [ ] **Step 4:** redactar el borrador de 100 a 150 escenas, sin APIs de pago, todas con `reviewed = false`; ante la duda sobre un lugar, un año o un género, no incluir la escena.
- [ ] **Step 5:** `python -m src.eval.scene_report --catalog … --out …`: por cada definición, revisada o no, cuántos artistas del catálogo cumplen la regla y cuántos son de la biblioteca, con 10 ejemplos por `rg_count`, para revisar el borrador.
- [ ] **Step 6:** `.venv/bin/pytest -q` → pasan. Commit `feat: scenes from reviewed place, era and sound definitions`.

### Task 7: Álbumes canónicos

**Files:** Create `src/merge/albums.py`, `tests/merge/test_albums.py`; Modify `src/merge/build_canonical.py`.

**Interfaces:**
- `albums.iter_albums(root: Path, work_db: Path) -> Iterator[AlbumEvidence]`
- `albums.build_album(ev: AlbumEvidence, taxonomy: Taxonomy) -> tuple[AlbumProfile, dict]`
- `canonical/albums.parquet`: `rg_mbid, artist_mbid, title_norm, first_date, official, profile_json, facets_json, content_hash`.

Reglas: `entity_id` es el MBID del `release-group`; el artista es el primer crédito; `genres` salen de sus tags con la regla de umbral de artista (D2); `raw_genres`, hasta 20 tags con votos positivos; `editions`, releases oficiales por fecha (sin fecha al final), máximo 20; `track_count`, el de la primera edición oficial; `discogs_master_id` de `links`. Confianza: `high` con géneros y release oficial, `medium` con uno de los dos, `low` sin ninguno. Se omiten los grupos cuyo primer crédito es un artista comodín.

- [ ] **Step 1: pruebas**

```python
def test_editions_sorted_with_undated_last(album_for):
    # A partial date counts as the end of its period (amended during execution).
    assert [e.release_date for e in album_for("rg1").editions] == ["1971-08-20", "1971", None]

def test_editions_capped_at_twenty(album_for):
    assert len(album_for("many").editions) == 20

def test_group_without_official_release_is_low(album_for):
    assert album_for("boot").editions == [] and album_for("boot").confidence == "low"

def test_various_artists_compilation_is_skipped(albums):
    assert "compilation" not in albums

def test_genres_are_not_inherited_from_artist(album_for):
    assert album_for("untagged").genres == []
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar agregando por particiones y escribiendo por lotes.
- [ ] **Step 4:** `.venv/bin/pytest tests/merge -q` → pasan.
- [ ] **Step 5:** commit `feat: canonical album profiles`.

### Task 8: Tracks de la biblioteca

**Files:** Create `src/merge/tracks.py`, `tests/merge/test_tracks.py`; Modify `src/etl/extract_local_library.py`, `src/merge/build_canonical.py`.

**Interfaces:**
- `local_library` gana `tracks`: las columnas de Postgres que necesita `TrackProfile`, más `local_id`, `artist_local_id`, `recording_mbid` y `release_mbid`, deduplicadas por grabación, huella e ID local con la consulta `TRACKS_SQL` de `build_music_entity_profiles.py`.
- `tracks.iter_tracks(root: Path) -> Iterator[TrackProfile]`; `canonical/tracks.parquet`: `entity_id, recording_mbid, artist_key, title_norm, profile_json`.

Reglas: `artist_mbid` sale de la identidad local (con `name_match` la confianza es `low`; un `local:<id>` deja `artist_mbid` a `null`); `release_group_mbid` sale de `mb_release` por `release_mbid`, nunca por título; géneros con la taxonomía del catálogo.

- [ ] **Step 1: pruebas**

```python
def test_release_group_comes_from_release_id(tracks):
    assert tracks["rec1"].release_group_mbid == "rg1"

def test_unknown_release_is_still_published(tracks):
    assert tracks["gone"].release_group_mbid is None

def test_name_matched_artist_lowers_confidence(tracks):
    assert tracks["matched"].confidence == "low"

def test_artist_with_local_id_has_no_mbid(tracks):
    assert tracks["own"].artist_mbid is None
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: library track profiles`.

### Task 9: Catálogo y API

**Files:** Modify `src/catalog/build.py`, `src/service/resolve.py`, `src/service/app.py`, `src/eval/run_eval.py` y sus pruebas.

**Interfaces:**
- Tablas `albums(rg_mbid TEXT PRIMARY KEY, artist_mbid, title_norm, first_date, official, profile_json, facets_json)`, con índices en `artist_mbid` y `title_norm`; `tracks(entity_id TEXT PRIMARY KEY, recording_mbid, artist_key, title_norm, profile_json)`, con índice en `recording_mbid`.
- `GET /v1/albums/{rg_mbid}`; `GET /v1/artists/{id}/albums?limit=100&offset=0`, por primera fecha; `GET /v1/albums?artist={id}&q={título}`; `GET /v1/tracks/{recording_mbid o entity_id}`.
- Respuestas con la envoltura de artistas (`status, profile, meta, alternatives`); lo ausente da 404 y queda en el registro de consultas.
- `/v1/health` añade `albums` y `tracks`. La evaluación añade latencia de álbumes y tracks, cobertura de sellos y resolución de las grabaciones locales.

- [ ] **Step 1: pruebas**

```python
def test_album_by_id_matches_contract(client):
    AlbumProfile.model_validate(client.get(f"/v1/albums/{RG}").json()["profile"])

def test_artist_albums_are_paged(client):
    assert len(client.get(f"/v1/artists/{MBID}/albums", params={"limit": 1}).json()["albums"]) == 1

def test_album_search_needs_artist_and_title(client):
    assert client.get("/v1/albums", params={"q": "x"}).status_code == 422

def test_track_by_recording_id(client):
    TrackProfile.model_validate(client.get(f"/v1/tracks/{REC}").json()["profile"])

def test_catalog_without_releases_still_publishes(canonical_without_releases, out):
    build(canonical_without_releases, out, 1, [])
```

- [ ] **Step 2:** ejecutar → fallan.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** `.venv/bin/pytest -q` → pasan.
- [ ] **Step 5:** commit `feat: serve albums and library tracks`.

### Task 10: Documentación

- [ ] Actualizar `README.md`, `AGENTS.md` y el diseño; marcar como sustituidos `parse_musicbrainz_releases.py`, `parse_musicbrainz_reference.py` y `parse_discogs.py`. Commit `docs: describe phase 2`.

### Task 11: Construcción real y aceptación

- [x] **Step 1:** exigir 60 GB libres; reexportar `local_library` en `data/processed/snapshots/phase2b/2026-12-03` y construir desde él el canónico (el snapshot de la tarea 5, `phase2/…`, ya no se funde).
- [x] **Step 2:** ensayar el catálogo con `--out-dir` en un directorio nuevo y vacío (publica allí y no borra nada fuera de él) y evaluarlo con la API y un `--miss-log` aparte (procedimiento en el `README.md`). Si vale, publicar **una sola vez** en `data/processed/catalog/`: repetir la construcción cuenta como una versión nueva y vuelve a podar.
- [x] **Step 3:** evaluar con la API, de nuevo con un `--miss-log` aparte, e informar de cada objetivo como cumplido o no: sellos procedentes de lanzamientos, memoria menor de 4 GB, reconstrucción menor de 12 h y p95 menor de 50 ms.
- [x] **Step 4:** informar, sin objetivo fijado, de artistas con escena (hoy 5.375, de ellos unos 800 por tags) con las definiciones revisadas y, aparte, lo que daría el borrador completo, artistas con sellos (hoy 52.635, desde Wikidata), álbumes, álbumes con género, grabaciones locales resueltas, tamaño del catálogo y `peak_era` de The Rolling Stones (hoy `1990s`).
- [ ] **Step 5:** regenerar el borrador de referencia solo si no tiene filas verificadas; commit de resultados. Revisión independiente de la rama.

**Resultado (2026-12-04):**

- Step 1: `local_library` extraído (136.682 registros, 0 errores, 44 s, 704 MB) y canónico construido en `phase2b/2026-12-03` (1.004 s, 2.677 MB; sin fuentes ausentes).
- Step 2: ensayo en `data/processed/rehearsal` (403 s, 8,45 GB; el directorio sigue en disco) y una sola publicación: `2026-12-03-5` (416 s, 669 MB). Borró `2026-12-03` y `2026-12-03-2`.
- Step 3: evaluación con la API sobre el ensayo y repetida sobre el publicado (p95 por identificador o nombre entre 1,0 y 1,3 ms). Sellos desde lanzamientos: cumplido. Memoria menor de 4 GB: cumplido. p95 menor de 50 ms por identificador o nombre: cumplido. Reconstrucción menor de 12 h: **no demostrado**, solo estimada por etapas.
- Step 4: artistas con escena 807 (ninguna definición revisada); el borrador completo daría 2.192 coincidencias de grupo sumadas por definición, 65 de la biblioteca; artistas con sellos 1.022.028; álbumes 4.368.882, 1.512.722 con género; grabaciones locales resueltas 47.802 de 47.802; catálogo 8,45 GB; época pico de The Rolling Stones `1960s`.
- Step 5: referencia regenerada (100 candidatos sin verificar; no había filas verificadas; los nombres de la biblioteca se quedan, por decisión del usuario) y resultados en commit. La revisión final de la rama se hizo antes de esta tarea y los commits posteriores tuvieron una revisión acotada, aprobada.

## Menores aplazados (anotados al cerrar la fase 2)

Artistas, fuentes y merge:

- Con `name_match`, una faceta baja de confianza aunque sus otras fuentes la sostengan sin esa unión.
- Wikidata: P740 se extrae y no se lee; las afirmaciones de rango normal conviven con las preferentes; faltan pruebas de reanudación y de dos artistas locales que piden el mismo nombre.
- Comodines: los vecinos retirados no se sustituyen y `build_peers` sigue puntuándolos; sus alias no se detectan en filas sin MBID; una fila con MBID comodín marca prioridad local; un nombre ambiguo solo entre un comodín y un artista real se resuelve al real.
- `DD` y `XG` dan dos nombres a Alemania Oriental.
- Los enlaces de Discogs compartidos por varios artistas no aportan evidencia de Discogs.

Extractores:

- Los antiguos no protegen identificadores numéricos desbordados; un master de Discogs desbordado en `mb_release_group` abortaría al escribir.
- Un `mb_release_group` antiguo a medias se reanudaría sin `title` ni `links`.
- Faltan pruebas de reanudación y de entidades XML en los extractores de la fase 2; el año máximo de Discogs depende de la fecha de ejecución.
- `local_library`: el directorio de partes se crea con permisos `0700`; los pasos del cambio quedan fuera del `try`; una extracción durante una fusión podría leerse a medias; artistas y tracks se leen con aislamiento `read committed`.

Álbumes y tracks:

- La década puede salir con confianza alta desde la fecha de un pirata, no tiene límite superior y las fechas con `??` se ordenan mal.
- Falta una prueba aislada del desempate por número de pistas.
- Una copia sin recording MBID no se une con otra de la misma huella que sí lo tiene (hasta 1.884 entradas de más).
- Un valor inválido en la biblioteca detiene toda la fusión.

Catálogo, API y escenas:

- La búsqueda de álbum admite 200 caracteres y corta en 10 los resultados ambiguos sin avisar.
- `--min-albums` y un Parquet declarado y ausente fallan al final de la carga.
- Poda: los nombres que no son fecha no se podan; un error al borrar hace parecer fallida una publicación correcta; no se hace `fsync` del directorio antes de borrar; publicar sobre un `catalog.sqlite` que sea un fichero normal no protege su origen.
- Escenas: nombres de ciudad ambiguos en EE. UU.; el servicio relee `scenes.toml` sin reconstruir y el catálogo no guarda su huella; el validador no ve los nueve nombres fijos.
- Módulos que importan funciones privadas de otros y pruebas acopladas.
