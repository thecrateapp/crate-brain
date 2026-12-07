# crate-brain

Catálogo musical precalculado: dado un artista, devolver en milisegundos y sin GPU un
JSON con sus facetas culturales, históricas y acústicas. También sirve perfiles de álbum
y de los tracks de la biblioteca local. Aspira a cubrir todo lo que permitan las fuentes
abiertas disponibles, no solo esa biblioteca.

> **Estado (2026-12-04): primera actualización real completada; catálogo en servicio en
> local `2026-12-04-2`.** Hay extractores, fusión, catálogo SQLite y API local para
> artistas, álbumes, tracks de la biblioteca y tags. Los sellos salen de lanzamientos, y
> la memoria, la latencia (medida sobre `2026-12-03-5`) y la reconstrucción en menos de
> 12 h cumplen su objetivo. La precisión sigue sin medir y solo una definición de escena
> está revisada. La parte de `crate-brain` de la fase 2b (rutas por lotes, imagen,
> actualización y publicación) está implementada; **sin despliegue, sin temporizador
> instalado y sin la parte de Crate**. Ver «Primera actualización real». Diseño:
> [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](docs/superpowers/specs/2026-12-03-music-catalog-service-design.md);
> plan de la fase 2:
> [`docs/superpowers/plans/2026-12-03-catalog-phase-2.md`](docs/superpowers/plans/2026-12-03-catalog-phase-2.md).
>
> **Sellos destacados y facetas (2026-12-05):** implementados y con pruebas; 77 sellos
> validados como muestra inicial. **El catálogo servido no incluye nada de esto**: hace
> falta reconstruir, con permiso. Ver «Sellos destacados» y «Facetas». Diseño:
> [`docs/superpowers/specs/2026-12-05-facets-and-labels-design.md`](docs/superpowers/specs/2026-12-05-facets-and-labels-design.md).

El proyecto empezó como un pipeline de SFT/QLoRA para un modelo pequeño (Qwen 2.5 3B).
Un modelo que memoriza artistas tiende a inventar datos, es lento en CPU y hay que
reentrenarlo para actualizarlo, así que esa vía queda aparcada.

## Perfil de artista

Definido en [`src/dataset/schema.py`](src/dataset/schema.py). Lo desconocido es `null`
o `[]`.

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

`sonic_peers` son hasta 5 artistas cercanos por similitud coseno de vectores Bliss,
calculada sobre la biblioteca local. Los perfiles de álbum y de track (`AlbumProfile` y
`TrackProfile`) están en el mismo fichero.

## Arquitectura

```
volcados + Postgres local → Parquet por fuente → fusión por MBID → catalog.sqlite → API
```

`artist_mbid` es la clave canónica. Los modelos se usan, como mucho, fuera de línea
(por ejemplo, para clasificar tags), nunca para inventar facetas al responder.

## Fuentes

En `./data` (unos 202 GB con los derivados el 2026-12-04, según `du -sh --si`), fuera
del control de versiones. «En el catálogo» se refiere al publicado.

| Fichero | Tamaño aprox. | Situación |
|---|---:|---|
| `artist.tar.xz` (MusicBrainz) | 1,8 GB | en el catálogo |
| `release.tar.xz` | 23,6 GB | en el catálogo |
| `release-group.tar.xz` | 1,3 GB | en el catálogo |
| `label.tar.xz` | 0,2 GB | en el catálogo |
| `place.tar.xz` | 0,2 GB | sin extractor nuevo (solo importador antiguo) |
| `discogs_20261201_artists.xml.gz` | 0,5 GB | en el catálogo |
| `discogs_20261201_labels.xml.gz` | 0,1 GB | no se extrae: cada release ya trae nombre e ID del sello |
| `discogs_20261201_masters.xml.gz` | 0,6 GB | en el catálogo |
| `discogs_20261201_releases.xml.gz` | 11,4 GB | en el catálogo |
| `latest-all.json.bz2` (Wikidata) | 104 GB | en el catálogo |
| `lastfm_tags.db` + `lastfm_subset.zip` | 0,6 GB | fase 4 (solo importador antiguo) |
| `lastfm_similars.db` | 4,1 GB | sin usar |

La biblioteca local es una copia en PostgreSQL de la base de Crate: 1.141 artistas
(1.080 con MBID, 1.079 distintos), 11.806 álbumes y 146.121 tracks, de ellos 145.979
con `bliss_vector` de 20 dimensiones y 119.160 con huella acústica. Los tracks no
tienen `artist_mbid`: se llega al artista por álbum o por nombre.

## Cobertura posible

Medida el 2026-12-03 sobre 3.054.843 artistas de MusicBrainz, con tags sin normalizar:

| Fuentes | Artistas con géneros o tags |
|---|---:|
| Tags de artista | 274.886 |
| + `release-group` | 621.667 |
| + estilos de Discogs `masters` | 757.475 |

## Estructura

```
src/etl/            extractores por fuente, snapshots y agregación acústica
src/merge/          taxonomía, sellos destacados y escenas, evidencia por MBID, reglas de
                    faceta y tablas canónicas
src/catalog/        construcción, validación y publicación de catalog.sqlite
src/service/        resolución de nombres, consultas de álbumes y tracks, facetas,
                    navegación por sello y escena y API local
src/eval/           cobertura, resolución, latencia, precisión e informes de escenas y
                    sellos
src/common/         utilidades compartidas
src/update/         descarga verificada de volcados y actualización reanudable
src/publish/        envío del catálogo al servidor y activación allí
deploy/             compose de ejemplo, temporizador mensual e instrucciones
src/dataset/        contrato Pydantic y generación de ChatML (vía aparcada)
src/distillation/   piloto con Gemini (preparado, sin lanzar)
tests/              pruebas con volcados sintéticos
eval/               conjunto de referencia verificado a mano
docs/superpowers/   diseños y planes
data/               volcados
data/processed/     snapshots, catálogo, DuckDB antiguos y volcado de Postgres
docker-compose.yml  Postgres local con pgvector
```

## Puesta en marcha

Requiere Python 3.14 (la versión usada hasta ahora), Docker y la utilidad `xz`.

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
docker compose up -d
```

El fichero `data/processed/crate-prod.dump` se monta en el contenedor. Para restaurarlo
en una base vacía:

```sh
docker exec crate-brain-postgres pg_restore --jobs=4 --no-owner --no-privileges \
  --exit-on-error -U crate_local -d crate /tmp/crate-prod.dump
```

Postgres escucha solo en `127.0.0.1:55439`. Las credenciales de `docker-compose.yml`
son exclusivamente de desarrollo local. Los scripts que leen Postgres aceptan `--dsn`;
algunos leen además `CRATE_DATABASE_URL`.

Las pruebas no necesitan los volcados ni Postgres:

```sh
.venv/bin/pytest -q
```

## Construir y servir el catálogo

Desde la raíz. Cada extractor escribe Parquet en el directorio del snapshot, se puede
interrumpir y reanuda desde su manifiesto. La excepción es `extract_local_library`, que
no reanuda: cada ejecución escribe en un subdirectorio de `local_library/` y solo al
terminar sustituye el manifiesto y borra las partes anteriores; si falla, la extracción
previa queda intacta (un proceso matado deja su subdirectorio sin citar, que se puede
borrar). Con otras importaciones activas, antepón `nice -n 19 ionice -c3`.

```sh
S=data/processed/snapshots/AAAA-MM-DD
.venv/bin/python -m src.etl.extract_mb_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_release_groups --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_releases --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_labels --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_masters --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_releases --snapshot-dir $S
.venv/bin/python -m src.etl.extract_wikidata --snapshot-dir $S        # ~1 h, usa todos los núcleos
.venv/bin/python -m src.etl.extract_local_library --snapshot-dir $S   # necesita Postgres
.venv/bin/python -m src.merge.build_canonical --snapshot-dir $S
# OJO: publica en data/processed/catalog/ y BORRA versiones antiguas. Ensaya antes
# (ver «Ensayo antes de publicar»).
.venv/bin/python -m src.catalog.build --canonical $S/canonical
.venv/bin/python -m src.service.app                                    # 127.0.0.1:8077
```

El catálogo se publica en `data/processed/catalog/`; `catalog.sqlite` apunta a la
última versión válida y la API la recoge sin reiniciar. Un candidato que no supere la
comprobación de integridad de SQLite, los recuentos o los casos de control no se publica
ni borra nada. Tampoco se construye si una faceta no vacía de un artista, un álbum o un
track no tiene fuente.

Opciones de `src.catalog.build`, además de `--canonical` (obligatoria):

| Opción | Por defecto | Efecto |
|---|---|---|
| `--out-dir` | `data/processed/catalog` | directorio donde se publica y, después, se poda |
| `--min-artists` | 3000000 | con menos artistas cargados no se publica |
| `--min-albums` | 4000000 | con menos álbumes cargados no se publica ni se borra nada; `0` permite publicar a propósito un canónico sin álbumes |
| `--keep-previous` | 2 | versiones anteriores que se conservan al publicar; las demás **se borran**. No admite negativos |
| `--baseline` | el servido en `--out-dir` | catálogo con el que se compara la cobertura |
| `--no-baseline` | | publica sin comparar |
| `--allow-drop` | | faceta (`tabla.faceta`, p. ej. `artists.scene`) a la que se permite caer; repetible |

No se publica, ni se borra nada, si una faceta que el catálogo de referencia daba a 1.000
entidades o más cae más de un 2 %. La cobertura de cada catálogo queda en `meta`
(`coverage`); la de uno anterior a esta comprobación se mide leyendo sus tablas, lo que
alarga la primera construcción. En un ensayo con `--out-dir` vacío no hay referencia.

### Ensayo antes de publicar

Construir con `--out-dir` apuntando a un directorio nuevo y vacío publica allí y no borra
nada fuera de él: `data/processed/catalog/` queda como estaba. El canónico solo se lee.
Comprueba antes el espacio libre (la versión del 2026-12-04 ocupa 8,45 GB) y borra
después a mano el directorio del ensayo, con permiso del usuario si está bajo `data/`.

Primera terminal (construye el ensayo y lo sirve):

```sh
S=data/processed/snapshots/AAAA-MM-DD      # con canonical/ ya construido
R=data/processed/rehearsal-AAAA-MM-DD      # nuevo y vacío
.venv/bin/python -m src.catalog.build --canonical $S/canonical --out-dir $R
.venv/bin/python -m src.service.app --catalog $R/catalog.sqlite --port 8078 \
  --miss-log $R/misses.jsonl
```

Segunda terminal, donde `$R` no está definida (necesita Postgres):

```sh
.venv/bin/python -m src.eval.run_eval --url http://127.0.0.1:8078 \
  --catalog data/processed/rehearsal-AAAA-MM-DD/catalog.sqlite
```

Detén la API del ensayo (Ctrl+C en la primera terminal) antes de publicar o de reutilizar
el puerto 8078: si sigue en marcha, la siguiente instancia no puede abrir el puerto y las
consultas seguirían yendo al catálogo del ensayo.

Si el ensayo vale, publica **una sola vez** con la orden sin `--out-dir`. Repetir la
construcción sobre el mismo canónico cuenta como una versión nueva (sufijo `-N`) y vuelve
a podar: con el valor por defecto, tres publicaciones seguidas dejan solo versiones de
ese canónico (salvo las de fecha posterior). Para no perder versiones anteriores, sube
`--keep-previous`.

### Evaluar

La evaluación pide también cosas que el catálogo no tiene. Para que esos fallos no entren
en el registro real de consultas sin cubrir, sirve el catálogo que vayas a medir en una
instancia aparte con su propio `--miss-log`:

```sh
.venv/bin/python -m src.service.app --port 8078 \
  --miss-log data/processed/service/eval-misses.jsonl
.venv/bin/python -m src.eval.run_eval --url http://127.0.0.1:8078      # en otra terminal
```

### Tablas y publicación

Además de `artists`, `names`, `names_fts`, `vocabulary` y `meta`, el catálogo tiene:

| Tabla | Columnas | Índices |
|---|---|---|
| `albums` | `rg_mbid` (clave), `artist_mbid`, `title_norm`, `first_date`, `official`, `profile_json`, `facets_json` | `rg_mbid`; `artist_mbid` + orden por fecha; `title_norm` + `artist_mbid` + orden por fecha |
| `tracks` | `entity_id` (clave), `recording_mbid`, `artist_key`, `title_norm`, `profile_json`, `facets_json` | `entity_id`; `recording_mbid` |
| `featured_labels` | `slug` (clave), `name`, alias, MBID, IDs de Discogs, `tag_match`, `takes_genre`, discos por rol y artistas | `slug` |
| `album_labels` | `rg_mbid` + `slug` (clave), `artist_mbid`, `label_mbid`, `role`, `confidence`, fuentes, primer año, ediciones de ese año con el sello y totales, países | `slug` + `role` + `rg_mbid`; `artist_mbid` |
| `release_years` | `release_mbid` (clave), `rg_mbid`, `year`, `first_year`: ediciones oficiales fechadas | `release_mbid` |
| `scenes` | `slug` (clave), `name`, `first_year`, `last_year` (solo las revisadas), `artists` | `slug` |
| `scene_artists` | `slug` + `mbid` (clave) | `slug` + `mbid` |

`artists` gana además la columna `principal_decades`. Los catálogos construidos con este
código ya no tienen la tabla `labels` de sellos para tags.

Un directorio canónico sin `albums.parquet` o `tracks.parquet` (anterior a la fase 2) se
carga con la tabla vacía; sin álbumes, la orden solo lo publica con `--min-albums 0`. Si
su `manifest.json` declara álbumes, tracks, relaciones disco–sello o años de edición, el
número cargado tiene que coincidir: un fichero ausente o recortado no se publica. Un
canónico anterior a los sellos destacados deja vacías esas tablas.

**Publicar borra sin vuelta atrás las versiones antiguas:** quedan la recién publicada y,
por defecto (`--keep-previous`), las dos anteriores, ordenadas por fecha del catálogo y
sufijo numérico (`-10` es posterior a `-2`). La que estaba en servicio (a la que apuntaba
`catalog.sqlite`) nunca se borra en esa publicación: si no está entre las conservadas, por
ejemplo tras volver a una versión antigua o al publicar una fecha anterior, se conserva
además de ellas. Solo se
borran ficheros `catalog-AAAA-MM-DD[-N].sqlite`; los de un snapshot cuyo directorio no
se llame como una fecha se acumulan.

Un snapshot cuyo `mb_artist` se extrajo sin la columna `begin_area_iso` ya no se puede
fundir (`build_canonical` falla al leerlo) y el extractor lo da por completo: hay que
extraer `mb_artist` en un directorio de snapshot nuevo.

Del mismo modo, un `mb_release_group` extraído antes de que guardara `title` y la tabla
`links` (masters de Discogs) se da por completo y no los gana: también hay que extraerlo
en un directorio de snapshot nuevo.

Un `discogs_release` extraído antes de que guardara la columna `unofficial` (los
releases marcados `Unofficial Release`) detiene la fusión con un error que pide volver a
extraerlo en un directorio de snapshot nuevo; contarlo tal cual metería sellos pirata.
Un snapshot sin `discogs_release` se sigue fundiendo.

Un `local_library` completo pero extraído antes de que guardara la tabla `tracks`
también detiene `build_canonical`, antes de escribir nada: hay que volver a extraerlo en
un directorio de snapshot nuevo. Un snapshot sin `local_library` se sigue fundiendo: sin
tracks ni ningún otro dato de la biblioteca.

### Snapshots en disco

`auto/2026-12-04` es el de la primera actualización. Estado de `phase2b` comprobado el
2026-12-04; el de los demás, en sus manifiestos el 2026-12-03 (`check-local`, el
2026-12-04). Bajo `data/processed/snapshots/`:

| Directorio | Contenido | Con el código actual |
|---|---|---|
| `auto/2026-12-04` | **el actual**: todas las fuentes y `canonical/`, de la primera actualización (7,8 GB) | origen de los catálogos `2026-12-04` y `2026-12-04-2` (el publicado) |
| `2026-12-03` | fuentes de la fase 1 y su `canonical/`; origen del catálogo `2026-12-03-4`, ya borrado | no se funde: `mb_artist` sin `begin_area_iso`, `mb_release_group` sin `title` ni `links` y `local_library` sin `tracks` |
| `phase2/2026-12-03` | primera extracción de la fase 2 | no se funde: `discogs_release` sin la columna `unofficial` |
| `phase2b/2026-12-03` | como el anterior, con `discogs_release` reextraído y `local_library` extraído el 2026-12-04; origen de `2026-12-03-5` | no se funde: `local_library` sin `entity_uid` |
| `check-local` | solo un `local_library` antiguo, sin la tabla `tracks` | no se funde: falta la tabla `tracks` |

`phase2` y `phase2b` comparten por enlace duro las fuentes que no cambiaron. En
`phase2b` (unos 8,4 GB con `canonical/`, de los que `canonical/` son unos 2,3 GB): 3.054.843 artistas, 4.673.291 `release-group`, 5.967.375 releases (5.415.003
oficiales, 59.265.820 pistas) y 357.542 sellos de MusicBrainz, y 19.658.112 releases de
Discogs (608.362 marcados `Unofficial Release`). Los extractores de `mb_label`,
`mb_artist`, `mb_release_group`, `mb_release` y `discogs_release` tardaron en secuencia
39,6 min, con memoria máxima de 1,2 GB y sin registros erróneos; la repetición de
`discogs_release`, 1.503 s y 224 MB. Los 1,2 GB se midieron con `os.wait4` sobre cada
proceso extractor, que en los de MusicBrainz incluye a su hijo `xz`: es la memoria
residente máxima del mayor de los dos, no la suma. El log de cada extractor solo mide el
proceso de Python (598 MB como máximo, en `mb_release`). El nombre del directorio
(`2026-12-03`) es la versión con la que se publica (con sufijo `-N` si ya existe).

### API

| Ruta | Devuelve |
|---|---|
| `GET /v1/artists/{mbid}` | perfil y procedencia |
| `GET /v1/artists?q=nombre` | `found`, `ambiguous` con candidatos, o 404 |
| `GET /v1/albums/{rg_mbid}` | perfil de álbum y procedencia |
| `GET /v1/artists/{mbid}/albums?limit=100&offset=0` | álbumes del artista por primera fecha |
| `GET /v1/albums?artist={mbid}&q=título` | `found`, `ambiguous` con candidatos, o 404 |
| `GET /v1/tracks/{recording_mbid o entity_id}` | perfil de un track de la biblioteca |
| `GET /v1/tags/normalize?q=80s%20spanish%20rap` | descompone el tag en `genres`, `eras`, `origin_countries`, `labels`, `scenes`, `moods` y `sonic_traits` |
| `GET /v1/labels?q=` | sellos destacados con nombre o alias que contiene `q`, con discos por rol y artistas |
| `GET /v1/labels/{slug}` | un sello, con sus MBID e IDs de Discogs |
| `GET /v1/labels/{slug}/albums?role=original&limit=100&offset=0` | sus álbumes por primera fecha; `role` es `original` (por defecto), `reissue` o `undated`, repetible; `min_confidence` (`low` por defecto, `medium`, `high`) filtra por la confianza de la relación |
| `GET /v1/labels/{slug}/artists?limit=100&offset=0` | artistas con algún disco `original`, primero el que más tiene, cada uno con la mejor confianza de esos discos; con `min_confidence` solo cuentan los que la alcanzan |
| `GET /v1/scenes?q=` y `GET /v1/scenes/{slug}` | escenas, con sus años (solo las revisadas) y artistas |
| `GET /v1/scenes/{slug}/albums?limit=100&offset=0` | álbumes de sus artistas publicados dentro de los años de la escena; ninguno si no tiene años |
| `GET /v1/scenes/{slug}/artists?limit=100&offset=0` | sus artistas, primero los más prolíficos, con cuántos álbumes tienen dentro de los años |
| `POST /v1/artists/batch` | hasta 200 artistas por `id` y `name`; cada resultado indica `name_match` |
| `POST /v1/albums/batch` | hasta 200 álbumes por `id` (`release-group`), `title` y `artist`, y opcionalmente `release_mbid` (tu copia); indica `title_match` y `artist_match` |
| `GET /v1/health` | versión, recuentos (artistas, álbumes, tracks) y fuentes ausentes |

La API escucha en `127.0.0.1` salvo que se indique `--host`; no tiene autenticación, así
que fuera de esta máquina solo debe ser accesible en una red privada. La imagen
(`docker build -t crate-brain:dev .`, con la base fijada por digest) lleva el código y las
dependencias de `requirements-service.txt`, sin datos: arranca en `0.0.0.0:8077` como
usuario sin privilegios, lee `/catalog/catalog.sqlite` y anota las consultas sin
respuesta en `/state/misses.jsonl`.

**CI e imagen.** `.github/workflows/tests.yml` ejecuta `pytest -q` (sin volcados, sin
Postgres y sin secretos) en cada PR y en cada push a `main`. `build-image.yml` construye
la imagen para `linux/amd64` y `linux/arm64` y la publica en
`ghcr.io/<owner>/crate-brain` con una única etiqueta, el SHA completo del commit, y
escribe el digest de la lista en el resumen del trabajo para fijarlo en Crate.
**Fusionar en `main` publica la imagen** y necesita permiso expreso (ver `AGENTS.md`).
Ninguno de los dos workflows se ha ejecutado todavía y no hay imagen publicada; el build
`arm64` solo corre en el runner nativo de GitHub, no se ha probado en local.

#### Métricas

El servicio expone métricas de Prometheus en un puerto aparte del de la API, apagado por
defecto:

```sh
.venv/bin/python -m src.service.app --metrics-port 9108 \
  --status-file /ruta/a/status/status.json
```

- `--metrics-port` (0 = apagado) y `--metrics-host` (por defecto `127.0.0.1`). Como la
  API, no tiene autenticación: en una red privada.
- `--status-file` es el `status/status.json` del activador; sin él no hay métricas de
  activación.
- La imagen lo abre en el puerto 9200 (`--metrics-host 0.0.0.0 --metrics-port 9200
  --status-file /catalog/status/status.json`). No lo publiques: alcánzalo solo desde la
  red interna de métricas.

Los nombres, tipos y valores de etiqueta son un contrato que lee Crate
(`METRIC_NAMES` en `src/service/metrics.py`; todos empiezan por `crate_brain_`):

| Métrica | Qué cuenta |
|---|---|
| `http_requests_total` (`route`, `method`, `status_class`) y `http_request_duration_seconds` (`route`) | peticiones; `route` es la plantilla de FastAPI (`/v1/artists/{artist_id}`) o `other`, nunca la ruta pedida |
| `batch_items` (`kind`) | tamaño de las peticiones por lotes (cubetas 1–200) |
| `lookups_total` (`kind`, `outcome`) | consultas encontradas y no encontradas |
| `batch_mismatches_total` (`kind`, `field`) | elementos de un lote cuyo nombre o título no coincide con el catálogo |
| `catalog_available`, `catalog_info` (`version`), `catalog_version_timestamp_seconds`, `catalog_loaded_timestamp_seconds`, `catalog_entities` (`kind`) | versión servida, su fecha (00:00 UTC; sin ella, si la versión no es una fecha), la modificación del fichero y los recuentos de `meta` |
| `activation_state` (`state`) y `activation_timestamp_seconds` | último resultado del activador (`active`, `rejected`, `rolled_back`) |
| `miss_log_bytes` y `miss_log_write_errors_total` | tamaño del registro de fallos y escrituras fallidas |

El catálogo se lee de `meta` al recoger, con caché por fichero (inodo, mtime y tamaño),
así que una versión nueva se refleja sin reiniciar. Si no se puede leer, `catalog_available`
vale 0 y la exposición sigue funcionando. Las métricas nunca cambian una respuesta: un
fallo al anotarlas se ignora.

En la normalización de tags, `origin_countries` sale de `src/merge/demonyms.py`:
gentilicios en inglés y español, adjetivos y nombres de regiones (`vasco`, `catalan`,
`andaluz`, `sicilian`) y siglas (`uk`, `usa`, `EE.UU.`), con el país escrito como en
`origin.country`. Un género que lleva el gentilicio (`french house`) conserva su nombre
y da además el país. No dan país las regiones de varios países (`latin`, `african`,
`scandinavian`), `americana`, un adjetivo que nombra el idioma (`rap en español`,
`spanish vocals`, `german audiobooks`) ni `andalusian classical` y `jungle dutch`, que no vienen de donde
dice su nombre. Las décadas valen también en español (`años 90`, `de los ochenta`). Una
escena revisada añade los países de sus lugares y las décadas que tocan sus años (`rock
radical vasco`, 1980–1990, da Spain, `1980s` y `1990s`); una década escrita en el tag
tiene preferencia. Todo describe el tag y no cambia ningún artista. No reconoce ciudades.

`labels` son los sellos destacados que nombra el tag (ver «Sellos destacados»): el nombre
de la faceta y sus alias (`sub pop` → `sub pop`, `sub pop records`). Ningún otro sello se
reconoce. Cada entrada dice cómo vale en un tag (`src/merge/labels.py`):

- `anywhere`: cualquiera de sus grafías, con o sin marca (`records`, `record`,
  `recordings`, `discos` o `label`), en cualquier parte del tag;
- `marked`, para nombres que también son palabras corrientes: el tag entero igual a una
  grafía, o una grafía con marca. Si el nombre es una sola palabra, la marca solo vale al
  principio del tag (`sun records` sí, `blue sun records` no).

Una entrada con `takes_genre` se queda con el género de su nombre (`sub pop grunge` →
`grunge`, sin `pop`). El tag entero de un sello `marked` basta, así que tags que quizá
no hablen del sello (`sarah`, `sun`, `chess`) dan sello. La entrada `munster` es
`anywhere` y se compara sin diéresis: `münster` la nombra también dentro de un tag más
largo. Un catálogo anterior a los sellos destacados responde `labels: []`.

Las rutas por lotes reciben `{"items": [...]}` y devuelven `{"catalog_version",
"results"}` en el orden pedido, con `status` (`found` o `not_found`), `profile`, `meta` y
las coincidencias, que son `null` si no se encontró. Un nombre coincide si, normalizado,
es un nombre o alias del artista. Lo no encontrado va al registro de consultas.

Todas las consultas de artistas, álbumes y tracks responden con `status`, `profile`,
`meta` y `alternatives`:

- En un álbum, `meta` lleva `id`, `catalog_version`, `first_date` (la del
  `release-group`; su década solo vale si hay faceta `decade`), `official` (`null` si el
  catálogo se construyó sin releases) y `facets`. En un track, `id` (su `entity_id`),
  `catalog_version` y `facets`.
- La lista de álbumes de un artista añade `total`, `limit` (1 a 500), `offset` y
  `albums`, cada uno con su `profile` y su `meta`; arriba, `profile` es `null` y `meta`
  identifica al artista. El orden es por primera fecha: una fecha parcial cuenta como el
  final de su periodo y los álbumes sin fecha van al final. Un artista conocido sin
  álbumes da una lista vacía; uno desconocido, 404.
- La búsqueda por título exige artista y título (hasta 200 caracteres cada uno) y
  compara el título normalizado entero, sin búsqueda aproximada. Solo un candidato único
  es `found`; con varios (un álbum y un sencillo homónimos, por ejemplo) devuelve
  `ambiguous` con hasta 10, cada uno con `id`, `album`, `artist`, `primary_type`,
  `secondary_types`, `first_date` y `official`.
- Un catálogo publicado antes de que hubiera álbumes y tracks se sigue sirviendo:
  `health` cuenta 0, las consultas dan 404 y las listas salen vacías.

Las consultas sin respuesta se anotan en `data/processed/service/misses.jsonl` (`kind`:
`id`, `name`, `album_id`, `album_title` —con `artist`—, `artist_albums`, `track`, `label`
o `scene`). Si no se puede escribir, la respuesta sigue siendo 404 y la API deja un aviso
en su registro.

El registro tiene tope: al superar `--miss-log-max-bytes` (64 MiB por defecto; 0 = sin
tope) pasa a `misses.jsonl.1`, sustituyendo la copia anterior, y empieza uno nuevo. Solo
se conserva esa copia, así que quien lo analice debe leer ambos ficheros. Si la rotación
falla, la respuesta no cambia: se avisa y cuenta en `miss_log_write_errors_total`.

`src.eval.run_eval` mide además la latencia de álbumes (por ID, por título y la lista del
artista) y de tracks, cuántos artistas y álbumes tienen sellos (`label_coverage`) y
cuántos recording MBID de la biblioteca resuelve la API (`local_recording_resolution`,
que lee `library_tracks` de Postgres).

Medido el 2026-12-03 con datos sintéticos (2.000.000 de álbumes y 137.000 tracks, en
tmpfs; no con los volcados): construcción en 57 s, memoria máxima 696 MB (607 MB con
500.000 álbumes), catálogo de 3,5 GB. En serie y en proceso, p95 de 3,4 ms por ID,
título o track, 14 ms para una página de 100 álbumes de un artista con 60.000 y 41 ms
para una de 500. Las medidas con los datos reales están en «Resultados».

`src.merge.build_canonical.changed_artists(anterior, nuevo)` compara dos directorios
canónicos (`canonical/`) y devuelve los artistas añadidos, cambiados y eliminados.

### Facetas

Con un catálogo construido con este código, `meta` de artistas, álbumes y tracks lleva
`facet_values`: una lista de valores con `dimension` (`origin`, `era`, `scene`, `label` o
`version`), `slug`, `name`, `confidence`, `sources` y, en los sellos, `role` y
`label_mbid`. Se derivan al responder (`src/merge/facet_values.py`); sin evidencia no hay
valor.

| | Artista | Álbum | Track |
|---|---|---|---|
| `origin` | ciudad y país | los del artista | los del artista |
| `era` | décadas principales: las que reúnen al menos el 15 % de sus álbumes de estudio y EP, como máximo 4 | la de su primera publicación | la de su álbum |
| `scene` | las del perfil | las del artista con años revisados, si el álbum cae dentro | las de su álbum |
| `label` | los de sus discos `original`, primero el de más discos | los propios, con rol; nunca los del artista | los de su álbum |
| `version` | | tipo del `release-group` (`studio`, `live`, `compilation`, `ep`…) y, con `release_mbid`, la edición de tu copia | las de su álbum y las marcas del título (`live`, `remix`, `demo`, `acoustic`), con confianza baja |

La edición de tu copia (`original edition` o `later edition`) solo se pide por el lote de
álbumes, compara su año con el primero del grupo y tiene confianza media; un
`release_mbid` desconocido, de otro grupo o sin fecha no añade nada.

### Sellos destacados

Solo estos sellos dan faceta, relaciones disco–sello, navegación y sellos en los tags.
El registro es `src/merge/featured_labels.toml`: por entrada, `facet`, `mbids` de
MusicBrainz, `discogs_ids` (además de los enlazados desde ellos), `aliases`, `tag_match`,
`takes_genre` y `reviewed`. Solo las entradas con `reviewed = true` tienen efecto. Hoy
hay 77, validadas el 2026-12-05 como muestra inicial. El campo `labels` de los perfiles no
cambia: sigue saliendo de todos los lanzamientos.

Para cada `release-group` y sello se miran **todas** las ediciones oficiales de
MusicBrainz y las de Discogs del master enlazado (`src/merge/memberships.py`):

- `original`: el sello está en alguna edición del primer año (MusicBrainz o Discogs).
  Confianza alta si está en la mayoría de las ediciones de MusicBrainz de ese año, media
  si en minoría y baja si solo lo dice Discogs. Las licencias del primer año cuentan.
- `reissue`: solo en ediciones posteriores.
- `undated`: sin fechas suficientes.

Para revisar la lista:

1. Genera el informe sobre un snapshot con su `canonical/` (solo lectura). Nombra
   artistas de la biblioteca: escríbelo fuera del repositorio y no lo versiones.

   ```sh
   .venv/bin/python -m src.eval.label_report \
     --snapshot-dir data/processed/snapshots/auto/2026-12-04 \
     --out /ruta/fuera/del/repo/label-report.md      # --overwrite para regenerarlo
   ```

2. Ajusta el registro y marca `reviewed`.
3. Reconstruye a mano (fusión y catálogo), con permiso. **El actualizador no detecta
   cambios del registro ni del código de fusión**: sin reconstruir, un sello nuevo no
   tiene efecto hasta la siguiente ejecución con volcados nuevos.

**Con el temporizador mensual activo, eso ocurre sin pedir permiso:** la primera
ejecución que reconstruya con este código publica los sellos revisados, `facet_values` y
los sellos en los tags (en local y, si el envío está configurado, en el servidor), esté o
no medida la exactitud. Hoy no hay ningún temporizador instalado.

Para medir la exactitud, sobre un canónico construido con este código:

```sh
.venv/bin/python -m src.eval.accuracy_sample sample \
  --snapshot-dir data/processed/snapshots/<snapshot> --out-dir /ruta/fuera/del/repo/muestra
# rellena la columna correct de labels.csv y titles.csv con yes o no
.venv/bin/python -m src.eval.accuracy_sample score /ruta/fuera/del/repo/muestra/labels.csv
```

Escribe 200 relaciones disco–sello y 200 marcas de título de la biblioteca
(`--size`, `--seed`) y no sobrescribe una muestra. Objetivo: 95 % en las relaciones.

Medido el 2026-12-05 sobre `auto/2026-12-04` con el registro actual (solo lectura,
prioridad baja): el informe tardó 18 s con 1,8 GB de memoria máxima; las 77 entradas
tienen discos y ningún MBID falta en el volcado. De los discos de la biblioteca con rol
`original` en algún sello (relaciones disco–sello, un disco puede contar en varios),
1.276 tienen confianza alta, 317 media y 136 baja. Varios sellos fuera del registro se
llaman como uno de dentro y tienen muchas ediciones en MusicBrainz (`Rough Trade` 957,
`Domino` 553, `Nuclear Blast Records` 297, `Trax` 164, `Def Jam Recordings` 117,
`Revelation` 115, `Victory` 105, `Chess` 69): sin revisar si son divisiones que añadir u
homónimos.

### Escenas

Una escena es un lugar, una época y un sonido (Madchester, el punk del East Bay); las
subculturas y las ideologías no cuentan. El diccionario está en `src/merge/scenes.toml`:
por escena, `name`, `aliases`, `places` (país y ciudad opcional, escritos como los publica
el catálogo), `genres` (nombres de la taxonomía), `first_year`, `last_year` opcional y
`reviewed`. Un género puede ser el propio nombre de la escena. Solo las entradas con
`reviewed = true` tienen efecto:

- Sus nombres y alias dan la escena en tags y P135, salvo los que ya son un género, un
  mood o un rasgo: esos siguen siéndolo y la escena solo sale de la regla. Los nueve
  nombres que la taxonomía ya reconocía (`SCENES` en `taxonomy.py`) se siguen
  reconociendo sin revisión.
- La regla (fuente `scene_rule`, confianza media; baja con `name_match`) solo da escenas
  a grupos: país igual (y ciudad, si el lugar la tiene), algún género de la escena,
  alguna década activa que solape sus años y un debut (formación o primer lanzamiento
  que cuenta para la época) no posterior a `last_year`. Las personas y los demás tipos
  solo reciben escenas por tag o P135.
- Como máximo 5 escenas, primero las de tag o P135.

El borrador actual tiene 105 escenas y una revisada, el rock radical vasco. En el
catálogo publicado hay escena en 844 artistas (23 de la biblioteca): la revisada en 36 (8
de la biblioteca) y, el resto, por tags y P135. Para revisar el borrador contra un catálogo publicado y un snapshot con `mb_artist` y `mb_release_group` completos (solo
lectura; de `mb_release` toma el estado oficial y nunca lee `discogs_release`):

```sh
.venv/bin/python -m src.eval.scene_report --catalog data/processed/catalog/catalog.sqlite \
  --snapshot-dir data/processed/snapshots/phase2b/2026-12-03 \
  --out data/processed/reports/scenes-draft-5.md     # --overwrite para regenerarlo
```

El informe a revisar es `data/processed/reports/scenes-draft-5.md`, generado el
2026-12-04 con el catálogo `2026-12-03-5` y `phase2b/2026-12-03`. Sumando las 105
definiciones, la regla alcanzaría 2.228 coincidencias de grupo, 73 de ellas de grupos de
la biblioteca; un grupo que cumple varias definiciones cuenta varias veces, así que no
son grupos distintos. Los anteriores (`scenes-draft.md` a `scenes-draft-4.md`) quedan
superados; los dos primeros todavía dicen que una definición descartada se borra: no lo
hagas.

El informe da por definición, revisada o no, cuántos grupos cumplen la regla, cuántos
son de la biblioteca, cuántos quedan fuera por debutar tarde y cuántos artistas no son
grupos. Muestra los 10 grupos con más `release-group` y una muestra del resto, con el
género que coincide y el año de debut, y avisa de lugares o géneros que el catálogo no
publica y de nombres que hoy son un género. Con un catálogo sin álbumes avisa además de
que puede ser anterior a las reglas de la fase 2. Para aprobar una escena, pon
`reviewed = true` en su entrada; se aplica en la siguiente fusión. Para descartarla,
**déjala con `reviewed = false`**, que no tiene ningún efecto, y no borres la entrada:
una prueba exige entre 100 y 150 definiciones y hay 105.

### Álbumes

`build_canonical` escribe también `canonical/albums.parquet` (`rg_mbid, artist_mbid,
title_norm, first_date, official, profile_json, facets_json, content_hash`), un
`AlbumProfile` por `release-group` (`src/merge/albums.py`):

- El artista es el primer crédito. No dan álbum los grupos cuyo primer crédito es un
  artista comodín (`Various Artists`, `[unknown]`…), ni los que no tienen título o un
  primer crédito presente en `mb_artist`.
- `genres` sale solo de los tags del propio grupo, con la regla de umbral de los
  artistas (no se heredan del artista); `raw_genres`, hasta 20 tags con votos positivos.
- `editions`: releases oficiales por fecha, como máximo 20. Una fecha parcial cuenta
  como el final de su periodo: `1971` va después de todas las ediciones fechadas de 1971
  y antes de 1972, y `1971-08` después de los días de agosto; sin fecha, al final. La
  fecha se muestra tal como se publicó. Entre ediciones con la misma fecha de orden van
  primero las que tienen lista de pistas, después las que tienen sello, después las del
  número de pistas y el conjunto de sellos más repetidos entre ellas; el MBID solo hace
  el orden determinista. Cada edición lleva sus sellos sin `[no label]` ni
  `Not On Label`, el código de país de MusicBrainz y el master de Discogs del grupo,
  solo si enlaza exactamente uno.
- `track_count` es el de la primera edición; una edición sin lista de pistas da `null`.
- Confianza: alta con géneros y release oficial, media con uno de los dos, baja sin
  ninguno.
- `facets_json` da fuente y confianza de `genres`, `decade` (primera fecha del grupo;
  baja sin release oficial), `labels` (los de la primera edición; media), `editions`,
  `track_count` (alta) y `discogs_master_id`. Si las ediciones empatadas con la primera
  siguen sin ponerse de acuerdo (entre las que tienen pistas, o entre las que tienen
  sello), `track_count` baja a media y `labels` a baja.

Sobre `phase2b/2026-12-03` (solo álbumes, DuckDB a 2 GB y 8 hilos, 2026-12-03): entre
403 y 571 s y memoria máxima entre 1,88 y 2,34 GB en tres ejecuciones. 4.368.882
álbumes de 4.673.291 grupos: se omiten 304.409, de ellos 301.563 por `Various Artists`
o `[unknown]` y el resto por otros artistas comodín. Con géneros, 1.512.722; confianza
alta 1.420.644, media 2.679.227 y baja 269.011; sin release oficial, 361.089. Por
empates sin acuerdo, 75.289 `track_count` bajan a media y 47.348 `labels` a baja
(108.120 álbumes en total). Parquet de 1,5 GB. La construcción real del 2026-12-04 dio
los mismos totales de álbumes (4.368.882) y de álbumes con géneros (1.512.722).

### Tracks de la biblioteca

`extract_local_library` guarda también la tabla `tracks`: una fila por grabación, huella
o ID local (la consulta `TRACKS_SQL` de `build_music_entity_profiles.py`), leída por
lotes. Cada track apunta al artista de la biblioteca con su nombre de artista (el del
álbum si lo hay): el nombre exacto o, si no, el único que coincide sin mayúsculas ni
espacios exteriores. Su release MBID es el propio y, si no tiene, el de su álbum. El
snapshot anota si el enlace al artista fue sin el nombre exacto y cuál de los dos
releases es. `build_canonical` escribe `canonical/tracks.parquet`
(`entity_id, recording_mbid, artist_key, title_norm, profile_json, facets_json`) con un
`TrackProfile` por track (`src/merge/tracks.py`); los que no tienen título o artista se
omiten.

- `artist_key` es la identidad local del artista: MBID o `local:<entity_uid>`.
  `artist_mbid` es ese MBID, o `null` con `local:<entity_uid>`. Los dos son `null` sin
  artista en la biblioteca o si su MBID es el de un artista comodín (el nombre se
  conserva). Un track sin recording MBID ni huella se identifica como
  `local-track:<entity_uid>`. Los dos `entity_uid` salen de la base de la biblioteca;
  un `local_library` extraído sin ellos detiene la fusión.
- `release_group_mbid` sale solo de `mb_release` por ese release MBID; nunca del título
  ni del `release-group` que guarda la biblioteca.
- `genres` lee el género del track (o de su álbum), partido por `, ; /`, con la
  taxonomía del catálogo; `raw_genres` conserva el texto original.
- `moods` sigue la regla del audio local de los artistas: puntuación de 0,5 o más,
  `acoustic` y `electronic` no son moods, máximo 4, primero los más fuertes.
- Confianza: alta con recording MBID y artist MBID, media solo con recording MBID, baja
  sin él. Una unión por nombre la deja siempre en baja: la del artista de la biblioteca
  con MusicBrainz, o la del track con el artista de la biblioteca sin mayúsculas ni
  espacios exteriores (el nombre exacto no cuenta como unión por nombre).
- `facets_json` da fuente y confianza de cada faceta no vacía: `genres`
  (`local_library`, media), `audio` y `audio.moods` (`local_audio`, alta), `artist_mbid`
  (`local_library`, alta; con alguna de esas uniones por nombre, `name_match` y baja) y
  `release_group_mbid` (`musicbrainz_release` más `track_release_id`, alta, o
  `album_release_id`, media). El resto de facetas no depende del artista.

`build_music_entity_profiles.py` no cambia su salida.

Medido el 2026-12-03 en un snapshot temporal con los demás orígenes de
`phase2b/2026-12-03`: extracción de `local_library` en 35 s, memoria máxima 700 MB,
136.681 tracks y 365 MB en disco (casi todo, huellas; una segunda extracción sobre la
primera la sustituye sin restos). El paso de tracks (DuckDB a 2 GB y 8 hilos) tardó
26 s, memoria máxima 938 MB: 136.662 perfiles (19 sin título o artista), 47.802 con
recording MBID, 118.414 con release MBID y 118.185 con `release_group_mbid` (32.450 por
el release del álbum), 133.585 con artist MBID (3.722 con `name_match`: 1.986 unidos por
nombre a MusicBrainz y 1.736 a la biblioteca; 1.806 son `local:<id>` y 1.271 no tienen
identidad: 1.117 sin artista en la biblioteca y 154 de comodines), 64.770 con géneros,
128.550 con moods; confianza alta 44.105, media 1.733 y baja 90.824. Parquet de 33 MB.

En la construcción real del 2026-12-04, `extract_local_library` sobre `phase2b` leyó
136.682 registros sin errores en 44 s (memoria máxima 704 MB; 136.681 tracks) y el
canónico tiene 136.662 perfiles de track, 64.770 con géneros. El resto del desglose
anterior no se ha vuelto a contar.

## Actualizar con volcados nuevos

```sh
.venv/bin/python -m src.update.run --check          # solo informa: no descarga nada
.venv/bin/python -m src.update.run                  # actualiza
.venv/bin/python -m src.update.run --resume AAAA-MM-DD   # continúa la ejecución fallida
```

La orden busca el volcado verificable más reciente de MusicBrainz, Discogs y Wikidata,
lo descarga a `data/downloads/` (reanudable) y, **con la suma correcta, sustituye y borra
para siempre el anterior**. Después extrae en `data/processed/snapshots/auto/<fecha>/`
(las fuentes sin cambios se enlazan), exporta la biblioteca del Postgres local (si no
responde, reutiliza la anterior), funde, construye y publica el catálogo con el límite de
cobertura, y conserva **solo los dos snapshots automáticos completados más recientes**
(los restos de ejecuciones fallidas se borran al completar una posterior); los hechos a
mano no se tocan. Si no hay volcados ni extractores nuevos, no construye nada. Si algo
falla, se detiene, no reintenta y el catálogo servido no cambia.

Con `CRATE_BRAIN_PUSH_TARGET` (un destino de `rsync`, fuera del repositorio) la última
etapa envía el catálogo al servidor y espera a que quede en servicio; sin la variable, la
publicación es solo local. A mano: `.venv/bin/python -m src.publish.push --catalog
data/processed/catalog/catalog.sqlite`. Una ejecución completada, también con
`--no-publish`, queda anotada en `data/processed/update/last.json`: las siguientes no
construyen ni envían nada hasta que cambie un volcado o un extractor, así que el catálogo
`2026-12-04` solo llegará a un servidor con ese envío a mano. El catálogo llega a `incoming/` y su suma después;
en el servidor, `src.publish.activate` lo verifica, cambia el enlace, comprueba que la API
informa de la versión nueva y, si no, vuelve a la anterior. Allí **quedan la versión nueva
y la anterior; las demás se borran**.

El despliegue en el servidor, la clave limitada y el temporizador mensual están en
[`deploy/README.md`](deploy/README.md). Nada de eso está instalado ni desplegado.

El estado y el registro de cada etapa quedan en `data/processed/update/<fecha>/`. Wikidata
solo se actualiza si hay un volcado fechado cubierto por su fichero de sumas. La primera
ejecución calcula la suma de los volcados que ya están en `data/` para no bajarlos de
nuevo si coinciden. `--no-publish` omite el envío al servidor.

La primera actualización real está en «Resultados». Comprobado antes, el 2026-12-04, sin
actualizar de verdad:

- `--check` contra los orígenes encontró MusicBrainz `20261202-001001`, Discogs
  `20261201` y Wikidata `20261130`, los tres con suma. Como máximo habría que descargar
  144,2 GB, con 188,7 GB libres; los ficheros que ya están se comprueban antes por su
  suma (ese tiempo no está medido).
- Con los dos contenedores en local y catálogos sintéticos: sin catálogo la API
  responde 503; dos envíos quedaron en servicio en 21 y 31 s; un fichero roto se deshizo
  a los 60 s, sin dejar de servir la versión anterior.
- Rutas por lotes sobre el catálogo publicado, 100 peticiones de 200 elementos: p95 de
  72 ms en artistas y 92 ms en álbumes (objetivo, menos de 500 ms).
- Una extracción de la biblioteca en un directorio temporal: 136.662 tracks y ningún
  identificador local numérico.

## Pipeline anterior

Los scripts siguientes preceden al catálogo, que no lee sus salidas. Están sustituidos,
y se conservan sin borrar:

| Script antiguo | Sustituido por |
|---|---|
| `parse_musicbrainz.py` | `extract_mb_artists` |
| `parse_musicbrainz_releases.py` | `extract_mb_releases` |
| `parse_musicbrainz_reference.py` | `extract_mb_labels`; los lugares no tienen sustituto |
| `parse_discogs.py` | `extract_discogs_artists`, `extract_discogs_masters` y `extract_discogs_releases`; el volcado de sellos no tiene sustituto |
| `parse_wikidata.py` | `extract_wikidata` |
| `build_master_kb.py` | `build_canonical` |

`enrich_lastfm.py` sigue siendo el único importador de Last.fm hasta la fase 4.
`build_music_entity_profiles.py` y `aggregate_audio_features.py` conservan su salida,
y los extractores nuevos reutilizan parte de su código.
[`src/etl/README.md`](src/etl/README.md) resume los extractores actuales y los antiguos.

Un fichero DuckDB en escritura queda bloqueado para otros procesos: comprueba antes las
importaciones activas. Los extractores nuevos se lanzan como módulo (`src.etl.…`) y los
antiguos por ruta (`src/etl/…`), así que el filtro cubre las dos formas:

```sh
ps -eo pid,etime,args | grep -E 'src[./](etl|merge|catalog)' | grep -v grep
```

Todos se ejecutan desde la raíz con `.venv/bin/python`.

| Orden | Script | Salida |
|---|---|---|
| 1 | `src/etl/aggregate_audio_features.py` | `artist_audio_profiles` en `music_kb.duckdb` |
| 2 | `src/etl/parse_musicbrainz.py` (sustituido) | artistas, tags y enlaces |
| 3 | `src/etl/parse_musicbrainz_reference.py` (sustituido) | sellos y lugares |
| 4 | `src/etl/parse_musicbrainz_releases.py` (sustituido) | releases, créditos y sellos |
| 5 | `src/etl/parse_discogs.py [--include-releases]` (sustituido) | `discogs_staging.duckdb` |
| 6 | `src/etl/enrich_lastfm.py` | `lastfm_staging.duckdb` |
| 7 | `src/etl/parse_wikidata.py data/latest-all.json.bz2` (sustituido) | `wikidata_staging.duckdb` |
| 8 | `src/merge/build_master_kb.py` (sustituido) | Parquet y ChatML de artistas |
| 9 | `src/merge/build_music_entity_profiles.py` | JSONL de álbumes, tracks y tags |
| 10 | `src/dataset/build_entity_sft_dataset.py` | ChatML de entidades |

El piloto se explica en
[`src/distillation/README.md`](src/distillation/README.md). La salida ChatML de los
pasos 8 y 10 pertenece a la vía aparcada.

## Limitaciones del catálogo

- **Sellos destacados y facetas:** el catálogo servido (`2026-12-04-2`) es anterior: no
  da `facet_values`, sus rutas de sellos y escenas salen vacías o con 404 y sus tags no
  reconocen sellos. El 2026-12-05 se reconstruyó en local solo como ensayo, sin publicar,
  con los volcados del 2026-12-04: fusión en 985 s (pico de 2,8 GB), catálogo en 382 s
  (pico de 986 MB, 8,97 GB) y `release_years.parquet` de 348 MB. En serie contra la API
  del ensayo, en tres pasadas, p95 de 1,4–1,8 ms en artista por ID, álbum y track, y de
  1,5 ms en artista por nombre (una pasada). Las páginas de álbumes de los diez sellos
  mayores no son consultas por ID o nombre, así que quedan fuera del objetivo de 50 ms, y
  lo superan: p95 de 67 a 74 ms con 500 álbumes, y de 67 ms con 100 en la primera pasada
  (24–25 ms en las siguientes).
- Exactitud de las relaciones disco–sello y de las marcas de título, medida el 2026-12-06
  sobre el ensayo del 2026-12-05 con 200 filas de cada tipo (`src.eval.accuracy_sample`).
  La puntuó un modelo (Opus) contra MusicBrainz y Discogs, no una persona: 194 de 199
  relaciones juzgadas (97,5 %; una quedó sin veredicto) y 200 de 200 marcas. De los cinco
  errores, dos vienen de fechas mal puestas, dos de sellos que solo están en reediciones
  marcados `original` y uno de una edición exclusiva de una tienda tomada por el sello;
  los cinco y la fila sin veredicto eran de confianza media o baja. No mide los sellos que el catálogo no relaciona, y comparte
  fuentes con la construcción. Está pendiente que la revise una persona.
- Los recopilatorios de `Various Artists`, importantes en algunos sellos, quedan fuera:
  el catálogo no los tiene como álbum. Un disco compartido cuenta solo para el artista del
  álbum, el primero acreditado.
- Un `original` puede venir de una licencia del primer año o solo de Discogs (confianza
  media o baja). Las rutas de un sello no filtran salvo que se pida `min_confidence`.
  Exigir confianza alta no vale tal cual: en `creation` solo 1 de los 232 tracks
  `original` de la biblioteca la tiene.
- El año de la primera publicación es el de la edición fechada más antigua: una fecha
  errónea y temprana convierte originales en reediciones.
- `labels` sale de los lanzamientos: `release-group` con release oficial en MusicBrainz y
  masters de Discogs. Un
  sello de Discogs sin enlace en `mb_label` se identifica por su nombre sin el sufijo
  ` (n)`, así que dos sellos homónimos de Discogs cuentan como uno; si lo enlazan varios
  sellos de MusicBrainz, toma el que usa el propio artista en MusicBrainz. Wikidata (P264, con
  confianza baja) solo queda para artistas sin sellos por lanzamientos, y en él se
  mezclan sellos con grupos discográficos. Un snapshot sin `mb_release`, `mb_label` ni
  `discogs_release` se sigue fundiendo: sin sellos por lanzamientos y con todos los
  `release-group` contando para las décadas. Entre los sellos por lanzamientos siguen
  apareciendo sindicadoras de radio y licenciatarios (Westwood One, Hispavox, Traffic) y
  piratas que Discogs no marque como `Unofficial Release`.
- Un artista cuyo enlace de Discogs comparte otro MBID no recibe nada de Discogs (Aphex
  Twin).
- `language` solo existe donde Wikidata anota idiomas de una persona; las bandas casi
  nunca lo tienen. Lleva siempre confianza baja: no son necesariamente los cantados.
- `scene` sale casi solo de los tags: de los movimientos de Wikidata solo cuentan los
  que la taxonomía reconoce como escena, y su lista de escenas es muy corta. Las reglas
  de lugar, época y sonido solo se aplican a las definiciones revisadas de
  `src/merge/scenes.toml`: hoy una, `rock radical vasco`, que en `2026-12-04` reciben 36
  artistas (8 de la biblioteca). Comparan por década y por año de debut, así que
  un grupo que debutó a tiempo y siguió activo después la recibe aunque su obra
  conocida sea posterior. En el catálogo `2026-12-03-5`, el borrador completo daría
  2.192 coincidencias de grupo (65 de la biblioteca), sumadas por definición.
- Los géneros de Wikidata exigen que la etiqueta entera sea un término conocido, así que
  se pierden variantes compuestas (`traditional folk music`, `French hip-hop`).
- `sonic_peers`, `rhythm` y el mood de audio solo existen para artistas de la
  biblioteca con 3 tracks o más y MBID sin colisión. Los artistas comodín se quitan de
  `sonic_peers` al fusionar, sin reponer el hueco.
- La ciudad sale de `begin-area`, que el volcado no tipa: se descartan las áreas con
  código de país, pero puede quedar una región.
- Un solista o compositor fallecido sin lanzamientos en vida registrados queda sin
  décadas activas.
- La búsqueda parcial solo considera las primeras 50 coincidencias por popularidad
  (número de `release-group`).
- La búsqueda de álbumes por título admite 200 caracteres como máximo y compara el título
  entero: 386 `release-group` de `phase2b` tienen títulos más largos, y a sus álbumes solo
  se llega por ID o por la lista del artista.
- La precisión no está medida: `eval/gold_artists.jsonl`, regenerado el 2026-12-04 sobre
  la fase 2, tiene 100 candidatos sin verificar (20 por estrato: `popular`, `long_tail`,
  `homonym`, `person` y `local`) con los valores esperados en blanco.
- En álbumes, la «primera edición» (su `track_count` y sus sellos) es la oficial con la
  fecha más temprana, contando una fecha parcial como el final de su periodo; si la
  original solo tiene el año, una reedición fechada de ese año va antes que ella. Entre
  ediciones del mismo día decide la mayoría, no cuál es la original: `Red` de Taylor
  Swift toma 22 pistas porque abundan las ediciones de lujo de ese día, y con mayorías
  empatadas manda el MBID. En esos casos la confianza de la faceta baja, pero el valor
  puede seguir siendo el de una edición especial.
- La década de un álbum no tiene límite superior: una primera fecha futura errónea se
  publica. Su confianza es alta si el grupo tiene algún release oficial, aunque esa
  primera fecha venga de otro que no lo es.
- Una copia de un track sin recording MBID no se une con otra que comparta su huella pero
  sí lo tenga: quedan dos entradas.
- No se ha ejecutado ninguna actualización en la que haya que descargar a la vez
  volcados nuevos de las tres fuentes; ver «Primera actualización real».
- Los países históricos se publican con el nombre largo de la norma ISO (por ejemplo,
  `USSR, Union of Soviet Socialist Republics`).

## Limitaciones del pipeline anterior

- **El cruce con Discogs de `parse_discogs.py` va en la dirección equivocada.** Busca
  URLs de MusicBrainz, presentes en 2.641 de 10,3 millones de artistas de Discogs. El
  catálogo nuevo cruza desde MusicBrainz. `--artist-mbids-file` encontrará muy pocos.
- `parse_musicbrainz.py` solo guarda artistas con tags, géneros, área o fecha de inicio.
- Las cargas con `executemany` son muy lentas: 288 frente a 46.903 filas/s en bloque,
  en una prueba de 20.000 filas.
- `parse_musicbrainz_releases.py` no guarda pistas ni recordings.
- `build_master_kb.py` solo usa la biblioteca local: `labels` sale vacío, y `language`,
  `city` y `peak_era` siempre `null`. Lee por defecto `audio_profiles_pilot.duckdb`.
- Calcula las décadas con `formed` y `ended`; sin `ended` llegan hasta hoy, y en
  solistas esas fechas pueden ser de nacimiento.
- Su clasificación de géneros busca subcadenas (`rap` también coincide con `trap`) y es
  distinta de la de `genre_normalizer.py`.
- El vocabulario de tags contiene ruido, como cadenas puramente numéricas.
- El dataset de entidades pide en la respuesta datos acústicos e IDs internos que no se
  pueden deducir del nombre. No debe usarse para entrenar tal cual.
- Los scripts antiguos no tienen pruebas.

## Primera actualización real (2026-12-04)

`src.update.run --no-publish`, de 12:33 a 15:25, sin etapas fallidas ni reanudaciones.
Descargó MusicBrainz `20261202-001001` (27,4 GB), que sustituyó a los cuatro volcados
anteriores. Discogs `20261201` y Wikidata `20261130` coincidieron por suma con los que ya
estaban en `data/` y no se descargaron. No se envió nada a ningún servidor.

| Etapas | Tiempo | Memoria máxima |
|---|---:|---:|
| descubrir y descargar MusicBrainz | 2.886 s | no medida |
| comprobar la suma de Discogs y Wikidata | 111 s | no medida |
| `mb_label`, `mb_artist`, `mb_release_group` y `mb_release` | 902 s | 1.194 MB |
| `discogs_artist`, `discogs_master` y `discogs_release` | 1.730 s | 227 MB |
| `wikidata` | 3.175 s | 485 MB |
| biblioteca local | 35 s | 705 MB |
| fusión (`canonical`) | 962 s | 2.591 MB |
| catálogo: construir, comprobar cobertura y publicar en local | 502 s | 678 MB |
| **total** | **10.304 s (2 h 52 min)** | 7.307 s (2 h 2 min) sin descargas ni sumas |

**Estimación**, no medida: si además hubiera que descargar Discogs (12,6 GB) y Wikidata
(104,2 GB), al ritmo observado con MusicBrainz (unos 9,5 MB/s) serían unas 3,4 h más,
unas 6 h en total. La velocidad de esos dos orígenes no está medida.

El catálogo `2026-12-04` ocupa 8,46 GB, no tiene fuentes ausentes y contiene 3.058.622
artistas (+3.753 sobre `2026-12-03-5`), 4.377.009 álbumes (+8.127) y 136.662 tracks. Pasó
el límite de cobertura. La única faceta que baja es `release_group_mbid` en tracks
(118.185 → 118.176); no se ha investigado la causa.

| Artistas con la faceta | `2026-12-04` | `2026-12-03-5` |
|---|---:|---:|
| país | 1.523.421 | 1.521.395 |
| época | 1.043.968 | 1.042.513 |
| sellos | 1.022.940 | 1.022.028 |
| género | 932.468 | 931.731 |
| ciudad | 439.428 | 438.936 |
| idioma | 148.405 | 148.401 |
| época pico | 112.190 | 112.036 |
| rasgos sonoros | 34.679 | 34.666 |
| mood | 2.870 | 2.862 |
| ritmo | 1.126 | 1.126 |
| similares Bliss | 1.125 | 1.125 |
| escena | 844 | 807 |

De los álbumes, 1.513.496 tienen géneros y 2.612.533 sellos; de los tracks, 64.770 tienen
géneros. `rock radical vasco`, la única definición revisada, se publica en 36 artistas, 8
de la biblioteca. La biblioteca ocupa 1.140 entradas: 1.128 con género, 1.088 con sellos
y 23 con escena. Los 25 artistas sin MBID y los 14.261 tracks `local-track:` usan ya
`entity_uid`.

Comprobado sobre el catálogo publicado con la API en proceso: `/v1/health` informa
`2026-12-04`, un lote de 200 artistas de la biblioteca se encuentra entero y con el
nombre coincidente, y un track local responde. La latencia no se ha vuelto a medir.

### Reconstrucción con la tabla de sellos

El 2026-12-04, de 19:02 a 19:13 (unos 11 min), `src.catalog.build` volvió a construir y
publicar el canónico de `auto/2026-12-04` con el código que calcula `labels`: catálogo
`2026-12-04-2`, 8,47 GB. Mismos artistas, álbumes y tracks que `2026-12-04` y la misma
cobertura por faceta, más 23.848 sellos. La publicación borró `2026-12-03-4`. Memoria
máxima no medida. Reiniciada la API local, ocho tags de ejemplo dieron lo esperado.

## Resultados (2026-12-04, fase 2)

Aceptación sobre `2026-12-03-5`, construido desde `phase2b/2026-12-03` sin fuentes
ausentes: 3.054.869 artistas (3.054.843 de MusicBrainz y 26 que aporta la biblioteca),
4.368.882 álbumes y 136.662 tracks. Ocupa 8,45 GB.

La evaluación con la API se hizo primero sobre el catálogo del ensayo, construido desde
el mismo canónico, y se repitió sobre el publicado. Las cifras de esta sección son las
del publicado, salvo que se indique otra cosa.

| Objetivo | Estado | Resultado |
|---|---|---|
| 700.000 artistas o más con género canónico | cumplido | 931.731 |
| 100 % de los MBID locales resueltos | cumplido | 1.079 de 1.079 |
| p95 por identificador o nombre menor de 50 ms, en artistas, álbumes y tracks | cumplido | tabla siguiente |
| Facetas no vacías con fuente | cumplido | el constructor rechaza lo contrario |
| `labels` sale de lanzamientos | cumplido | 1.022.028 artistas con sellos: 1.017.829 por lanzamientos y 4.199 solo de Wikidata (confianza baja); 2.608.130 álbumes con sellos |
| Memoria de cada proceso ETL menor de 4 GB | cumplido | máximo observado 2.677 MB (fusión); extracción, 1,2 GB (ver «Snapshots en disco») |
| Reconstrucción desde los volcados menor de 12 h | cumplido | 2 h 52 min con la descarga de MusicBrainz, ver «Primera actualización real» |
| Precisión | **sin medir** | el conjunto de referencia está sin verificar |

Sin objetivo fijado: los 47.802 recording MBID de la biblioteca se resuelven (47.802 de
47.802) y The Rolling Stones tiene ahora época pico `1960s` (antes `1990s`) y
sellos Decca Records, London Records, Rolling Stones Records, ABKCO y Virgin.

### Latencia

En la misma máquina y en serie, sobre una muestra al azar de 2.000 peticiones por tipo
(1.438 en la búsqueda parcial):

| Consulta | p50 (ms) | p95 (ms) |
|---|---:|---:|
| artista por MBID | 0,74 | 1,04 |
| artista por nombre | 0,88 | 1,26 |
| artista, búsqueda parcial | 1,14 | 2,63 |
| álbum por `release-group` | 0,77 | 1,01 |
| álbum por artista y título | 0,90 | 1,19 |
| álbumes de un artista (página por defecto, 100) | 1,12 | 2,67 |
| track | 0,85 | 1,18 |

En el ensayo, evaluado justo después de construirlo, los p95 fueron algo mayores (entre
1,9 y 13 ms). Aparte, también en el ensayo, una página de 500 álbumes de la discografía
más larga (5.829 álbumes), 20 peticiones: p50 42,3 ms y máximo 72,3 ms. Esa lista puede
pasar de 50 ms.

### Construcción

| Paso (2026-12-04) | Tiempo | Memoria máxima |
|---|---:|---:|
| `extract_local_library` (136.682 registros, 0 errores) | 44 s | 704 MB |
| `build_canonical` | 1.004 s | 2.677 MB |
| ensayo de `src.catalog.build` (8,45 GB) | 403 s | 604 MB |
| publicación (8,45 GB) | 416 s | 669 MB |

### Cobertura

| Faceta | Artistas (`2026-12-03-5`) | Fase 1 (`2026-12-03-4`) |
|---|---:|---:|
| país | 1.521.395 | 1.517.945 |
| época | 1.042.513 | 1.084.732 |
| sellos | 1.022.028 | 52.635 |
| género | 931.731 | 754.849 |
| ciudad | 438.936 | 440.110 |
| idioma | 148.401 | 148.401 |
| época pico | 112.036 | 117.010 |
| rasgos sonoros | 34.666 | 34.667 |
| mood | 2.862 | 2.863 |
| ritmo | 1.126 | 1.127 |
| similares Bliss | 1.125 | 1.126 |
| escena | 807 | 5.375 |

De los álbumes, 1.512.722 tienen géneros y 2.608.130 sellos; de los tracks, 64.770 tienen
géneros. La escena sale solo de tags y P135 con los nombres que la taxonomía ya
reconocía; ninguna definición del diccionario está revisada.

La biblioteca ocupa 1.140 entradas: 1.128 con género, 1.126 con audio local, 1.087 con
sellos y 15 con escena. Sin género quedan 12. De los artistas sin MBID, 36 se unieron por
nombre a su ficha de MusicBrainz (marcados `name_match`) y 25 tienen identificador local
(numérico en ese catálogo; desde la siguiente construcción, `local:<entity_uid>`).

### Problemas observados y estado en disco

- La fusión usa 8 hilos de DuckDB, un límite de memoria de 2 GB y construye cada lista
  por particiones de artistas. Con 2 GB y los 22 hilos de la máquina, la agregación de
  sellos llegó a 4,4 GB de memoria residente o se quedó sin memoria.
- Mood y rasgos exigen el 5 % de los votos de tags; es estricto y está sin calibrar.
- Las uniones por nombre pueden equivocarse de homónimo y están sin verificar.
- Un artista repetido en la biblioteca con dos grafías queda en dos entradas.
- En `data/processed/catalog/` quedan tres versiones: `2026-12-03-5` (8,45 GB),
  `2026-12-04` (8,46 GB) y `2026-12-04-2` (8,47 GB), a la que apunta `catalog.sqlite`.
  Las publicaciones del 2026-12-04 borraron `2026-12-03`, `2026-12-03-2`,
  `2026-12-03-3` y `2026-12-03-4`.
- El ensayo (`data/processed/rehearsal`) se borró el 2026-12-04.
- Quedaban 161 GB libres (`df -h`) tras la primera actualización y 153 GB tras publicar
  `2026-12-04-2`. Cada versión nueva
  ocupa unos 8,5 GB, se conservan al menos tres, y cada snapshot automático unos 7,8 GB
  (se conservan dos).

## Otros procesos y datos

- No quedan importaciones del pipeline anterior en marcha. La de Discogs terminó el
  2026-12-03 (10.327.729 artistas y 2.448.631 sellos). La de releases de MusicBrainz
  se detuvo ese día con checkpoint en la línea 1.980.000. El catálogo no usa sus bases;
  `extract_mb_releases` ha leído después el volcado entero.
- Generados antes del catálogo: datasets ChatML y perfiles de álbum y track.
- El piloto de Gemini no ha enviado ninguna petición.

## Hoja de ruta

0. Control de versiones y pruebas. Hecha.
1. Escritura en bloque, cruce correcto con Discogs, catálogo y API de artistas y tags.
   Hecha y publicada; la precisión sigue sin medir.
2. Releases, sellos, escenas, álbumes y tracks. Construida y publicada el 2026-12-04;
   falta revisar el diccionario de escenas, y la precisión sigue sin medir.
   - 2b. Integración con Crate y actualización automática (sección 15 del diseño). La
     entrega de `crate-brain` está implementada y la primera actualización real, hecha;
     faltan la parte de Crate, la exportación de la biblioteca, el despliegue y activar
     el temporizador.
3. Taxonomía de tags con un modelo frontera.
4. Ampliación de Last.fm y artistas que solo están en Discogs (Wikidata, ya hecho).
5. AcousticBrainz, popularidad y similares por escuchas.
6. Decidir, con datos de uso, si hace falta un respaldo con modelo.

## Datos y licencias

Las condiciones de uso de las fuentes todavía no se han revisado para distribuir un
catálogo derivado. No publiques `data/` ni sus derivados.
