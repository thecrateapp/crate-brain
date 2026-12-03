# crate-brain

Catálogo musical precalculado: dado un artista, devolver en milisegundos y sin GPU un
JSON con sus facetas culturales, históricas y acústicas. Aspira a cubrir todo lo que
permitan las fuentes abiertas disponibles, no solo una biblioteca local.

> **Estado: fase 1 implementada.** Hay extractores, fusión, catálogo SQLite y API local
> para artistas y tags. El diseño está en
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
| `artist.tar.xz` (MusicBrainz) | 1,8 GB | importado, con filtro |
| `release.tar.xz` | 23,6 GB | importación en curso |
| `release-group.tar.xz` | 1,3 GB | sin extractor |
| `label.tar.xz` | 0,2 GB | importado |
| `place.tar.xz` | 0,2 GB | importado |
| `discogs_20261201_artists.xml.gz` | 0,5 GB | importación en curso |
| `discogs_20261201_labels.xml.gz` | 0,1 GB | en la cola del mismo proceso |
| `discogs_20261201_masters.xml.gz` | 0,6 GB | sin extractor |
| `discogs_20261201_releases.xml.gz` | 11,4 GB | extractor listo, sin lanzar |
| `latest-all.json.bz2` (Wikidata) | 104 GB | sin verificar ni importar |
| `lastfm_tags.db` + `lastfm_subset.zip` | 0,6 GB | importado: 4.833 tracks, 2.334 artistas |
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
src/service/        resolución de nombres y API local
src/eval/           cobertura, resolución, latencia y precisión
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
interrumpir y reanuda desde su manifiesto. Con otras importaciones activas, antepón
`nice -n 19 ionice -c3`.

```sh
S=data/processed/snapshots/AAAA-MM-DD
.venv/bin/python -m src.etl.extract_mb_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_mb_release_groups --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_artists --snapshot-dir $S
.venv/bin/python -m src.etl.extract_discogs_masters --snapshot-dir $S
.venv/bin/python -m src.etl.extract_local_library --snapshot-dir $S   # necesita Postgres
.venv/bin/python -m src.merge.build_canonical --snapshot-dir $S
.venv/bin/python -m src.catalog.build --canonical $S/canonical
.venv/bin/python -m src.service.app                                    # 127.0.0.1:8077
.venv/bin/python -m src.eval.run_eval                                  # con la API levantada
```

El catálogo se publica en `data/processed/catalog/`; `catalog.sqlite` apunta a la
última versión válida y las anteriores se conservan. La API la recoge sin reiniciar.

| Ruta | Devuelve |
|---|---|
| `GET /v1/artists/{mbid}` | perfil y procedencia |
| `GET /v1/artists?q=nombre` | `found`, `ambiguous` con candidatos, o 404 |
| `GET /v1/tags/normalize?q=80s%20hardcore` | era, género canónico y facetas del tag |
| `GET /v1/health` | versión, recuentos y fuentes ausentes |

Las consultas sin respuesta se anotan en `data/processed/service/misses.jsonl`.

`src.merge.build_canonical.changed_artists(anterior, nuevo)` devuelve los artistas
añadidos, cambiados y eliminados entre dos snapshots.

## Pipeline anterior

Los scripts siguientes preceden al catálogo. Los extractores nuevos sustituyen a
`parse_musicbrainz.py`, a la parte de artistas de `parse_discogs.py` y a
`build_master_kb.py`. Releases, sellos, Wikidata y Last.fm solo existen aquí hasta sus
fases. Un fichero DuckDB en escritura queda bloqueado para otros procesos: comprueba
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

- `labels` va vacío (fase 2) y `language` es `null` (fase 4).
- `sonic_peers`, `rhythm` y el mood de audio solo existen para artistas de la
  biblioteca con 3 tracks o más y MBID sin colisión.
- La ciudad sale de `begin-area`, que el volcado no tipa: puede ser una región.
- Un solista o compositor fallecido sin lanzamientos en vida registrados queda sin
  décadas activas.
- La búsqueda parcial solo considera las primeras 50 coincidencias por popularidad
  (número de `release-group`).
- La precisión no está medida: `eval/gold_artists.jsonl` está sin verificar.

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
- Los scripts antiguos no tienen pruebas. El repositorio git no tiene remoto.

## Resultados de la fase 1 (2026-12-03)

Primer catálogo construido con los volcados reales: 3.054.844 artistas, 2,18 GB.

| Objetivo | Resultado |
|---|---|
| 700.000 artistas o más con género canónico | cumplido: 732.617 |
| 100 % de los MBID locales resueltos | cumplido: 1.079 de 1.079 |
| p95 por MBID o nombre menor de 50 ms | cumplido: 2,7 ms y 4,6 ms (parcial: 12,4 ms) |
| Facetas no vacías con fuente | cumplido: el constructor rechaza lo contrario |
| Memoria de cada proceso ETL menor de 4 GB | extractores 262 MB como máximo; la fusión rondó 1,5 GB en una muestra, sin medir el pico |
| Precisión | **sin medir**: el conjunto de referencia está sin verificar |

La reconstrucción llevó unos 17 minutos (extracción 7, fusión 8, publicación 2). La
latencia se midió en la misma máquina, en serie, sobre 2.000 artistas al azar.

Artistas con cada faceta: país 1.512.695, época 1.084.740, género 732.617, ciudad
440.110, rasgos sonoros 73.612, mood 23.934, ritmo y similares 1.069, escena 804.
De los 1.079 artistas locales, 1.037 tienen género.

Problemas observados en los datos reales:

- `peak_era` se desvía en artistas con muchas ediciones no oficiales: los
  `release-group` no indican estado. The Rolling Stones sale con los noventa.
- Los rasgos y moods sacados de tags admiten un solo voto y meten ruido.
- La escena cubre muy poco con la lista fija actual (fase 3).
- Los géneros propios de la biblioteca local no se usan como fuente.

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
3. Taxonomía de tags con un modelo frontera.
4. Wikidata, ampliación de Last.fm y artistas que solo están en Discogs.
5. AcousticBrainz, popularidad y similares por escuchas.
6. Decidir, con datos de uso, si hace falta un respaldo con modelo.

## Datos y licencias

Las condiciones de uso de las fuentes todavía no se han revisado para distribuir un
catálogo derivado. No publiques `data/` ni sus derivados.
