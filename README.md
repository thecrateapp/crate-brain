# crate-brain

Catálogo musical precalculado: dado un artista, devolver en milisegundos y sin GPU un
JSON con sus facetas culturales, históricas y acústicas. Aspira a cubrir todo lo que
permitan las fuentes abiertas disponibles, no solo una biblioteca local.

> **Estado: fase 1 implementada; fase 2 en curso.** Hay extractores, fusión, catálogo
> SQLite y API local para artistas, álbumes, tracks de la biblioteca y tags. El catálogo
> publicado aún no tiene álbumes ni tracks: falta reconstruirlo. El diseño está en
> [`docs/superpowers/specs/2026-12-03-music-catalog-service-design.md`](docs/superpowers/specs/2026-12-03-music-catalog-service-design.md).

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
calculada sobre la biblioteca local.

## Arquitectura

```
volcados + Postgres local → Parquet por fuente → fusión por MBID → catalog.sqlite → API
```

`artist_mbid` es la clave canónica. Los modelos se usan, como mucho, fuera de línea
(por ejemplo, para clasificar tags), nunca para inventar facetas al responder.

## Fuentes

En `./data` (unos 144 GB con los derivados), fuera del control de versiones.

| Fichero | Tamaño aprox. | Situación |
|---|---:|---|
| `artist.tar.xz` (MusicBrainz) | 1,8 GB | en el catálogo |
| `release.tar.xz` | 23,6 GB | fase 2 (el importador antiguo quedó a medias) |
| `release-group.tar.xz` | 1,3 GB | en el catálogo |
| `label.tar.xz`, `place.tar.xz` | 0,2 GB c/u | fase 2 |
| `discogs_20261201_artists.xml.gz` | 0,5 GB | en el catálogo |
| `discogs_20261201_labels.xml.gz` | 0,1 GB | fase 2 |
| `discogs_20261201_masters.xml.gz` | 0,6 GB | en el catálogo |
| `discogs_20261201_releases.xml.gz` | 11,4 GB | fase 2 |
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
src/merge/          taxonomía, evidencia por MBID, reglas de faceta y tablas canónicas
src/catalog/        construcción, validación y publicación de catalog.sqlite
src/service/        resolución de nombres, consultas de álbumes y tracks y API local
src/eval/           cobertura, resolución, latencia, precisión e informe de escenas
src/common/         utilidades compartidas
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
.venv/bin/python -m src.catalog.build --canonical $S/canonical
.venv/bin/python -m src.service.app                                    # 127.0.0.1:8077
.venv/bin/python -m src.eval.run_eval                                  # con la API levantada
```

El catálogo se publica en `data/processed/catalog/`; `catalog.sqlite` apunta a la
última versión válida y la API la recoge sin reiniciar. Un candidato que no supere la
comprobación de integridad de SQLite, los recuentos o los casos de control no se publica.
Tampoco se construye si una faceta no vacía de un artista, un álbum o un track no tiene
fuente.

Además de `artists`, `names`, `names_fts`, `vocabulary` y `meta`, el catálogo tiene:

| Tabla | Columnas | Índices |
|---|---|---|
| `albums` | `rg_mbid` (clave), `artist_mbid`, `title_norm`, `first_date`, `official`, `profile_json`, `facets_json` | `rg_mbid`; `artist_mbid` + orden por fecha; `title_norm` + `artist_mbid` + orden por fecha |
| `tracks` | `entity_id` (clave), `recording_mbid`, `artist_key`, `title_norm`, `profile_json`, `facets_json` | `entity_id`; `recording_mbid` |

Un directorio canónico sin `albums.parquet` o `tracks.parquet` (anterior a la fase 2) se
publica igualmente, con la tabla vacía. Si su `manifest.json` declara álbumes o tracks, el
número cargado tiene que coincidir: un fichero ausente o recortado no se publica.

**Publicar borra sin vuelta atrás las versiones antiguas:** quedan la recién publicada y
las dos anteriores, ordenadas por fecha del catálogo y sufijo numérico (`-10` es
posterior a `-2`). La que estaba en servicio (a la que apuntaba `catalog.sqlite`) nunca
se borra en esa publicación: si no está entre esas dos, por ejemplo tras volver a una
versión antigua o al publicar una fecha anterior, se conserva además de ellas. Solo se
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
un directorio de snapshot nuevo. Es el caso de `data/processed/snapshots/2026-12-03`. Un
snapshot sin `local_library`, como `phase2/2026-12-03` y `phase2b/2026-12-03`, se sigue
fundiendo: sin tracks ni ningún otro dato de la biblioteca.

| Ruta | Devuelve |
|---|---|
| `GET /v1/artists/{mbid}` | perfil y procedencia |
| `GET /v1/artists?q=nombre` | `found`, `ambiguous` con candidatos, o 404 |
| `GET /v1/albums/{rg_mbid}` | perfil de álbum y procedencia |
| `GET /v1/artists/{mbid}/albums?limit=100&offset=0` | álbumes del artista por primera fecha |
| `GET /v1/albums?artist={mbid}&q=título` | `found`, `ambiguous` con candidatos, o 404 |
| `GET /v1/tracks/{recording_mbid o entity_id}` | perfil de un track de la biblioteca |
| `GET /v1/tags/normalize?q=80s%20hardcore` | era, género canónico y facetas del tag |
| `GET /v1/health` | versión, recuentos (artistas, álbumes, tracks) y fuentes ausentes |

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
- La búsqueda por título exige artista y título y compara el título normalizado entero,
  sin búsqueda aproximada. Solo un candidato único es `found`; con varios (un álbum y un
  sencillo homónimos, por ejemplo) devuelve `ambiguous` con hasta 10, cada uno con `id`,
  `album`, `artist`, `primary_type`, `secondary_types`, `first_date` y `official`.
- Un catálogo publicado antes de que hubiera álbumes y tracks se sigue sirviendo:
  `health` cuenta 0, las consultas dan 404 y las listas salen vacías.

Las consultas sin respuesta se anotan en `data/processed/service/misses.jsonl` (`kind`:
`id`, `name`, `album_id`, `album_title` —con `artist`—, `artist_albums` o `track`). Si no
se puede escribir, la respuesta sigue siendo 404 y la API deja un aviso en su registro.

`src.eval.run_eval` mide además la latencia de álbumes (por ID, por título y la lista del
artista) y de tracks, cuántos artistas y álbumes tienen sellos (`label_coverage`) y
cuántos recording MBID de la biblioteca resuelve la API (`local_recording_resolution`,
que lee `library_tracks` de Postgres).

Medido el 2026-12-03 con datos sintéticos (2.000.000 de álbumes y 137.000 tracks, en
tmpfs; no con los volcados): construcción en 57 s, memoria máxima 696 MB (607 MB con
500.000 álbumes), catálogo de 3,5 GB. En serie y en proceso, p95 de 3,4 ms por ID,
título o track, 14 ms para una página de 100 álbumes de un artista con 60.000 y 41 ms
para una de 500.

`src.merge.build_canonical.changed_artists(anterior, nuevo)` devuelve los artistas
añadidos, cambiados y eliminados entre dos snapshots.

### Escenas

Una escena es un lugar, una época y un sonido (Madchester, el punk del East Bay); las
subculturas y las ideologías no cuentan. El diccionario está en `src/merge/scenes.toml`:
por escena, `name`, `aliases`, `places` (país y ciudad opcional, escritos como los publica
el catálogo), `genres` (nombres de la taxonomía), `first_year`, `last_year` opcional y
`reviewed`. Un género puede ser el propio nombre de la escena. Solo las entradas con
`reviewed = true` tienen efecto:

- Sus nombres y alias dan la escena en tags y P135, salvo los que ya son un género, un
  mood o un rasgo: esos siguen siéndolo y la escena solo sale de la regla. Los nueve
  nombres que la taxonomía ya reconocía no cambian.
- La regla (fuente `scene_rule`, confianza media; baja con `name_match`) solo da escenas
  a grupos: país igual (y ciudad, si el lugar la tiene), algún género de la escena,
  alguna década activa que solape sus años y un debut (formación o primer lanzamiento
  que cuenta para la época) no posterior a `last_year`. Las personas y los demás tipos
  solo reciben escenas por tag o P135.
- Como máximo 5 escenas, primero las de tag o P135.

El borrador actual tiene 104 escenas, ninguna revisada. Para revisarlo contra un
catálogo publicado y un snapshot con `mb_artist` y `mb_release_group` completos (solo
lectura; de `mb_release` toma el estado oficial y nunca lee `discogs_release`):

```sh
.venv/bin/python -m src.eval.scene_report --catalog data/processed/catalog/catalog.sqlite \
  --snapshot-dir data/processed/snapshots/phase2/2026-12-03 \
  --out data/processed/reports/scenes-draft-2.md     # --overwrite para regenerarlo
```

El informe da por definición, revisada o no, cuántos grupos cumplen la regla, cuántos
son de la biblioteca, cuántos quedan fuera por debutar tarde y cuántos artistas no son
grupos. Muestra los 10 grupos con más `release-group` y una muestra del resto, con el
género que coincide y el año de debut, y avisa de lugares o géneros que el catálogo no
publica y de nombres que hoy son un género. Para aprobar una escena, pon
`reviewed = true` en su entrada; se aplica en la siguiente fusión.

### Álbumes

`build_canonical` escribe también `canonical/albums.parquet` (`rg_mbid, artist_mbid,
title_norm, first_date, official, profile_json, facets_json, content_hash`), un
`AlbumProfile` por `release-group` (`src/merge/albums.py`):

- El artista es el primer crédito. No dan álbum los grupos cuyo primer crédito es un
  artista comodín (`Various Artists`, `[unknown]`…), ni los que no tienen título.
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
(108.120 álbumes en total). Parquet de 1,5 GB.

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

- `artist_key` es la identidad local del artista: MBID o `local:<id>`. `artist_mbid` es
  ese MBID, o `null` con `local:<id>`. Los dos son `null` sin artista en la biblioteca o
  si su MBID es el de un artista comodín (el nombre se conserva).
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

## Pipeline anterior

Los scripts siguientes preceden al catálogo. Los extractores nuevos sustituyen a
`parse_musicbrainz.py`, `parse_wikidata.py`, a la parte de artistas de
`parse_discogs.py` y a `build_master_kb.py`. Releases, sellos y Last.fm solo existen
aquí hasta sus fases. Un fichero DuckDB en escritura queda bloqueado para otros procesos: comprueba
antes las importaciones activas.

```sh
ps -eo pid,etime,args | grep 'src/etl' | grep -v grep
```

Todos se ejecutan desde la raíz con `.venv/bin/python`.

| Orden | Script | Salida |
|---|---|---|
| 1 | `src/etl/aggregate_audio_features.py` | `artist_audio_profiles` en `music_kb.duckdb` |
| 2 | `src/etl/parse_musicbrainz.py` | artistas, tags y enlaces |
| 3 | `src/etl/parse_musicbrainz_reference.py` | sellos y lugares |
| 4 | `src/etl/parse_musicbrainz_releases.py` | releases, créditos y sellos |
| 5 | `src/etl/parse_discogs.py [--include-releases]` | `discogs_staging.duckdb` |
| 6 | `src/etl/enrich_lastfm.py` | `lastfm_staging.duckdb` |
| 7 | `src/etl/parse_wikidata.py data/latest-all.json.bz2` | `wikidata_staging.duckdb` |
| 8 | `src/merge/build_master_kb.py` | Parquet y ChatML de artistas |
| 9 | `src/merge/build_music_entity_profiles.py` | JSONL de álbumes, tracks y tags |
| 10 | `src/dataset/build_entity_sft_dataset.py` | ChatML de entidades |

La reanudación e incrementalidad se explican en
[`src/etl/README.md`](src/etl/README.md), y el piloto en
[`src/distillation/README.md`](src/distillation/README.md). La salida ChatML de los
pasos 8 y 10 pertenece a la vía aparcada.

## Limitaciones del catálogo

- `labels` sale de los lanzamientos (código de la fase 2; el catálogo publicado aún es
  anterior): `release-group` con release oficial en MusicBrainz y masters de Discogs. Un
  sello de Discogs sin enlace en `mb_label` se identifica por su nombre sin el sufijo
  ` (n)`, así que dos sellos homónimos de Discogs cuentan como uno; si lo enlazan varios
  sellos de MusicBrainz, toma el que usa el propio artista en MusicBrainz. Wikidata (P264, con
  confianza baja) solo queda para artistas sin sellos por lanzamientos, y en él se
  mezclan sellos con grupos discográficos. Un snapshot sin `mb_release`, `mb_label` ni
  `discogs_release` se sigue fundiendo: sin sellos por lanzamientos y con todos los
  `release-group` contando para las décadas.
- `language` solo existe donde Wikidata anota idiomas de una persona; las bandas casi
  nunca lo tienen. Lleva siempre confianza baja: no son necesariamente los cantados.
- `scene` sale casi solo de los tags: de los movimientos de Wikidata solo cuentan los
  que la taxonomía reconoce como escena, y su lista de escenas es muy corta. Las reglas
  de lugar, época y sonido (código de la fase 2) no dan nada hasta que se revise el
  borrador de `src/merge/scenes.toml`. Comparan por década y por año de debut, así que
  un grupo que debutó a tiempo y siguió activo después la recibe aunque su obra
  conocida sea posterior. En el catálogo 2026-12-03-4, con el tipo y el debut del
  snapshot `phase2/2026-12-03`, el borrador alcanzaría a 2.027 grupos, 62 de la
  biblioteca.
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
- La precisión no está medida: `eval/gold_artists.jsonl` está sin verificar.
- En álbumes, la «primera edición» (su `track_count` y sus sellos) es la oficial con la
  fecha más temprana, contando una fecha parcial como el final de su periodo; si la
  original solo tiene el año, una reedición fechada de ese año va antes que ella. Entre
  ediciones del mismo día decide la mayoría, no cuál es la original: `Red` de Taylor
  Swift toma 22 pistas porque abundan las ediciones de lujo de ese día, y con mayorías
  empatadas manda el MBID. En esos casos la confianza de la faceta baja, pero el valor
  puede seguir siendo el de una edición especial.
- Álbumes y tracks no se han construido ni medido todavía en un catálogo con los datos
  reales: ni su tamaño ni su latencia.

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

## Resultados (2026-12-03)

Catálogo construido con los volcados reales: 3.054.844 artistas, 2,21 GB.

Las cifras son anteriores a las reglas actuales sobre comodines, escenas, géneros de
Wikidata, idioma, país y ciudad: el catálogo no se ha reconstruido. Estimación sobre los
Parquet del mismo snapshot: unos 800 artistas con escena en lugar de 5.375.

| Objetivo | Resultado |
|---|---|
| 700.000 artistas o más con género canónico | cumplido: 754.849 |
| 100 % de los MBID locales resueltos | cumplido: 1.079 de 1.079 (uno solo existe en la biblioteca) |
| p95 por MBID o nombre menor de 50 ms | cumplido: 1,3 ms y 1,5 ms (parcial: 1,8 ms) |
| Facetas no vacías con fuente | cumplido: el constructor rechaza lo contrario |
| Memoria de cada proceso ETL menor de 4 GB | cumplido: fusión 2,4 GB; extractores menos de 0,5 GB |
| Precisión | **sin medir**: el conjunto de referencia está sin verificar |

La latencia se midió en la misma máquina, en serie, sobre 2.000 artistas al azar.
Sin Wikidata la reconstrucción lleva unos 17 minutos; Wikidata añade alrededor de una
hora.

| Faceta | Artistas |
|---|---:|
| país | 1.517.945 |
| época | 1.084.732 |
| género | 754.849 |
| ciudad | 440.110 |
| idioma | 148.401 |
| época pico | 117.010 |
| sellos (provisionales) | 52.635 |
| rasgos sonoros | 34.667 |
| escena | 5.375 |
| mood | 2.863 |
| ritmo | 1.127 |
| similares Bliss | 1.126 |

La biblioteca ocupa 1.140 entradas: 1.128 con género y 1.127 con audio. Sin género
quedan 12. De los 61 artistas sin MBID, 36 se unieron por nombre a su ficha de
MusicBrainz (marcados `name_match`) y 25 tienen identificador `local:<id>`. Wikidata
aporta 326.783 artistas cruzados uno a uno.

Problemas observados en los datos reales:

- `peak_era` se desvía en artistas con muchas ediciones no oficiales. El código ya
  descarta los `release-group` sin ningún release oficial (D5); en el snapshot
  `phase2/2026-12-03` eso cambia las décadas de 57.901 artistas y la época pico de 6.091,
  y The Rolling Stones pasa de los noventa a los sesenta. Falta reconstruir el catálogo.
- Los sellos por lanzamientos (medidos sobre el mismo snapshot, sin publicar) dan sellos
  a 1.018.496 artistas; Wikidata solo queda para 4.178. Los releases de Discogs marcados
  `Unofficial Release` ya no dan sellos, pero el `discogs_release` de
  `phase2/2026-12-03` se extrajo sin esa columna y **la fusión se detiene** hasta volver
  a extraerlo. Con todos sus releases tratados como oficiales, los sellos pirata
  encabezaban artistas grandes (`Vinyl Gang Product` en The Rolling Stones, `Empress
  Valley Supreme Disc` en Led Zeppelin); falta medirlo tras la nueva extracción. Un
  artista cuyo enlace de Discogs comparte otro MBID no recibe nada de Discogs (Aphex
  Twin).
- La fusión usa 8 hilos de DuckDB, un límite de memoria de 2 GB y construye cada lista
  por particiones de artistas. Con 2 GB y los 22 hilos de la máquina, la agregación de
  sellos llegó a 4,4 GB de memoria residente o se quedó sin memoria; con 8 hilos, la
  agregación y la lectura de toda la evidencia (3.054.843 artistas) suben a 2,7 GB y
  tardan unos 185 s.
- Mood y rasgos exigen el 5 % de los votos de tags; es estricto y está sin calibrar.
- Las uniones por nombre pueden equivocarse de homónimo y están sin verificar.
- Un artista repetido en la biblioteca con dos grafías (`Oh Sees` y `Osees`) queda en
  dos entradas; la búsqueda devuelve la de MusicBrainz.
- En el catálogo publicado, los códigos de país históricos (`SU`, `YU`…) salen `null` y
  unos 1.100 artistas muestran un país como ciudad. El código ya lo corrige; falta volver
  a extraer `mb_artist` y reconstruir.
- Cada versión del catálogo ocupa unos 2,2 GB en `data/processed/catalog/`. La próxima
  publicación borrará las anteriores a las dos últimas, salvo la que esté en servicio.

## Otros procesos y datos

- No quedan importaciones del pipeline anterior en marcha. La de Discogs terminó el
  2026-12-03 (10.327.729 artistas y 2.448.631 sellos). La de releases de MusicBrainz
  se detuvo ese día con checkpoint en la línea 1.980.000. El catálogo no usa sus bases.
- Generados antes del catálogo: datasets ChatML y perfiles de álbum y track.
- El piloto de Gemini no ha enviado ninguna petición.

## Hoja de ruta

0. Control de versiones y pruebas.
1. Escritura en bloque, cruce correcto con Discogs, catálogo y API de artistas y tags.
2. Releases, sellos, álbumes y tracks.
   - 2b. Integración con Crate y actualización automática.
3. Taxonomía de tags con un modelo frontera.
4. Ampliación de Last.fm y artistas que solo están en Discogs (Wikidata, ya hecho).
5. AcousticBrainz, popularidad y similares por escuchas.
6. Decidir, con datos de uso, si hace falta un respaldo con modelo.

## Datos y licencias

Las condiciones de uso de las fuentes todavía no se han revisado para distribuir un
catálogo derivado. No publiques `data/` ni sus derivados.
