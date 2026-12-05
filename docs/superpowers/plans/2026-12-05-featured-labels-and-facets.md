# Sellos destacados y facetas por valor: plan de implementación (entrega 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** que `crate-brain` sepa qué discos pertenecen a cada sello destacado, publique facetas por valor en artistas, álbumes y tracks, permita explorar sellos y escenas, y reconozca en los tags solo los sellos del registro.

**Architecture:** un registro TOML revisado a mano identifica los sellos. La fusión calcula, con DuckDB, la relación disco–sello y el año de cada edición oficial y las escribe junto al canónico. El catálogo las carga en tablas nuevas y el servicio compone `meta.facet_values` al consultar, con funciones puras: lo heredado no se guarda copiado.

**Tech Stack:** Python 3.14, DuckDB, PyArrow, SQLite (JSON1), Pydantic, FastAPI, pytest.

**Spec:** [`docs/superpowers/specs/2026-12-05-facets-and-labels-design.md`](../specs/2026-12-05-facets-and-labels-design.md). Candidatos: [borrador de 77 sellos](../specs/2026-12-05-featured-labels-draft.md).

**Alcance:** solo la entrega 1 de la sección 11. La parte de Crate (sección 9; entregas 2 y 3) tendrá su propio plan en su repositorio. La entrega 4 no entra.

## Global Constraints

- `ArtistProfile`, `AlbumProfile` y `TrackProfile` no cambian. La regla nueva de época (hasta 4 décadas con el 15 %) vive solo en `meta.facet_values`; `Era.active_decades` queda igual.
- Nadie marca `reviewed = true` en `featured_labels.toml` ni en `scenes.toml`: solo el usuario. Las pruebas usan registros propios.
- Los slugs son los de `slugify_facet` de Crate: NFKD a ASCII sobre el texto recortado y en minúsculas, `[^a-z0-9]+` → `-`, sin guiones en los extremos. Casos fijos: `r&s` → `r-s`, `soñua` → `sonua`, `2 tone records` → `2-tone-records`.
- Todo valor de `facet_values` y toda relación disco–sello lleva fuente y confianza. Sin evidencia no hay valor.
- Lo que importa `src.service` no puede importar `duckdb`, `pyarrow` ni `pycountry` (`tests/service/test_image_requirements.py`).
- DuckDB con `MEMORY_LIMIT` y `THREADS` de `src.merge.evidence`; las agregaciones grandes, por porciones con `releases.partitioned`.
- Pruebas con datos sintéticos, sin volcados, red ni Postgres.
- No se escribe en `data/`. Las lecturas de datos reales van con `nice -n 19 ionice -c3`, después de mirar que no corre ningún ETL, y escriben en un directorio temporal.
- Reconstruir canónico o catálogo, publicar, fusionar y subir necesitan permiso del usuario en ese momento.
- Código, identificadores y mensajes en inglés; documentación en español.
- Rama de trabajo `feat/featured-labels`, creada desde `docs/facets-and-labels-2`. No se fusiona `fix/tag-label-rules`.
- Se ejecuta en un worktree (superpowers:using-git-worktrees): el servicio de prueba corre desde el checkout principal y, si se reinicia, serviría código a medio hacer. En el worktree, `.venv/bin/…` significa `"$MAIN/.venv/bin/…"` y los datos reales se leen de `"$MAIN/data/…"`, con `MAIN=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")`. Antes de la primera prueba, `"$MAIN/.venv/bin/python" -c "import src; print(src.__file__)"` debe imprimir una ruta del worktree.
- Las pruebas construyen `FeaturedLabel` directamente (con MBIDs cortos como `L1` o `L-UA`), sin pasar por `load()`. Las que pasan un TOML, como la orden del informe con `--labels`, usan UUIDs.

## Decisiones que apruebas con el plan

El diseño no las fijaba.

| # | Decisión | Motivo | Alternativa |
|---|---|---|---|
| P1 | El registro solo afecta a `/v1/tags/normalize`. La fusión sigue leyendo géneros sin sellos | así marcar `sub pop` no quita el género `pop` a ningún artista ni mueve la cobertura | pasarlo también a la fusión |
| P2 | El actualizador **no** detecta cambios del registro ni del código de fusión: aplicarlos exige reconstruir a mano, con tu permiso, o esperar a la siguiente ejecución con volcados nuevos | hoy pasa igual con `scenes.toml` | ampliar la huella: marcar una entrada bastaría para que la siguiente ejecución reconstruya y publique |
| P3 | El «primer año» de un disco es el de la edición oficial fechada más antigua de MusicBrainz **o** Discogs | si MusicBrainz solo conoce la reedición, Discogs evita contarla como original. A cambio, un año erróneo y temprano convierte originales en reedición | solo MusicBrainz |
| P4 | La mayoría para confianza alta se cuenta sobre las ediciones de MusicBrainz del primer año. Si solo Discogs sostiene el original, baja | sumar las dos fuentes cuenta dos veces la misma edición física | sumar ambas |
| P5 | En un sello `marked`, una marca tras un nombre de una palabra solo vale al principio del tag (`sun records` sí, `blue sun records` no). El tag entero (`sun`, `factory`) lo sigue nombrando, como dice el diseño | es el arreglo de falsos positivos que aprobaste en la rama anterior | marca en cualquier posición |
| P6 | El catálogo gana `release_years` con todas las ediciones oficiales fechadas, para saber si tu copia es posterior | el catálogo solo guarda 20 ediciones por álbum. Coste estimado, sin medir: unos 450 MB | usar solo esas 20: 320 de tus copias presentes en el volcado no salen en ellas (no medido cuántas son oficiales con fecha) |
| P7 | `GET /v1/labels/{slug}/albums` devuelve por defecto `role=original` | coincide con la radio | todos los roles |
| P8 | La edición de tu copia solo se pide por el lote de álbumes (`release_mbid`) | es la vía que usará Crate | parámetro también en `GET` |
| P9 | En un disco compartido, el sello cuenta para el artista del álbum (el primero acreditado) | es el artista que ya tiene el catálogo | todos los acreditados |

## Review Focus

1. Identificador equivocado u homónimo en el registro: la entrada queda sin discos y la reconstrucción y el informe lo dicen (tareas 3 y 9).
2. Catálogo publicado antes de este cambio servido con el código nuevo: las consultas responden 200 sin `facet_values`, las listas de sellos salen vacías y los tags no dan sello (tareas 6, 7 y 8).
3. Una fecha temprana en una sola edición convierte el original en reedición: el comportamiento queda fijado y la muestra lo deja ver (tareas 2 y 9).
4. `release_mbid` de otro álbum, desconocido o en mayúsculas: sin valor de edición ajeno y sin error (tarea 6).
5. Registro sin ninguna entrada revisada (como llega): la fusión y el catálogo se construyen con cero relaciones (tareas 3 y 4).

## Estructura de ficheros

| Fichero | Responsabilidad |
|---|---|
| `src/merge/featured_labels.toml`, `src/merge/featured_labels.py` (nuevos) | registro de sellos y su validación |
| `src/merge/memberships.py` (nuevo) | relación disco–sello y año de cada edición, desde el snapshot |
| `src/merge/facet_values.py` (nuevo) | reglas puras de facetas por valor |
| `src/service/facets.py` (nuevo) | lee del catálogo lo que esas reglas necesitan |
| `src/service/browse.py` (nuevo) | rutas de sellos y escenas |
| `src/merge/labels.py` | reescrito: reconoce en un tag los sellos del registro |
| `src/eval/label_report.py`, `src/eval/accuracy_sample.py` (nuevos) | revisar la lista y medir la exactitud |

---

### Task 1: registro de sellos destacados

**Files:**
- Create: `src/merge/featured_labels.py`, `src/merge/featured_labels.toml`
- Modify: `src/common/names.py`
- Test: `tests/merge/test_featured_labels.py`

**Interfaces:**
- Produces:
  - `src.common.names.facet_slug(value: str) -> str`
  - `@dataclass(frozen=True) class FeaturedLabel: facet: str; mbids: tuple[str, ...]; discogs_ids: tuple[int, ...]; aliases: tuple[str, ...]; tag_match: str; takes_genre: bool; reviewed: bool`, propiedad `slug -> str`
  - `DEFAULT_PATH: Path`, `load(path: Path = DEFAULT_PATH) -> tuple[FeaturedLabel, ...]`, `reviewed(labels) -> tuple[FeaturedLabel, ...]`
  - `as_record(label) -> dict` y `from_record(record: dict) -> FeaturedLabel` (sin validar: lo usan los ficheros canónicos)

- [ ] **Step 1: escribe las pruebas**

```python
@pytest.mark.parametrize("name,slug", [
    ("Relapse", "relapse"), ("r&s", "r-s"), ("soñua", "sonua"),
    ("2 tone records", "2-tone-records"), (" Wax Trax! ", "wax-trax"), ("東京", "")])
def test_facet_slug_matches_crate(name, slug):
    assert facet_slug(name) == slug

ENTRY = '''[[label]]
facet = "relapse"
mbids = ["4189cc4f-fb38-4d62-8271-dbd247585117"]
tag_match = "anywhere"
takes_genre = false
reviewed = false
'''
WARP = (ENTRY.replace("relapse", "warp").replace("4189cc4f", "46f0f4cd")
        .replace("reviewed = false", "reviewed = true"))

def test_optional_fields_default_to_empty(tmp_path):
    label, = load(write(tmp_path, ENTRY))
    assert (label.discogs_ids, label.aliases, label.slug) == ((), (), "relapse")

def test_only_reviewed_entries_are_effective(tmp_path):
    assert [label.facet for label in reviewed(load(write(tmp_path, ENTRY + WARP)))] == ["warp"]

def test_records_round_trip(tmp_path):
    label, = load(write(tmp_path, ENTRY))
    assert from_record(json.loads(json.dumps(as_record(label)))) == label

def test_the_shipped_list_loads():
    labels = {label.facet: label for label in load()}
    assert "4189cc4f-fb38-4d62-8271-dbd247585117" in labels["relapse"].mbids
    assert labels["sub pop"].takes_genre
```

Y una prueba parametrizada `test_a_bad_entry_is_rejected(tmp_path, text, message)` que espera `ValueError` con: clave desconocida en la entrada; clave desconocida en la raíz; falta `mbids`; `mbids` vacío; MBID que no es un UUID; el MBID `157afde4-4bf5-4039-8ad2-5a15acc85176` (`[no label]`); MBID repetido en dos entradas; `discogs_ids` no entero o repetido en dos entradas; `tag_match = "sometimes"`; `reviewed = "yes"`; facet sin slug (`"東京"`); dos entradas con el mismo slug; una grafía (facet o alias) que ya usa otra entrada.

- [ ] **Step 2:** `.venv/bin/pytest tests/merge/test_featured_labels.py -q` → FAIL (no existe el módulo).

- [ ] **Step 3: implementa** `facet_slug` y `featured_labels.py` al estilo de `src/merge/scenes.py` (validación explícita, `tomllib`). Las grafías se comparan con `scenes.key`; una entrada puede repetir las suyas.

- [ ] **Step 4: genera `featured_labels.toml`** a partir de la tabla del borrador, una entrada `[[label]]` por fila y en su orden: `facet` = columna «Faceta»; `mbids` = la columna del identificador; `aliases` = la columna «Sello» en minúsculas si difiere de `facet`; `tag_match = "marked"` si «En un tag» dice «con `records` o tag entero», si no `"anywhere"`; `takes_genre = true` solo en `sub pop`; `discogs_ids = []`; `reviewed = false` en todas. Cabecera comentada en inglés que explique los campos y que solo cuenta lo revisado.

- [ ] **Step 5:** `.venv/bin/pytest tests/merge/test_featured_labels.py -q` → PASS. Y:
  `.venv/bin/python -c "from src.merge.featured_labels import load, reviewed; l=load(); print(len(l), len(reviewed(l)), sum(x.tag_match=='marked' for x in l))"` → `77 0 26`.

- [ ] **Step 6: commit** `feat: add the registry of featured labels`

---

### Task 2: pertenencia disco–sello y año de cada edición

**Files:**
- Create: `src/merge/memberships.py`
- Test: `tests/merge/test_memberships.py`

**Interfaces:**
- Consumes: `FeaturedLabel` (tarea 1); `evidence._register`, `MEMORY_LIMIT`, `THREADS`; `releases.partitioned`, `NO_LABEL_MBID`; `facets.EARLIEST_RECORDING`.
- Produces:
  - `ALBUM_LABELS: pa.Schema` = `rg_mbid, artist_mbid, slug, label_mbid, role, confidence` (string), `sources` (list<string>), `first_year, first_year_editions, first_year_total` (int32), `countries` (list<string>)
  - `RELEASE_YEARS: pa.Schema` = `release_mbid, rg_mbid` (string), `year, first_year` (int32)
  - `write_discography(root: Path, albums: Path, labels: Sequence[FeaturedLabel], out_dir: Path, today: date, *, release_years: bool = True) -> dict[str, int]`: escribe `out_dir/album_labels.parquet` y, salvo con `release_years=False`, `out_dir/release_years.parquet` (fichero temporal y renombrado); devuelve `{"album_labels": n, "release_years": m}`. Su base de trabajo va en un directorio temporal bajo `out_dir`. De `albums` solo lee `rg_mbid` y `artist_mbid`.

**Reglas:**
- Ediciones de un grupo: releases `Official` de MusicBrainz (una por `release_mbid`) y releases de Discogs con `unofficial` no cierto del master enlazado, solo si el grupo enlaza exactamente uno. Año válido: `1860 ≤ año ≤ today.year + 1`.
- Identificadores de Discogs de una entrada: los suyos más los que `mb_label__links` enlaza **solo** a MBIDs de esa entrada.
- `first_year`: mínimo año válido entre las ediciones de las dos fuentes (P3).
- `role`: `original` si alguna edición con el sello es de `first_year`; `reissue` si alguna con el sello tiene año; `undated` en el resto.
- `confidence`: original con alguna edición de MusicBrainz del primer año con el sello → `high` si `2 × first_year_editions > first_year_total`, si no `medium`; original sostenido solo por Discogs → `low`. `reissue` y `undated` → `medium` si algún release de MusicBrainz lleva el sello, `low` si solo Discogs. `first_year_editions` y `first_year_total` cuentan ediciones de MusicBrainz (P4).
- `sources`: `discogs_release` y `musicbrainz_release`, ordenadas, las que ponen el sello en alguna edición.
- `label_mbid`: el MBID de la entrada en más ediciones de MusicBrainz (las del primer año si el original viene de MusicBrainz), a igualdad el menor; nulo sin evidencia de MusicBrainz.
- `countries`: países de MusicBrainz, ordenados y sin nulos, de las ediciones del primer año con el sello si es `original`; si no, de todas las que lo llevan.
- Una fila por (`rg_mbid`, slug), solo para grupos presentes en `albums`.
- `release_years`: releases oficiales de MusicBrainz con año válido de los grupos de `albums`.
- Sin `mb_release` en el snapshot, ficheros vacíos con su esquema.

- [ ] **Step 1: escribe las pruebas.** Fixture con `build_root` y un `albums.parquet` escrito a mano (artista `A` en todos). Entradas: `alpha` (`mbids=("L1",)`) y `beta` (`mbids=("L2",)`, `discogs_ids=(77,)`). `mb_label__links`: `L1`→11; 12 → `L1` y `LX`. Un grupo por caso:

| Grupo | Datos | Fila esperada |
|---|---|---|
| `major` | tres releases de 1990, dos con `L1` (países `ES`, `FR`) | `alpha`, original, high, 2 de 3, `["ES","FR"]`, `label_mbid="L1"` |
| `minor` | dos de 1990, una con `L1` | original, medium, 1 de 2 |
| `re` | 1990 sin sello; 2005 con `L1` | reissue, medium, `first_year=1990` |
| `undated` | un release sin fecha con `L1` | undated, medium, `first_year` nulo |
| `dc` | MB 1990 sin sello; su master tiene un release de 1990 con el sello 11 | original, low, `["discogs_release"]`, `label_mbid` nulo, 0 de 1 |
| `unofficial` | como `dc`, con el release de Discogs `unofficial` | ninguna |
| `twomasters` | enlaza dos masters; uno tiene el sello 11 | ninguna |
| `early` | MB 1990 con `L1`; Discogs 1985 sin sello del registro | reissue, medium, `first_year=1985` |
| `shared` | Discogs con el sello 12 | ninguna |
| `explicit` | Discogs 1990 con el sello 77 | `beta`, original, low |
| `boot` | release `Bootleg` con `L1` | ninguna |
| `outside` | con `L1`, ausente de `albums.parquet` | ninguna |

Además: `test_release_years_cover_official_dated_releases` (para `re`: filas de 1990 y 2005 con `first_year=1990`; ni el bootleg ni el release sin fecha aparecen), `test_no_entries_give_no_memberships` y `test_a_snapshot_without_releases_gives_empty_files`.

- [ ] **Step 2:** `.venv/bin/pytest tests/merge/test_memberships.py -q` → FAIL.
- [ ] **Step 3: implementa** `memberships.py`. Filtra primero las ediciones que llevan un sello del registro y agrega solo sus grupos; el mínimo año por grupo y `release_years`, con `partitioned` sobre `hash(rg_mbid)`.
- [ ] **Step 4:** la misma orden → PASS.
- [ ] **Step 5: commit** `feat: compute which release groups belong to each featured label`

---

### Task 3: el canónico incluye sellos, ediciones y décadas principales

**Files:**
- Modify: `src/merge/facets.py`, `src/merge/build_canonical.py`
- Test: `tests/merge/test_facets.py`, `tests/merge/test_canonical_labels.py` (nuevo)

**Interfaces:**
- Consumes: tareas 1 y 2.
- Produces:
  - `facets.principal_decades(ev: ArtistEvidence, today: date) -> list[str]`; `PRINCIPAL_SHARE = 0.15`, `MAX_PRINCIPAL = 4`
  - `build_canonical.run(root, today, labels: Sequence[FeaturedLabel] | None = None, scenes: Sequence[SceneDefinition] | None = None) -> dict`; `None` significa lo revisado de cada fichero
  - En `canonical/`: `album_labels.parquet`, `release_years.parquet`, `featured_labels.json` (lista de `as_record`), `scenes.json` (lista de `{"name","first_year","last_year"}` de las definiciones revisadas); `artists.parquet` gana `principal_decades` (list<string>)
  - Manifiesto: `album_labels`, `release_years`, `featured_labels` (número) y `labels_without_albums` (slugs)

**Reglas:**
- Para las décadas cuentan los grupos `Album` o `EP` sin tipo secundario, con `official` distinto de `False` y año dentro de los mismos límites que `_release_years`. Década principal: al menos `PRINCIPAL_SHARE` del total; como mucho `MAX_PRINCIPAL`, las de más discos y a igualdad las antiguas; se devuelven en orden cronológico.
- La fusión sigue creando `Taxonomy` sin sellos (P1) y le pasa `scenes`.
- `write_discography` se llama cuando `albums.parquet` ya tiene su nombre final y antes del manifiesto.

- [ ] **Step 1: pruebas de décadas** en `test_facets.py`, con el constructor de evidencia del fichero:

| Discos de estudio | Resultado |
|---|---|
| 8 de los 90, 2 de los 2000 | `["1990s", "2000s"]` |
| 18 de los 90, 2 de los 2000 | `["1990s"]` |
| 17 de los 90, 3 de los 2000 | `["1990s", "2000s"]` |
| uno por década de los 60 a los 2010 | `["1960s","1970s","1980s","1990s"]` |
| solo singles, o solo directos | `[]` |
| un disco sin edición oficial y uno posterior a la disolución | no cuentan |

- [ ] **Step 2: pruebas del canónico** en el fichero nuevo, sobre `release_tables()` con fecha `1971` en `r1` y `1973` en `r3`, y una entrada `united artists` (`mbids=("L-UA",)`):
  - `album_labels.parquet` tiene `rg1` de `A` como `original`; `featured_labels.json` es `[as_record(UA)]`.
  - Una segunda entrada `ghost` (`mbids=("L-NONE",)`) deja `manifest["labels_without_albums"] == ["ghost"]` y la salida impresa la nombra.
  - Con `labels=()`: `manifest["album_labels"] == 0` y todos los ficheros existen.
  - Sin pasar `labels`, con `featured_labels.load` sustituido por una lista sin revisar (`monkeypatch`), `featured_labels.json` es `[]`.
  - Un disco compartido acreditado primero a `B` y luego a `A` da la relación solo a `B` (P9).
  - `artists.parquet` trae `principal_decades` para `A` y su perfil conserva `era.active_decades`.

- [ ] **Step 3:** `.venv/bin/pytest tests/merge/test_facets.py tests/merge/test_canonical_labels.py -q` → FAIL.
- [ ] **Step 4: implementa.**
- [ ] **Step 5:** `.venv/bin/pytest tests/merge -q` → PASS.
- [ ] **Step 6: commit** `feat: write featured label memberships and principal decades with the canonical tables`

---

### Task 4: tablas nuevas del catálogo

**Files:**
- Modify: `src/catalog/build.py`
- Test: `tests/catalog/test_build.py`

**Interfaces:**
- Consumes: los ficheros de la tarea 3.
- Produces (SQLite):

```sql
-- artists gains a last column: principal_decades TEXT (JSON list, or NULL)
CREATE TABLE featured_labels(slug TEXT PRIMARY KEY, name TEXT, aliases_json TEXT, mbids_json TEXT,
  discogs_ids_json TEXT, tag_match TEXT, takes_genre INTEGER, albums_original INTEGER,
  albums_reissue INTEGER, albums_undated INTEGER, artists INTEGER);
CREATE TABLE album_labels(rg_mbid TEXT, artist_mbid TEXT, slug TEXT, label_mbid TEXT, role TEXT,
  confidence TEXT, sources_json TEXT, first_year INTEGER, first_year_editions INTEGER,
  first_year_total INTEGER, countries_json TEXT, PRIMARY KEY(rg_mbid, slug));
CREATE TABLE release_years(release_mbid TEXT PRIMARY KEY, rg_mbid TEXT, year INTEGER,
  first_year INTEGER) WITHOUT ROWID;
CREATE TABLE scenes(slug TEXT PRIMARY KEY, name TEXT, first_year INTEGER, last_year INTEGER,
  artists INTEGER);
CREATE TABLE scene_artists(slug TEXT, mbid TEXT, PRIMARY KEY(slug, mbid)) WITHOUT ROWID;
```
Índices: `album_labels(slug, role, rg_mbid)` y `album_labels(artist_mbid)`.

**Reglas:** la carga va por lotes. Una relación sin fuentes o con un slug que no está en `featured_labels` aborta con `CatalogError`. Si el manifiesto declara `album_labels` o `release_years`, el fichero debe existir y el recuento cargado coincidir. Un canónico anterior (sin los ficheros ni las claves) publica con las tablas vacías. `featured_labels.artists` cuenta artistas con algún `original`. `scenes` tiene una fila por definición de `scenes.json` y por nombre de escena presente en algún perfil (sin años si no hay definición); los slugs vacíos se omiten. La tabla `labels` actual no se toca en esta tarea.

- [ ] **Step 1: escribe las pruebas** (`featured_db`: canónico de `release_tables()` fechado, con la entrada `united artists` y una definición de escena revisada):
  - `test_featured_labels_and_memberships_are_loaded`: fila de `rg1` y recuentos de `featured_labels`.
  - `test_release_years_are_loaded`.
  - `test_scene_artists_are_listed_by_slug`: un artista con tag `madchester` aparece en `scene_artists` y su escena en `scenes` sin años; la definición revisada, con ellos.
  - `test_a_membership_without_source_is_rejected` y `test_a_membership_of_an_unknown_label_is_rejected`.
  - `test_discography_rows_lost_since_the_manifest_are_rejected`, parametrizada sobre los dos ficheros, comprobando que sigue servido el catálogo anterior.
  - `test_a_canonical_without_discography_still_publishes`.
  - `test_an_unreviewed_registry_publishes_empty_tables`.
- [ ] **Step 2:** `.venv/bin/pytest tests/catalog -q` → FAIL en las pruebas nuevas.
- [ ] **Step 3: implementa** con un cargador propio; registra `facet_slug` en SQLite con `create_function`.
- [ ] **Step 4:** la misma orden → PASS.
- [ ] **Step 5: commit** `feat: load featured labels, edition years and scenes into the catalog`

---

### Task 5: reglas de facetas por valor

**Files:**
- Modify: `src/dataset/schema.py` (solo añade `FacetValue`)
- Create: `src/merge/facet_values.py`
- Test: `tests/merge/test_facet_values.py`

**Interfaces:**
- Produces:

```python
class FacetValue(StrictModel):
    dimension: Literal["origin", "era", "scene", "label", "version"]
    slug: str = Field(min_length=1)
    name: str = Field(min_length=1)
    confidence: Literal["low", "medium", "high"]
    sources: list[str] = Field(min_length=1)
    role: Literal["original", "reissue", "undated"] | None = None
    label_mbid: str | None = None
```
  - `@dataclass(frozen=True) class LabelRelation: slug: str; name: str; role: str; confidence: str; sources: tuple[str, ...]; label_mbid: str | None`
  - `@dataclass(frozen=True) class ArtistFacts: profile: Mapping; facets: Mapping; principal_decades: tuple[str, ...]; originals: tuple[LabelRelation, ...]` (una relación por disco original)
  - `artist_values(artist: ArtistFacts) -> list[FacetValue]`
  - `album_values(profile: Mapping, facets: Mapping, first_date: str | None, labels: Sequence[LabelRelation], artist: ArtistFacts | None, scene_years: Mapping[str, tuple[int, int | None]], copy: tuple[int, int] | None = None) -> list[FacetValue]` (`copy` = año de tu copia y primer año)
  - `track_values(title: str, album: Sequence[FacetValue] | None, artist: ArtistFacts | None) -> list[FacetValue]`
  - `title_marks(title: str) -> list[FacetValue]`

El módulo importa solo biblioteca estándar, `src.common.names` y `src.dataset.schema`.

**Reglas:**
- Orden: `origin`, `era`, `scene`, `label`, `version`. Ningún par (dimensión, slug) se repite: gana la mayor confianza.
- Un valor toma fuentes y confianza de la entrada de `facets` de la que sale (`origin.city`, `origin.country`, `era`, `scene`, `decade`); sin esa entrada no hay valor.
- Artista: ciudad y país; sus décadas principales; sus escenas; sus sellos, uno por slug de sus relaciones originales, con `role="original"`, la mejor confianza, las fuentes unidas y ordenadas, y el `label_mbid` de la mejor; ordenados por número de discos y slug.
- Álbum: el origen del artista; la década de `first_date` (año ≥ 1860) con `facets["decade"]`; las escenas del artista presentes en `scene_years` cuyo intervalo incluya el año; sus propias relaciones con su rol; versiones.
- Versiones, fuente `musicbrainz_release_group`, confianza `high`: tipos secundarios `Live`, `Compilation`, `Remix`, `Demo`, `Soundtrack`; tipos principales `EP`, `Single`. `studio` (`medium`) si es `Album` sin tipo secundario.
- Edición: con `copy`, `later edition` si su año supera al primero y `original edition` si no; `medium`; fuentes `["musicbrainz_release", "client_release_id"]`.
- Track: el origen de su artista; del álbum, época, escenas, sellos y versiones salvo la edición; y las marcas de su título.
- Marcas de título, sin distinguir mayúsculas, `low`, fuente `track_title`: `[\(\[][^\)\]]*\blive\b`, `[\(\[][^\)\]]*\bremix`, `[\(\[][^\)\]]*\bdemo\b`, `[\(\[][^\)\]]*\bacoustic\b`.

- [ ] **Step 1: escribe las pruebas**, con perfiles mínimos como diccionarios:

```python
@pytest.mark.parametrize("title,marks", [
    ("Song (Live)", ["live"]), ("Song [Demo Version]", ["demo"]), ("Song (DJ X Remixed)", ["remix"]),
    ("Song (Live Acoustic)", ["live", "acoustic"]), ("Live and Let Die", []),
    ("Song (Alive)", []), ("Demolition", [])])
def test_title_marks(title, marks):
    assert [value.slug for value in title_marks(title)] == marks
```
  y además: `test_artist_origin_is_two_values`; `test_artist_era_is_its_principal_decades`; `test_artist_labels_aggregate_original_discs` (dos discos del mismo sello, `low` y `high` → un valor `high`; el sello con más discos primero); `test_an_album_never_takes_the_artist_labels`; `test_a_scene_reaches_only_albums_of_its_years` (1985 y 1990 dentro de 1980–1990, 1991 fuera, definición sin año final abierta, escena sin definición nunca); `test_album_versions` (parametrizada por tipos, incluido `Interview` sin valores); `test_edition_of_a_copy` (mismo año → `original-edition`; posterior → `later-edition`; sin `copy`, ninguno); `test_a_track_inherits_its_album_but_not_the_edition`; `test_a_title_mark_does_not_repeat_the_album_type` (álbum `Live` y título `(Live)` → un solo `live`, `high`); `test_without_evidence_there_is_no_value`.
- [ ] **Step 2:** `.venv/bin/pytest tests/merge/test_facet_values.py -q` → FAIL.
- [ ] **Step 3: implementa.**
- [ ] **Step 4:** la misma orden → PASS.
- [ ] **Step 5: commit** `feat: derive sourced facet values for artists, albums and tracks`

---

### Task 6: `meta.facet_values` en las consultas

**Files:**
- Create: `src/service/facets.py`
- Modify: `src/service/resolve.py`, `src/service/batch.py`
- Test: `tests/service/test_facet_values_api.py` (nuevo)

**Interfaces:**
- Consumes: tareas 4 y 5.
- Produces:
  - `facets.available(db) -> bool` (existe `album_labels`)
  - `facets.for_artists(db, rows) -> dict[str, list[dict]]` por `mbid`; las filas traen `mbid, profile_json, facets_json`
  - `facets.for_albums(db, requests: Sequence[tuple[sqlite3.Row, str | None]]) -> list[list[dict]]`, alineada con `requests` (fila de álbum y `release_mbid` de la copia)
  - `facets.for_track(db, row) -> list[dict]`
  - `batch.AlbumItem.release_mbid: str | None = Field(default=None, max_length=MAX_ID)`

**Reglas:** cada valor se serializa con `model_dump(mode="json", exclude_none=True)`. `meta.facet_values` aparece en artista, álbum (por id, por título, en la lista del artista y en lote) y track; en un catálogo sin las tablas se omite la clave. Un lote o una página hace como mucho una consulta por tabla. La copia solo cuenta si su fila de `release_years` es del mismo grupo; el identificador se normaliza como los demás. El artista de un álbum o track es `profile["artist_mbid"]`; sin fila en `artists`, no hereda nada.

- [ ] **Step 1: escribe las pruebas.** Fixture a partir de `catalog_tables()` de `test_api.py`: `label_mbid="L-DGC"` en `RELEASE`; un release oficial `LATER` de 2011 del mismo grupo; el tag `seattle grunge` en `MBID`; el track «Lithium (Live)» en lugar de «Lithium»; registro con `dgc`; escena revisada `seattle grunge` (`United States`, `grunge`, 1986–1990).
  - `test_artist_facet_values`: origen `united-states`, época `1990s`, escena `seattle-grunge`, sello `dgc` `original`.
  - `test_album_facet_values`: `Nevermind` trae `dgc` con `role="original"` y `label_mbid="L-DGC"`, `studio`, y ninguna escena; `Bléach` (1989) trae la escena y ningún sello.
  - `test_a_batch_copy_says_its_edition`: `RELEASE` → `original-edition`; `LATER.upper()` → `later-edition`; el mismo grupo dos veces en un lote con copias distintas recibe cada uno la suya.
  - `test_a_copy_of_another_album_is_ignored`: `release_mbid` de otro grupo, desconocido o vacío → 200 sin valor de edición.
  - `test_track_facet_values`: `live` (`low`), `dgc` y `studio`.
  - `test_albums_of_artist_carry_facet_values`.
  - `test_profiles_still_match_their_contracts` con los tres modelos.
  - `test_an_older_catalog_serves_without_facet_values`: tras `DROP TABLE` de las cinco tablas nuevas, las consultas de artista, álbum, lista, lotes y track responden 200 y `"facet_values" not in meta`.
- [ ] **Step 2:** `.venv/bin/pytest tests/service/test_facet_values_api.py -q` → FAIL.
- [ ] **Step 3: implementa.**
- [ ] **Step 4:** `.venv/bin/pytest tests/service -q` → PASS (incluida `test_image_requirements.py`).
- [ ] **Step 5: commit** `feat: answer lookups with facet values and the edition of a copy`

---

### Task 7: rutas de sellos y escenas

**Files:**
- Create: `src/service/browse.py`
- Modify: `src/service/app.py`
- Test: `tests/service/test_browse.py` (nuevo)

**Interfaces:**
- Consumes: tareas 4 y 6; `ALBUM_ORDER`.
- Produces: `browse.router(open_catalog, miss) -> APIRouter` con:

| Ruta | Respuesta (todas con `catalog_version`) |
|---|---|
| `GET /v1/labels?q=` | `labels`: `[{slug, name, aliases, albums: {original, reissue, undated}, artists}]` |
| `GET /v1/labels/{slug}` | `label`: lo anterior más `mbids` y `discogs_ids` |
| `GET /v1/labels/{slug}/albums?role=&limit=&offset=` | `total, limit, offset, albums: [{profile, meta}]` |
| `GET /v1/labels/{slug}/artists?limit=&offset=` | `total, limit, offset, artists: [{id, name, country, albums}]` |
| `GET /v1/scenes?q=` | `scenes`: `[{slug, name, first_year, last_year, artists}]` |
| `GET /v1/scenes/{slug}` | `scene`: una de las anteriores |
| `GET /v1/scenes/{slug}/albums`, `/artists` | como las de sellos, sin `role` |

**Reglas:** `role` es repetible, de `original|reissue|undated`, por defecto `original`. `limit` y `offset` con los mismos límites que la lista de álbumes. Álbumes en `ALBUM_ORDER` (filtrando con una subconsulta: en un `JOIN`, `rg_mbid` sería ambiguo), con `meta.facet_values`. Artistas de un sello: solo con discos `original`, de más a menos y por `mbid`. Escena: álbumes de sus artistas cuyo primer año caiga en sus años; sin definición revisada, `total: 0`. Sus artistas, por `rg_count`. `q` filtra por subcadena normalizada de nombre o alias. Un slug desconocido es 404 con el sobre `not_found` y entra en el registro de fallos (`label` o `scene`). En un catálogo sin las tablas, las listas salen vacías y los slugs dan 404.

- [ ] **Step 1: escribe las pruebas** sobre la fixture de la tarea 6, con un segundo disco de `dgc` en rol `reissue`: índice y filtro `q`; detalle con identificadores; álbumes por defecto solo `original`; `role=original&role=reissue` da los dos; `role=bogus` → 422; paginación y `total`; artistas del sello; la escena con años lista solo `Bléach`; la escena `madchester` sin definición da `total: 0` pero tiene artistas; 404 y registro de fallos; `test_an_older_catalog_has_no_labels_or_scenes`.
- [ ] **Step 2:** `.venv/bin/pytest tests/service/test_browse.py -q` → FAIL.
- [ ] **Step 3: implementa** y registra el router en `create_app`.
- [ ] **Step 4:** `.venv/bin/pytest tests/service -q` → PASS.
- [ ] **Step 5: commit** `feat: browse featured labels and scenes`

---

### Task 8: los tags reconocen solo los sellos del registro

**Files:**
- Modify (reescritura): `src/merge/labels.py`, `tests/merge/test_labels.py`, `tests/merge/test_taxonomy_labels.py`
- Modify: `src/merge/taxonomy.py`, `src/service/app.py`, `src/catalog/build.py`, `tests/catalog/test_build.py`, `tests/service/test_api.py`

**Interfaces:**
- Consumes: `FeaturedLabel` (tarea 1), tabla `featured_labels` (tarea 4).
- Produces: `labels.MARKERS = ("records", "record", "recordings", "discos", "label")`; `LabelMatch(start, size, names, takes_genre)` con `span`; `LabelIndex(labels: Iterable[FeaturedLabel], tokenize)` y `match(tokens)`; `Taxonomy(extra_genres=(), scenes=None, labels: Iterable[FeaturedLabel] = ())`, que solo usa las revisadas.

**Reglas:**
- Grafías de una entrada: `facet` y `aliases`. `names` devuelve esas grafías sin repetir, `facet` primero.
- `anywhere`: cada grafía, sola o seguida de un marcador, en cualquier posición.
- `marked`: lo nombran (a) el tag entero igual a una de sus grafías y (b) una forma marcada dentro del tag: una grafía seguida de un marcador, o una grafía que ya termina en marcador. Si esa forma, sin sus marcadores finales, es una sola palabra, solo cuenta cuando abre el tag (P5).
- Se conservan el orden (las más largas primero, sin solaparse, resultado en orden del tag) y las reglas de géneros de `taxonomy` (`_cuts_genre`, `_holds_genre`, `takes_genre`).
- Se eliminan `SUFFIXES`, `BARE`, `ORDINARY`, `EXCLUDED`, `CLAIMING`, el parámetro `reserved`, y en el catálogo `LABEL_ROWS`, `MIN_LABEL_ARTISTS`, `_load_labels` y la tabla `labels`.
- El servicio construye la taxonomía con las filas de `featured_labels` como entradas revisadas; sin esa tabla, sin sellos.
- Comprobado el 2026-12-05: nada en `src/publish`, `src/update`, `src/eval` ni `deploy` lee la tabla `labels` (`run_eval.py` cuenta la faceta `labels` de los perfiles, que no cambia).

- [ ] **Step 1: reescribe las pruebas.** Registro de prueba: `sub pop` (anywhere, takes_genre, alias `sub pop records`), `oihuka`, `motown`, `metal blade` (alias `metal blade records`) en anywhere; `sun` (alias `sun records`), `2 tone records` (alias `two tone records`), `bcore` (alias `bcore disc`), `factory` y `epitaph` en marked; `rephlex` sin revisar. `Taxonomy(["punk", "grunge"], labels=…)`.

| Tag | Géneros | Sellos (primer nombre) |
|---|---|---|
| `punk oihuka` | `punk` | `oihuka` |
| `sub pop grunge` | `grunge` | `sub pop` |
| `sub pop` | ninguno | `sub pop` |
| `motown` | ninguno | `motown`, y escena `motown` |
| `sun`, `sun records`, `sun records rockabilly` | — | `sun` |
| `sun is shining`, `blue sun`, `blue sun records` | — | ninguno |
| `factory`, `factory records` | — | `factory` |
| `epitaph` | — | `epitaph` |
| `factory floor`, `epitaph metal` | — | ninguno |
| `2 tone records`, `ska two tone records` | — | `2 tone records` |
| `2 tone`, `two tone` | — | ninguno |
| `bcore`, `bcore disc`, `bcore records` | — | `bcore` |
| `punk bcore`, `punk bcore disc` | — | ninguno |
| `metal blade records` | `heavy metal` | `metal blade` |
| `heavy metal blade records` | `heavy metal` | ninguno |
| `rephlex`, `bad boy records`, `black label society`, `field recordings` | — | ninguno |

  Además: `names` de `oihuka` y de `sub pop` (sin repetidos); dos sellos en un tag, en orden; uno repetido, una vez; las palabras fuera del sello siguen contando (`dark sun records` no abre el tag y por tanto no da sello, `sun records dark` da sello y mood); sin sellos, `sub pop grunge` da `pop` y `grunge`; un análisis guardado sin `labels` sigue validando.
  En `test_build.py` sustituye `label_rows` y sus dos pruebas por `test_the_catalog_has_no_open_label_table`. En `test_api.py` sustituye las dos de normalización por: una entrada insertada en `featured_labels` se reconoce; sin la tabla, 200 y `labels: []`.
- [ ] **Step 2:** `.venv/bin/pytest tests/merge/test_labels.py tests/merge/test_taxonomy_labels.py tests/catalog tests/service -q` → FAIL.
- [ ] **Step 3: implementa.**
- [ ] **Step 4:** `.venv/bin/pytest -q` → PASS.
- [ ] **Step 5: commit** `feat: recognise only featured labels in tags`

---

### Task 9: informe de revisión y muestra de exactitud

**Files:**
- Create: `src/eval/label_report.py`, `src/eval/accuracy_sample.py`
- Test: `tests/eval/test_label_report.py`, `tests/eval/test_accuracy_sample.py`

**Interfaces:**
- Consumes: tareas 1, 2, 5 y 8.
- Produces:
  - `label_report.report(snapshot: Path, labels: Sequence[FeaturedLabel], today: date) -> str`; CLI `--snapshot-dir`, `--out`, `--labels` (por defecto el registro), `--overwrite`
  - `accuracy_sample.sample(snapshot: Path, out_dir: Path, size: int = 200, seed: int = 7) -> dict[str, int]` y `score(path: Path) -> tuple[int, int]` (juzgadas, correctas); CLI con subórdenes `sample` y `score`

**Reglas:**
- El informe calcula la pertenencia de **todas** las entradas, revisadas o no, con `write_discography(..., release_years=False)` en un directorio temporal, desde `canonical/albums.parquet`. El snapshot solo se lee; sin canónico, error claro.
- Tabla resumen y una sección `##` por entrada: nombre en MusicBrainz de cada MBID (con aviso si no está en el volcado); discos por rol; en la biblioteca, álbumes y tracks `original` y `reissue` y los cinco artistas con más; otros sellos con ediciones y el mismo nombre; hasta ocho tags de artista de MusicBrainz que la entrada capturaría al marcarla, con cuántos artistas. Al final, las entradas sin discos.
- La muestra lee `canonical/album_labels.parquet` y `featured_labels.json`, solo discos de la biblioteca, y `title_marks` sobre sus tracks. Escribe `labels.csv` (`artist, album, label, role, confidence, first_year, url, correct`) y `titles.csv` (`artist, title, mark, correct`), con `correct` vacío, mismo resultado para la misma semilla, y no sobrescribe. `url` = `https://musicbrainz.org/release-group/<rg>`. `score` cuenta `yes` y `no` e ignora los vacíos; otro valor es error.

- [ ] **Step 1: pruebas** con un snapshot sintético y su canónico en `tmp_path`: el informe incluye una entrada sin revisar con sus recuentos; un MBID ausente sale avisado y la entrada aparece sin discos; un homónimo se lista; un tag capturado aparece; no se escribe nada en el snapshot; `--out` existente sin `--overwrite` falla. La muestra solo contiene discos de la biblioteca, es repetible y se niega a sobrescribir; `score` sobre un CSV con `yes`, `no` y vacío da `(2, 1)`.
- [ ] **Step 2:** `.venv/bin/pytest tests/eval/test_label_report.py tests/eval/test_accuracy_sample.py -q` → FAIL.
- [ ] **Step 3: implementa.**
- [ ] **Step 4:** la misma orden → PASS.
- [ ] **Step 5: informe sobre datos reales, solo lectura.** Comprueba antes que no corre ningún ETL (`ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep`) y que `OUT` es un directorio temporal:
  `nice -n 19 ionice -c3 "$MAIN/.venv/bin/python" -m src.eval.label_report --snapshot-dir "$MAIN/data/processed/snapshots/auto/2026-12-04" --out "$OUT/label-report.md"`
  (desde el worktree, con `MAIN` como en las restricciones globales)
  → una sección por cada una de las 77 entradas; `relapse` con más de 100 álbumes `original` en la biblioteca (la medida previa, solo MusicBrainz y ese identificador, fue 140). Apunta tiempo y memoria. El informe nombra artistas de la biblioteca: no se versiona.
- [ ] **Step 6: commit** `feat: report featured label candidates and sample accuracy`

---

### Task 10: documentación

**Files:**
- Modify: `README.md`, `docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`, `docs/superpowers/specs/2026-12-05-facets-and-labels-design.md`

- [ ] **Step 1: README.** Rutas y `meta.facet_values`; `release_mbid` en el lote; la normalización de tags reconoce solo el registro; cómo revisar la lista (informe → marcar → reconstruir con permiso, porque el actualizador no detecta el cambio, P2); cómo sacar y puntuar la muestra; limitaciones (`Various Artists`, catálogos anteriores sin `facet_values` ni sellos, exactitud sin medir). Separa lo medido de lo estimado y di que el catálogo servido aún no incluye nada de esto.
- [ ] **Step 2:** en el diseño principal, encabeza «Sellos en la normalización de tags» con una línea que diga que queda sustituida; en el diseño nuevo, actualiza el estado y añade las decisiones P1 a P9.
- [ ] **Step 3:** `.venv/bin/pytest -q` → PASS.
- [ ] **Step 4: commit** `docs: record featured labels and facet values`

---

## Después del plan: pide permiso

Nada de esto forma parte de las tareas.

1. **Revisión de la lista (tuya).** Con el informe de la tarea 9, marca `reviewed = true`. Sin ninguna marcada, reconstruir no publica sellos.
2. **Reconstrucción local, con permiso.** En un snapshot nuevo, `data/processed/snapshots/labels/<fecha>`, con enlaces duros a las fuentes de `auto/2026-12-04`, sin descargas: fusión y catálogo (referencia medida el 2026-12-04: 962 s y 502 s; se espera algo más). Comprueba antes el espacio libre. **Publicar borra los catálogos anteriores a los dos previos** (hoy, `catalog-2026-12-03-5`).
3. **Muestra de exactitud (tuya):** 200 relaciones disco–sello y 200 marcas de título; objetivo, 95 % en las primeras.
4. **Prueba local antes de subir:** respuestas reales de un artista, un álbum, un sello y unos tags en el servicio de prueba, y tu visto bueno antes de fusionar o subir.
