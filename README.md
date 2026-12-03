# crate-brain

Catálogo musical precalculado: dado un artista, devolver en milisegundos y sin GPU un
JSON con sus facetas culturales, históricas y acústicas. Aspira a cubrir todo lo que
permitan las fuentes abiertas disponibles, no solo una biblioteca local.

> **Estado: en transición.** Hoy existen extractores y generadores de datasets. El
> catálogo y la API todavía no están implementados. El diseño está en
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

## Arquitectura objetivo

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
src/etl/            extractores por fuente y agregación acústica
src/merge/          fusión, normalización de géneros y perfiles de álbum y track
src/dataset/        esquema Pydantic y generación de ChatML
src/distillation/   piloto con Gemini (preparado, sin lanzar)
docs/superpowers/   diseños y planes
data/               volcados
data/processed/     DuckDB, Parquet, JSONL y volcado de Postgres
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

## Pipeline actual

Antes de lanzar nada, comprueba que no haya importaciones activas: un fichero DuckDB
en escritura queda bloqueado para otros procesos.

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

## Limitaciones conocidas

- **El cruce con Discogs va en la dirección equivocada.** `parse_discogs.py` busca URLs
  de MusicBrainz, presentes en 2.641 de 10,3 millones de artistas de Discogs. El enlace
  útil está en las relaciones de MusicBrainz (`mb_artist_urls`; 1,29 millones de
  artistas del volcado enlazan a Discogs). `--artist-mbids-file` encontrará muy pocos.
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
- No hay pruebas automatizadas. El repositorio git existe desde el 2026-12-03, sin remoto.

## Situación a 2026-12-03, 10:03

- En marcha: artistas de Discogs (unas 14 h) y releases de MusicBrainz (unas 9 h).
- Releases de Discogs no está lanzado.
- Generados: 1.139 perfiles acústicos, 1.069 ejemplos ChatML de artista, 11.116
  perfiles de álbum, 136.662 de track y 75.803 análisis de tags.
- El piloto de Gemini no ha enviado ninguna petición.
- Disco libre: 157 GB.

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
