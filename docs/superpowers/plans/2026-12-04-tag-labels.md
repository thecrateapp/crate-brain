# Sellos en la normalización de tags: plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** que `GET /v1/tags/normalize` devuelva en `labels` los sellos que nombra un tag.

**Architecture:** el catálogo gana una tabla `labels(name, artists)` calculada al construirlo. Las reglas de comparación viven en un módulo nuevo, `src/merge/labels.py`; `Taxonomy` las usa solo cuando recibe sellos, y quien se los da es el servicio. La fusión no cambia.

**Tech Stack:** Python 3.14, SQLite (JSON1), Pydantic, FastAPI, pytest.

**Spec:** [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](../specs/2026-12-03-music-catalog-service-design.md), sección 6, «Sellos en la normalización de tags».

## Global Constraints

- `ArtistProfile`, `AlbumProfile` y `TrackProfile` no cambian. `GenreTagAnalysis` solo gana `labels`, con valor por defecto `[]`.
- En `src/merge/` solo cambian `taxonomy.py` y el nuevo `labels.py`. La fusión nunca pasa sellos a `Taxonomy`: las facetas de artistas, álbumes y tracks quedan idénticas.
- Umbral de sello reconocido: `20` artistas, o cualquier sello de un artista de la biblioteca (faceta o ediciones).
- Los sellos se devuelven con la grafía del catálogo; las de una misma clave, primero la de más artistas y después por nombre; los de claves distintas, en el orden del tag.
- Durante el desarrollo no se escribe en `data/`. El catálogo servido se lee en solo lectura y con `nice -n 19 ionice -c3`.
- Reconstruir el catálogo (tarea 5) necesita permiso expreso del usuario en ese momento.
- Pruebas con datos sintéticos, sin volcados, red ni Postgres.
- Código, identificadores y mensajes en inglés; documentación en español.
- No se sube ni se fusiona nada sin que el usuario lo pida.

## Decisiones que apruebas con el plan

Aprobadas el 2026-12-04: regla D con la lista sin cambios, ejecución directa en `feat/tag-origin-countries`.

| # | Decisión | Motivo | Alternativa |
|---|---|---|---|
| L1 | **Cambia la regla que aprobaste.** Una palabra suelta solo nombra un sello sin marca si es el tag entero **y** está en una lista de sellos de una palabra; una frase, solo si es el tag entero | con la aprobada, el 5,37 % de las parejas artista–tag de Last.fm de la biblioteca afirmarían un sello (`favorite`, `amazing`, `best`); con esta, el 0,43 % | **A**, la aprobada: 5,37 % en Last.fm y 0,34 % en los géneros de la biblioteca; a cambio, cualquier sello de una palabra funciona suelto y una frase se reconoce dentro de un tag largo. **C**, sin lista: 0,39 % y 0,19 %, pero `island`, `motown` y `soñua` sueltos no dan sello |
| L2 | Lista propuesta de sellos de una palabra: `4ad`, `dischord`, `epitaph`, `factory`, `island`, `motown`, `soñua`, `virgin`, `warp` | son los ejemplos de la conversación y de la auditoría | añade o quita los que quieras |
| L3 | «Los sellos de la biblioteca» incluye los de las **ediciones** de sus álbumes, no solo los de la faceta del artista | la faceta se queda en 5 y deja fuera sellos como el original de un disco. Coste: 37 de unas 340 apariciones sin marca en Last.fm vienen solo de aquí | solo la faceta: 2.489 nombres menos |
| L4 | Una lista propuesta de 15 frases corrientes (`a cappella`, `pink floyd`, `working class`…) solo nombra un sello con marca | son tags habituales en MusicBrainz y a la vez sellos | no tener lista |
| L5 | Son corrientes también los géneros, moods, rasgos, gentilicios, regiones, siglas y términos que no son género; las escenas no | `motown` tiene que dar escena y sello | solo géneros, moods y gentilicios |
| L6 | `white label`, `no label`, `independent`, `unknown`, `official` y otros rellenos nunca son sello | son marcadores de falta de sello | devolverlos como cualquier otro |
| L7 | Un sello sin género dentro se queda sus palabras: `american recordings` no da país | el tag nombra el sello, no un origen | dar sello y país |
| L8 | `music` no es una marca: `happy music` sigue siendo solo un mood | «… music» es habitual en tags | tratarla como `records` |

Con la propuesta quedan frases de tags que se leen como sello cuando son el tag entero (`stand up`, `i feel good`, `at ease`). El ensayo de la tarea 4 las lista antes de publicar.

## Review Focus

1. Catálogo publicado antes de este cambio, sin tabla `labels`: la normalización responde igual que hoy, con `labels: []` (tarea 4).
2. Tag de opinión o palabra corriente que a la vez es un sello (`perfect`, `indie`, `pink floyd`): no se afirma el sello (tarea 1).
3. Género del vocabulario que coincide con un sello (`capriccio`): el género se mantiene y el sello solo aparece con marca (tarea 2).
4. Grafías con tildes, `ñ`, `&` o puntuación (`soñua`, `A&M Records`): se reconocen escritas de cualquiera de las dos formas (tarea 1).
5. Varios sellos o el mismo repetido en un tag: cada uno una vez, en el orden del tag (tareas 1 y 2).

---

### Task 1: reglas de comparación de sellos

**Files:**
- Create: `src/merge/labels.py`
- Test: `tests/merge/test_labels.py`

**Interfaces:**
- Produces:
  - `SUFFIXES`, `MARKERS`, `EXCLUDED`, `BARE`, `ORDINARY`, `CLAIMING`: `tuple[str, ...]`
  - `@dataclass(frozen=True) class LabelMatch: start: int; size: int; names: tuple[str, ...]; takes_genre: bool`, con la propiedad `span -> range`
  - `class LabelIndex: __init__(self, labels: Iterable[tuple[str, int]], tokenize: Callable[[str], tuple[str, ...]], reserved: AbstractSet[tuple[str, ...]] = frozenset())` y `match(self, tokens: tuple[str, ...]) -> list[LabelMatch]`

El módulo no importa `taxonomy`: recibe `tokenize` para evitar el ciclo.

**Reglas** (`labels` son pares `(nombre, artistas)`):

- Clave: `tokenize(nombre)` quitando del final los `SUFFIXES` mientras quede más de un token. Se ignoran los nombres sin tokens y las claves de `EXCLUDED`.
- Una clave de varias palabras es corriente si está en `reserved` o en `ORDINARY`.
- Formas que se registran para una clave:

  | Forma | 1 token | varios, no corriente | varios, corriente |
  |---|---|---|---|
  | la clave sola | solo si está en `BARE` y es el tag entero | solo si es el tag entero | no |
  | la clave + un `MARKERS` | en cualquier parte | en cualquier parte | en cualquier parte |
  | el nombre completo distinto de la clave, con un `MARKERS` dentro | en cualquier parte | en cualquier parte | en cualquier parte |
  | el nombre completo distinto de la clave, sin marca (solo `music`) | no | solo si es el tag entero | no |

- Para una clave de `CLAIMING`, la clave sola y todos sus nombres completos valen en cualquier parte.
- Una forma compartida por varias claves devuelve la unión de sus nombres, ordenada por `(-artistas, nombre)`, y vale en cualquier parte si alguna de ellas lo permite. `takes_genre` es cierto si alguna está en `CLAIMING`.
- `match` elige las formas más largas primero, sin solaparse, y devuelve los resultados ordenados por posición.

**Constantes exactas** (escritas como claves ya normalizadas: `sonua` es `Soñua`):

```python
SUFFIXES = ("records", "record", "recordings", "music", "discos")
MARKERS = ("records", "record", "recordings", "discos", "label")
# Placeholders for "no label": never reported.
EXCLUDED = ("white label", "no label", "not on label", "self released", "independent",
            "independent artist", "unknown", "official", "records", "music", "artist", "dj",
            "mp3 com")
# Single-word labels a tag may name on its own; any other needs a marker.
BARE = ("4ad", "dischord", "epitaph", "factory", "island", "motown", "sonua", "virgin", "warp")
# Longer label keys that are also everyday tags (2026-12-04 MusicBrainz tag audit).
ORDINARY = (
    "20th century", "21st century", "a and r", "a cappella", "b boy", "black magic",
    "disc jockey", "guitar player", "long island", "massive attack", "new york hardcore",
    "pink floyd", "sesame street", "sound design", "working class",
)
# Labels whose name takes the genre inside it.
CLAIMING = ("sub pop",)
```

- [ ] **Step 1: Write the failing tests** en `tests/merge/test_labels.py`:

```python
from __future__ import annotations

import pytest

from src.merge.labels import BARE, EXCLUDED, ORDINARY, LabelIndex
from src.merge.taxonomy import _tokens

LABELS = (
    ("Sub Pop", 20), ("Sub Pop Records", 361), ("Island", 1102), ("Island Records", 633),
    ("Island House Recordings", 25), ("Ninja Tune", 273), ("Dischord Records", 116),
    ("Indie Recordings", 300), ("Perfect", 191), ("American Recordings", 166),
    ("Happy Music", 256), ("Acoustic Music Records", 293), ("Universal Music", 900),
    ("Pink Floyd Records", 30), ("White Label", 56), ("No Label Records", 71), ("Soñua", 9),
    ("A&M Records", 900), ("---", 40),
)
INDEX = LabelIndex(LABELS, _tokens,
                   {("pop",), ("american",), ("happy",), ("acoustic",), ("house",)})


def found(tag):
    return [name for match in INDEX.match(_tokens(tag)) for name in match.names]


@pytest.mark.parametrize("tag,names", [
    ("sub pop", ["Sub Pop Records", "Sub Pop"]),
    ("Sub Pop Records", ["Sub Pop Records", "Sub Pop"]),
    ("early sub pop stuff", ["Sub Pop Records", "Sub Pop"]),
    ("island", ["Island", "Island Records"]),
    ("island records", ["Island", "Island Records"]),
    ("island label", ["Island", "Island Records"]),
    ("ninja tune", ["Ninja Tune"]),
    ("old ninja tune records", ["Ninja Tune"]),
    ("island house recordings", ["Island House Recordings"]),
    ("indie records", ["Indie Recordings"]),
    ("perfect records", ["Perfect"]),
    ("american recordings", ["American Recordings"]),
    ("happy records", ["Happy Music"]),
    ("acoustic music records", ["Acoustic Music Records"]),
    ("universal records", ["Universal Music"]),
    ("pink floyd records", ["Pink Floyd Records"]),
    ("soñua", ["Soñua"]), ("SONUA", ["Soñua"]),
    ("a&m", ["A&M Records"]), ("A and M Records", ["A&M Records"]),
    ("dischord records and sub pop", ["Dischord Records", "Sub Pop Records", "Sub Pop"]),
])
def test_a_tag_names_a_label(tag, names):
    assert found(tag) == names


@pytest.mark.parametrize("tag", [
    "island vibes", "tropical island", "perfect", "indie", "american", "happy", "happy music",
    "acoustic music", "universal music", "early ninja tune stuff", "pink floyd",
    "white label", "no label records", "records", "",
])
def test_a_word_that_does_not_name_a_label(tag):
    assert found(tag) == []


def test_only_a_reviewed_label_takes_the_genre():
    assert [match.takes_genre for match in INDEX.match(_tokens("sub pop ninja tune records"))] == [
        True, False]


def test_a_match_says_where_it_is():
    match, = INDEX.match(_tokens("old ninja tune records"))
    assert list(match.span) == [1, 2, 3]


@pytest.mark.parametrize("terms", [BARE, ORDINARY, EXCLUDED])
def test_the_lists_are_written_as_keys(terms):
    assert [" ".join(_tokens(term)) for term in terms] == list(terms)
    assert len(set(terms)) == len(terms)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest -q tests/merge/test_labels.py`
Expected: error de importación, `No module named 'src.merge.labels'`.

- [ ] **Step 3: Implement `src/merge/labels.py`** con las constantes y reglas de arriba. Un diccionario de formas construido una vez, como en `Taxonomy`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest -q tests/merge/test_labels.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/merge/labels.py tests/merge/test_labels.py
git commit -m "feat: match label names inside a tag"
```

---

### Task 2: sellos en el análisis del tag

**Files:**
- Modify: `src/merge/taxonomy.py` (`Taxonomy.__init__`, `_analyze`, `_countries`)
- Modify: `src/dataset/schema.py` (`GenreTagAnalysis`)
- Test: `tests/merge/test_taxonomy_labels.py`

**Interfaces:**
- Consumes: `LabelIndex`, `LabelMatch` (tarea 1).
- Produces: `Taxonomy(extra_genres=(), scenes=None, labels: Iterable[tuple[str, int]] = ())`; `GenreTagAnalysis.labels: list[str] = Field(default_factory=list)`, detrás de `origin_countries`.

**Reglas:**

- `reserved` para `LabelIndex`: claves de géneros (incluidos los del vocabulario), moods, rasgos, gentilicios, regiones y `NO_COUNTRY`, `AMBIGUOUS` y `NON_GENRES`. Las escenas no.
- Los sellos se buscan antes que los géneros. Un sello con `takes_genre` ocupa sus palabras antes de buscar géneros.
- Un sello **se queda sus palabras** si tiene `takes_genre` o si ningún género cabe entero dentro de su tramo. Las palabras que se queda no dan mood, rasgo ni país, y un `hardcore` entre ellas no infiere género. Las escenas se siguen leyendo de todo el tag.
- `labels`: los nombres de todas las coincidencias, sin repetir, en orden. Cuentan para `status` igual que escenas o países.

- [ ] **Step 1: Write the failing tests** en `tests/merge/test_taxonomy_labels.py`:

```python
from __future__ import annotations

import pytest

from src.dataset.schema import GenreTagAnalysis
from src.merge.taxonomy import Taxonomy

LABELS = (
    ("Sub Pop Records", 361), ("Sub Pop", 20), ("Classic Metal", 60), ("Motown", 530),
    ("Dark Entries", 120), ("French Kiss Records", 40), ("Capriccio", 930),
    ("American Recordings", 166), ("Hardcore Records", 30), ("Ninja Tune", 273),
)


@pytest.fixture(scope="module")
def taxonomy():
    return Taxonomy(["capriccio", "punk"], labels=LABELS)


def read(taxonomy, tag):
    analysis = taxonomy.analyze(tag)
    return [genre.name for genre in analysis.genres], analysis.labels


@pytest.mark.parametrize("tag,genres,labels", [
    ("sub pop grunge", ["grunge"], ["Sub Pop Records", "Sub Pop"]),
    ("sub pop", [], ["Sub Pop Records", "Sub Pop"]),
    ("classic metal", ["heavy metal"], ["Classic Metal"]),
    ("capriccio", ["capriccio"], []),
    ("capriccio records", ["capriccio"], ["Capriccio"]),
    ("hardcore records", [], ["Hardcore Records"]),
    ("hardcore", ["hardcore punk"], []),
    ("ninja tune records ninja tune records", [], ["Ninja Tune"]),
])
def test_genres_and_labels(taxonomy, tag, genres, labels):
    assert read(taxonomy, tag) == (genres, labels)


def test_motown_is_both_a_scene_and_a_label(taxonomy):
    analysis = taxonomy.analyze("motown")
    assert (analysis.scenes, analysis.labels) == (["motown"], ["Motown"])


def test_a_label_without_a_genre_keeps_its_words(taxonomy):
    dark = taxonomy.analyze("dark entries")
    french = taxonomy.analyze("french kiss")
    recordings = taxonomy.analyze("american recordings")
    assert (dark.moods, french.origin_countries, recordings.origin_countries) == ([], [], [])


def test_words_outside_the_label_still_count(taxonomy):
    analysis = taxonomy.analyze("dark french kiss records french punk")
    assert (analysis.moods, analysis.origin_countries, analysis.labels) == (
        ["dark"], ["France"], ["French Kiss Records"])


def test_a_bare_label_is_a_partial_analysis(taxonomy):
    assert taxonomy.analyze("ninja tune").status == "partial"


def test_without_labels_nothing_changes():
    analysis = Taxonomy().analyze("sub pop grunge")
    assert ([genre.name for genre in analysis.genres], analysis.labels) == (["pop", "grunge"], [])


def test_an_analysis_stored_without_labels_still_validates():
    stored = Taxonomy().analyze("grunge").model_dump()
    del stored["labels"]
    assert GenreTagAnalysis.model_validate(stored).labels == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest -q tests/merge/test_taxonomy_labels.py`
Expected: FAIL, `unexpected keyword argument 'labels'`; las dos últimas fallan por el atributo o la clave `labels` que no existe.

- [ ] **Step 3: Implement** el parámetro `labels`, el campo del esquema y las reglas de arriba.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest -q tests/merge`
Expected: PASS, incluidas las pruebas anteriores de `test_taxonomy.py` sin cambios.

- [ ] **Step 5: Commit**

```bash
git add src/merge/taxonomy.py src/dataset/schema.py tests/merge/test_taxonomy_labels.py
git commit -m "feat: report the labels a tag names"
```

---

### Task 3: tabla de sellos en el catálogo

**Files:**
- Modify: `src/catalog/build.py` (`SCHEMA`, `_load`)
- Test: `tests/catalog/test_build.py`

**Interfaces:**
- Produces: `MIN_LABEL_ARTISTS = 20`; `LABEL_ROWS: str`, un `SELECT` que devuelve `(name, artists)` sobre las tablas `artists` y `albums`; `_load_labels(db: sqlite3.Connection) -> None`; tabla `labels(name TEXT PRIMARY KEY, artists INTEGER)`.

`LABEL_ROWS`, con `MIN_LABEL_ARTISTS` interpolado:

```sql
WITH used AS (
  SELECT l.value AS name, count(*) AS artists, max(a.local_priority) AS local
  FROM artists a, json_each(a.profile_json, '$.labels') l GROUP BY l.value),
edition AS (
  SELECT DISTINCT l.value AS name
  FROM albums b JOIN artists a ON a.mbid = b.artist_mbid,
       json_each(b.profile_json, '$.editions') e, json_each(e.value, '$.labels') l
  WHERE a.local_priority > 0)
SELECT name, artists FROM used
WHERE artists >= {MIN_LABEL_ARTISTS} OR local > 0 OR name IN (SELECT name FROM edition)
UNION ALL
SELECT name, 0 FROM edition WHERE name NOT IN (SELECT name FROM used)
```

`artists` cuenta los artistas cuya faceta lleva el sello; es 0 para un sello visto solo en ediciones.

- [ ] **Step 1: Write the failing tests** en `tests/catalog/test_build.py`:

```python
def label_rows(artists, albums):
    db = sqlite3.connect(":memory:")
    db.executescript(catalog_build.SCHEMA)
    db.executemany("INSERT INTO artists(mbid, local_priority, profile_json) VALUES (?,?,?)",
                   [(mbid, local, json.dumps({"labels": labels}))
                    for mbid, local, labels in artists])
    db.executemany("INSERT INTO albums(rg_mbid, artist_mbid, profile_json) VALUES (?,?,?)",
                   [(rg, artist, json.dumps({"editions": [{"labels": labels}]}))
                    for rg, artist, labels in albums])
    catalog_build._load_labels(db)
    return dict(db.execute("SELECT name, artists FROM labels"))


def test_labels_table_keeps_widely_used_and_library_labels():
    artists = [(f"big{n}", 0, ["Big", "Almost"] if n < 19 else ["Big"]) for n in range(20)]
    artists += [("mine", 1, ["Mine"]), ("other", 0, ["Elsewhere", "Shared"])]
    albums = [("r1", "mine", ["Edition Only", "Shared"]), ("r2", "other", ["Foreign Edition"])]
    assert label_rows(artists, albums) == {"Big": 20, "Mine": 1, "Edition Only": 0, "Shared": 1}


def test_a_built_catalog_has_its_labels(db):
    # The only label of a library artist in the sample tables.
    assert db.execute("SELECT name, artists FROM labels").fetchall() == [("United Artists", 1)]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest -q tests/catalog/test_build.py -k labels`
Expected: FAIL, `has no attribute '_load_labels'` y `no such table: labels`.

- [ ] **Step 3: Implement** la tabla, `LABEL_ROWS` y `_load_labels`, llamada desde `_load` después de crear los índices. La inserción es `INSERT INTO labels` + `LABEL_ROWS`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest -q tests/catalog`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/catalog/build.py tests/catalog/test_build.py
git commit -m "feat: list the recognised labels in the catalog"
```

---

### Task 4: servicio, ensayo con datos reales y documentación

**Files:**
- Modify: `src/service/app.py` (`normalize_tag`)
- Modify: `README.md`
- Test: `tests/service/test_api.py`

**Interfaces:**
- Consumes: `Taxonomy(terms, labels=rows)` (tarea 2); tabla `labels` y `LABEL_ROWS` (tarea 3); `_has_table(db, table)` de `src/service/resolve.py`, que ya importa `batch.py`.

- [ ] **Step 1: Write the failing tests** en `tests/service/test_api.py`:

```python
def change_catalog(out, *statements):
    db = sqlite3.connect((out / "catalog.sqlite").resolve())
    with db:
        for statement in statements:
            db.execute(statement)
    db.close()


def test_tag_normalize_reports_the_labels(out, client):
    change_catalog(out, "INSERT OR REPLACE INTO labels VALUES ('Harbour Records', 30)")
    body = client.get("/v1/tags/normalize", params={"q": "harbour records grunge"}).json()
    assert body["labels"] == ["Harbour Records"]


def test_tag_normalize_works_on_a_catalog_without_labels(out, client):
    change_catalog(out, "DROP TABLE labels")
    response = client.get("/v1/tags/normalize", params={"q": "grunge"})
    assert (response.status_code, response.json()["labels"]) == (200, [])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest -q tests/service/test_api.py -k tag_normalize`
Expected: `test_tag_normalize_reports_the_labels` falla con `[] != ['Harbour Records']`; la del catálogo sin tabla pasa ya (fija el comportamiento que hay que conservar).

- [ ] **Step 3: Implement:** al construir la taxonomía de una versión, leer `SELECT name, artists FROM labels` si `_has_table(db, "labels")`, y `()` si no.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -q`
Expected: PASS, sin fallos.

- [ ] **Step 5: Ensayo en solo lectura con datos reales.** En un script del directorio temporal, no del repositorio: abrir `data/processed/catalog/catalog.sqlite` en `mode=ro`, construir `Taxonomy(vocabulario, labels=db.execute(catalog_build.LABEL_ROWS))` y analizar por lotes tres entradas: los 2.000 tags de artista de MusicBrainz más usados (`data/processed/snapshots/auto/2026-12-04/mb_artist/tags-*.parquet`), los géneros de artistas de la biblioteca (`local_library/*/genres-*.parquet` del mismo snapshot) y los tags de `data/processed/lastfm_staging.duckdb`, tabla `lastfm_artist_tags`, abierta con `read_only=True`.

Run: `nice -n 19 ionice -c3 .venv/bin/python <script>`
Expected: unos 23.848 sellos reconocidos; se imprimen el tiempo de la consulta y de construir la taxonomía y, por entrada, la proporción de parejas con sello sin marca (orientativo: 0,23 % en la biblioteca y 0,43 % en Last.fm) y la lista de tags que lo ganan. La lista se enseña al usuario antes de la tarea 5; `BARE` y `ORDINARY` solo cambian si lo pide.

- [ ] **Step 5b: La actualización automática no se dispara.**

Run:
```bash
.venv/bin/python -c "
import json; from pathlib import Path
from src.update.run import EXTRACTORS, fingerprint
made = json.loads(Path('data/processed/snapshots/auto/2026-12-04/fingerprints.json').read_text())
print([e.name for e in EXTRACTORS if e.name in made and made[e.name]['code'] != fingerprint(e.module)] or 'unchanged')"
```
Expected: `unchanged`. Si sale algún extractor, parar y decirlo: la siguiente ejecución mensual reconstruiría todo.

- [ ] **Step 6: README.** En el párrafo de normalización de tags, sustituir «No reconoce ciudades ni sellos.» por «No reconoce ciudades.» y la descripción de `labels` (qué sellos se reconocen, marcas, sellos de una palabra, `sub pop`, y que hace falta un catálogo construido con la tabla); añadir `labels` a la fila de `/v1/tags/normalize`.

- [ ] **Step 7: Commit**

```bash
git add src/service/app.py src/service/resolve.py tests/service/test_api.py README.md
git commit -m "feat: serve the labels a tag names"
```

---

### Task 5: reconstruir el catálogo servido (necesita permiso)

**Files:** Modify `README.md`. Escribe en `data/processed/catalog/`.

- [ ] **Step 1: Pedir permiso**, diciendo: se publica `catalog-2026-12-04-2.sqlite` (unos 8,5 GB, estimación); **se borra de forma permanente `catalog-2026-12-03-4.sqlite`** y quedan `2026-12-04` y `2026-12-03-5`; la etapa tardó 502 s en la última actualización y la tabla de sellos añade cerca de un minuto (estimación a partir de 12 s y 40 s medidos para las dos consultas sobre el catálogo servido). Sin permiso, el plan termina aquí.

- [ ] **Step 2: Comprobar el estado**

Run: `ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog|update)' | grep -v grep; df -h data; ls -l data/processed/catalog data/processed/snapshots/auto/2026-12-04/canonical`
Expected: ningún proceso, al menos 20 GB libres, los catálogos `2026-12-03-4`, `2026-12-03-5` y `2026-12-04` (servido) y el canonical presente. Si no coincide, parar y decirlo.

- [ ] **Step 3: Construir y publicar en local**

Run: `.venv/bin/python -m src.catalog.build --canonical data/processed/snapshots/auto/2026-12-04/canonical --out-dir data/processed/catalog`
Expected: `Deleted old catalog …catalog-2026-12-03-4.sqlite` y `Published …catalog-2026-12-04-2.sqlite`, con la comprobación de cobertura superada contra el catálogo servido.

- [ ] **Step 4: Probar el servicio**

Run: `systemctl --user restart crate-brain-api-test` y consultar `http://127.0.0.1:8765/v1/tags/normalize?q=` con:

| Tag | Expected |
|---|---|
| `sub pop grunge` | géneros `grunge`; sellos `Sub Pop Records`, `Sub Pop` |
| `soñua` | sellos incluye `Soñua` |
| `factory records` | sellos incluye `Factory` |
| `motown` | escena `motown`; sellos incluye `Motown` |
| `island` | sellos incluye `Island` |
| `indie` | sin sellos |
| `perfect` | sin sellos |
| `rap español años 90` | `hip hop`, `1990s`, `Spain` |

- [ ] **Step 5: README y commit.** Anotar el catálogo publicado, el recuento real de la tabla (`SELECT count(*) FROM labels`) y los catálogos que quedan.

```bash
git add README.md
git commit -m "docs: record the catalog with tag labels"
```
